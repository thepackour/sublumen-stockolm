"""Opinions of the analysis agents, in one shared format (``agent_reports``).

They are shown next to signals and orders for reference. Orders are still
decided only by the technical rules and the risk manager.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.schemas.trading import AgentReport
from app.services.agent_activity import AGENTS

VERDICT_LABEL = {"POSITIVE": "긍정", "NEUTRAL": "중립", "NEGATIVE": "주의"}
MAX_REASONS = 3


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


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def _latest(db: Session, agent: str, symbol: str) -> AgentReport | None:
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
    row = _latest(db, agent, symbol)
    if row is None or any(getattr(row, key) != value for key, value in values.items()):
        row = AgentReport(agent=agent, symbol=symbol, created_at=now, **values)
        db.add(row)
    row.checked_at = now
    db.commit()
    return row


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
        latest: dict[str, AgentReport] = {}
        for row in by_symbol.get(symbol, []):
            if _aware(row.created_at) <= _aware(when):
                latest[row.agent] = row
        result.append([to_dict(latest[agent]) for agent in AGENTS if agent in latest])
    return result


def push_note(db: Session, symbol: str) -> str:
    """Short line for the end of a push, or "" when no agent has an opinion."""
    [opinions] = opinions_at(db, [(symbol, datetime.now(timezone.utc))])
    lines = []
    for item in opinions:
        reason = f": {item['reasons'][0]['text']}" if item["reasons"] else ""
        lines.append(f"\n{item['agent_label']} 의견(참고) {item['verdict_label']}{reason}")
    return "".join(lines)
