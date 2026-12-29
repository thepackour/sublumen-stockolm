"""Opinions of the analysis agents, in one shared format (``agent_reports``).

They are shown next to signals and orders, and the hub reads them to decide.
Only the risk manager sizes orders.
"""
from __future__ import annotations

import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
from time import sleep
from typing import Callable
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.logger import logger
from app.schemas.trading import AgentReport, Position, StockAnalysis, StrategyConfig
from app.services import popular_stocks
from app.services.agent_activity import AGENTS

KST = ZoneInfo("Asia/Seoul")
VERDICT_LABEL = {"POSITIVE": "긍정", "NEUTRAL": "중립", "NEGATIVE": "주의"}
MAX_REASONS = 3
# Stocks analysed in the app this recently are watched too.
ANALYSED_WITHIN = timedelta(days=30)
WORKERS = 4  # stocks checked at the same time
RETRY_AFTER_SECONDS = 5 * 60
KRX_SYMBOL = re.compile(r"^\d[0-9A-Z]{5}$")
US_SYMBOL = re.compile(r"^[A-Z]{1,5}([.-][A-Z])?$")  # AAPL, BRK.B
# News, moods and charts are old the next day; a financial report stays the newest one.
MAX_AGE = {agent: timedelta(hours=24) for agent in ("news", "sentiment", "technical")}


@dataclass
class Opinion:
    verdict: str
    confidence: float
    explanation: str
    basis: str
    reasons: list[dict] = field(default_factory=list)  # [{"text", "url"}]
    data: dict = field(default_factory=dict)

    def as_dict(self) -> dict:
        return asdict(self)


def aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def latest(db: Session, agent: str, symbol: str) -> AgentReport | None:
    return db.scalar(
        select(AgentReport)
        .where(AgentReport.agent == agent, AgentReport.symbol == symbol)
        .order_by(AgentReport.id.desc())
        .limit(1)
    )


def save(db: Session, agent: str, symbol: str, opinion: Opinion) -> AgentReport:
    """Store the opinion, or only move ``checked_at`` when nothing changed."""
    now = datetime.now(timezone.utc)
    values = opinion.as_dict()
    row = latest(db, agent, symbol)
    if row is None or any(getattr(row, key) != value for key, value in values.items()):
        row = AgentReport(agent=agent, symbol=symbol, created_at=now, **values)
        db.add(row)
    row.checked_at = now
    db.commit()
    return row


def own_symbols(db: Session) -> list[str]:
    """Stocks in an enabled strategy, plus those held in the account."""
    symbols = {
        symbol.strip().upper()
        for config in db.scalars(select(StrategyConfig).where(
            StrategyConfig.enabled.is_(True), StrategyConfig.deleted_at.is_(None)
        ))
        for symbol in config.symbols
    }
    symbols.update(db.scalars(select(Position.symbol).where(Position.quantity > 0)))
    return sorted(symbols)


def analysed_symbols(db: Session, user_id: int | None = None) -> list[str]:
    """Stocks analysed in the app lately (by one user, or by anyone), newest first."""
    query = select(StockAnalysis.symbol).where(
        StockAnalysis.created_at >= datetime.now(timezone.utc) - ANALYSED_WITHIN
    )
    if user_id is not None:
        query = query.where(StockAnalysis.user_id == user_id)
    return list(db.scalars(
        query.group_by(StockAnalysis.symbol).order_by(func.max(StockAnalysis.id).desc())
    ))


def watched_symbols(db: Session) -> list[str]:
    """Every stock the agents check: the user's own, those analysed in the app
    lately, then the popular ones."""
    analysed = [symbol for symbol in analysed_symbols(db) if KRX_SYMBOL.match(symbol)]
    popular = [row.symbol for row in popular_stocks.active(db, datetime.now(KST).date())]
    return list(dict.fromkeys([*own_symbols(db), *analysed, *popular]))


def run_watched(
    db: Session, agent: str, assess: Callable[[str, AgentReport | None], Opinion | None],
    workers: int = WORKERS, retry_if: Callable[[Exception], bool] | None = None,
) -> str:
    """Store the agent's opinion on every watched stock; return a public result.

    ``assess`` gets the stock and the agent's previous report. It runs in other
    threads, so it must not use ``db``. Stocks whose error passes ``retry_if``
    get one more try after ``RETRY_AFTER_SECONDS``.
    """
    checked = caution = missing = failed = 0
    last_error: Exception | None = None

    def check(symbols: list[str], can_retry: Callable[[Exception], bool]) -> list[str]:
        """Check the stocks and return those to try again."""
        nonlocal checked, caution, missing, failed, last_error
        again = []
        with ThreadPoolExecutor(max_workers=workers) as pool:
            running = [
                (symbol, pool.submit(assess, symbol, latest(db, agent, symbol)))
                for symbol in symbols
            ]
            for symbol, future in running:
                try:
                    opinion = future.result()
                except Exception as exc:
                    logger.exception("%s 점검 실패: %s", AGENTS[agent][0], symbol)
                    if can_retry(exc):
                        again.append(symbol)
                    else:
                        failed, last_error = failed + 1, exc
                    continue
                if opinion is None:
                    missing += 1
                    continue
                save(db, agent, symbol, opinion)
                checked += 1
                caution += opinion.verdict == "NEGATIVE"
        return again

    again = check(watched_symbols(db), retry_if or (lambda exc: False))
    if again:
        logger.info(
            "%s: 실패한 %d종목을 %d초 뒤 다시 점검합니다.",
            AGENTS[agent][0], len(again), RETRY_AFTER_SECONDS,
        )
        db.commit()  # hold no transaction open while waiting
        sleep(RETRY_AFTER_SECONDS)
        check(again, lambda exc: False)
    if last_error is not None and not checked:
        raise last_error  # e.g. a wrong key or a blocked site: show the run as failed
    parts = [f"{checked}종목 점검"]
    if caution:
        parts.append(f"주의 {caution}")
    if missing:
        parts.append(f"자료 없음 {missing}")
    if failed:
        parts.append(f"실패 {failed}")
    return " · ".join(parts)


def to_dict(row: AgentReport) -> dict:
    return {
        "agent": row.agent,
        "agent_label": AGENTS[row.agent][0],
        "verdict": row.verdict,
        "verdict_label": VERDICT_LABEL[row.verdict],
        "confidence": row.confidence,
        "reasons": row.reasons,
        "explanation": row.explanation,
        "basis": row.basis,
        "created_at": row.created_at,
        "checked_at": row.checked_at,
    }


def opinions_at(db: Session, items: list[tuple[str, datetime]]) -> list[list[dict]]:
    """For each (symbol, time), every agent's opinion as it stood at that time."""
    symbols = {symbol for symbol, _ in items}
    if not symbols:
        return []
    by_symbol: dict[str, list[AgentReport]] = {}
    for row in db.scalars(
        select(AgentReport).where(AgentReport.symbol.in_(symbols)).order_by(AgentReport.id)
    ):
        by_symbol.setdefault(row.symbol, []).append(row)
    result = []
    for symbol, when in items:
        newest: dict[str, AgentReport] = {}
        for row in by_symbol.get(symbol, []):
            age = aware(when) - aware(row.created_at)
            if timedelta(0) <= age <= MAX_AGE.get(row.agent, timedelta.max):
                newest[row.agent] = row
        result.append([to_dict(newest[agent]) for agent in AGENTS if agent in newest])
    return result


def push_note(db: Session, symbol: str) -> str:
    """Short line for the end of a push, or "" when no agent has an opinion."""
    [opinions] = opinions_at(db, [(symbol, datetime.now(timezone.utc))])
    lines = []
    for item in opinions:
        reason = f": {item['reasons'][0]['text']}" if item["reasons"] else ""
        lines.append(f"\n{item['agent_label']} 의견(참고) {item['verdict_label']}{reason}")
    return "".join(lines)
