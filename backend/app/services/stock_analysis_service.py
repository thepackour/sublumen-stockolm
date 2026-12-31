"""Deep analysis of one stock: gather data, ask the LLM for four cards and a
detailed explanation, save it, and push a notification when it is done.

A finished analysis stays valid until the next market close (16:00 KST on a
weekday, 07:00 KST the morning after for US stocks), so asking again before then loads the saved result.
"""
from __future__ import annotations

import json
import threading
from datetime import datetime, time, timedelta, timezone
from typing import Callable, Literal
from zoneinfo import ZoneInfo

from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.logger import logger
from app.schemas.trading import StockAnalysis
from app.services.agent_reports import US_SYMBOL

KST = ZoneInfo("Asia/Seoul")
# A RUNNING row older than this is treated as lost (e.g. the server restarted).
STALE_AFTER = timedelta(minutes=10)
TECHNICAL_STRATEGIES = ("sma_crossover", "rsi_rebound", "bollinger_rebound")

CARD_TITLES = {
    "overall": "종합 의견",
    "technical": "차트·기술",
    "financial": "재무",
    "news": "뉴스",
}


class AnalysisCard(BaseModel):
    label: str = Field(description="2~6글자 한 단어 평가. 예: 긍정적, 중립, 주의, 약세")
    tone: Literal["good", "neutral", "bad"] = Field(description="good=긍정, neutral=중립, bad=부정")
    summary: str = Field(description="초보자도 이해할 수 있는 1~2문장 요약")


class AnalysisOutput(BaseModel):
    overall: AnalysisCard
    technical: AnalysisCard
    financial: AnalysisCard
    news: AnalysisCard
    detail: str = Field(
        description="자세한 설명. 4~6개 문단, 문단 사이는 빈 줄. 마크다운 기호 없이 평문."
    )


ANALYSIS_PROMPT = """너는 주식 분석 에이전트들(차트·기술, 재무, 뉴스)의 결과를 모아 정리하는 설명 담당이다.
아래 자료만 근거로 {name}({symbol})을 분석하라. 자료에 없는 사실은 지어내지 않는다.
자료에 financial_agent가 있으면 재무 카드의 tone은 그 verdict를 따른다(POSITIVE=good, NEUTRAL=neutral, NEGATIVE=bad).
자료에 serious_disclosures가 있으면 심각한 위험을 알리는 공시이므로 뉴스 카드와 detail에서 반드시 먼저 알린다.
금액의 단위는 currency를 따른다(USD=달러).
자료가 비어 있는 항목은 label을 "자료 없음", tone을 neutral로 하고 그 이유를 짧게 쓴다.

읽는 사람은 금융 초보자다. 전문 용어는 쉬운 말로 풀어 쓴다.
매수·매도를 지시하지 않고, 수익을 보장하는 표현을 쓰지 않는다.
detail의 마지막 문단에는 이 분석이 참고자료이며 투자 판단은 본인이 해야 한다는 점을 한 문장으로 쓴다.

[자료]
{data}
"""

CHAT_PROMPT = """너는 Stock-olm 앱의 분석 도우미다. 아래는 {name}({symbol})에 대해 에이전트가 {finished}에 작성한 분석 결과와 그 근거 자료다.
사용자의 추가 질문에 이 내용을 바탕으로 한국어로 쉽게 답한다. 자료에 없는 내용은 모른다고 말한다.
매수·매도를 지시하지 않고, 수익을 보장하는 표현을 쓰지 않는다. 답변은 짧고 평문으로 쓴다.

[분석 결과]
{result}

[근거 자료]
{data}
"""


def next_valid_until(now: datetime, is_us: bool = False) -> datetime:
    """The next 16:00 KST on a weekday after ``now`` (daily data updates then).

    US days end at 05:00 or 06:00 KST the next morning, Tuesday to Saturday.
    """
    local = now.astimezone(KST)
    candidate = datetime.combine(local.date(), time(7, 0) if is_us else time(16, 0), KST)
    if candidate <= local:
        candidate += timedelta(days=1)
    while candidate.weekday() in ((6, 0) if is_us else (5, 6)):
        candidate += timedelta(days=1)
    return candidate.astimezone(timezone.utc)


def _aware(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def message_text(message) -> str:
    content = getattr(message, "content", message)
    if isinstance(content, list):
        return "".join(
            part.get("text", "") if isinstance(part, dict) else str(part) for part in content
        )
    return str(content)


def _thread_runner(task: Callable[[], None]) -> None:
    threading.Thread(target=task, daemon=True, name="stock-analysis").start()


class StockAnalysisService:

    def __init__(
            self,
            session_factory,
            overview_service,
            technical_analysis_service,
            notification_service,
            llm_factory: Callable[[], object],
            runner: Callable[[Callable[[], None]], None] = _thread_runner,
            clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
            financial_agent=None,
            chat_llm_factory: Callable[[], object] | None = None,
            disclosure_risks: Callable[[str], tuple[list, list] | None] | None = None,
    ):
        self.disclosure_risks = disclosure_risks
        # Follow-up questions: someone is waiting for the answer.
        self.chat_llm_factory = chat_llm_factory or llm_factory
        self.session_factory = session_factory
        self.overview_service = overview_service
        self.technical_analysis_service = technical_analysis_service
        self.notification_service = notification_service
        self.llm_factory = llm_factory
        self.runner = runner
        self.clock = clock
        self.financial_agent = financial_agent

    # ---- reading ---------------------------------------------------------

    def to_dict(self, analysis: StockAnalysis) -> dict:
        valid_until = _aware(analysis.valid_until)
        return {
            "id": analysis.id,
            "symbol": analysis.symbol,
            "name": analysis.name,
            "status": analysis.status,
            "cards": (analysis.result or {}).get("cards"),
            "detail": (analysis.result or {}).get("detail"),
            "error": analysis.error,
            "created_at": _aware(analysis.created_at).isoformat(),
            "finished_at": _aware(analysis.finished_at).isoformat() if analysis.finished_at else None,
            "valid_until": valid_until.isoformat() if valid_until else None,
            "valid": self._is_valid(analysis),
        }

    def _is_valid(self, analysis: StockAnalysis) -> bool:
        valid_until = _aware(analysis.valid_until)
        return analysis.status == "DONE" and valid_until is not None and valid_until > self.clock()

    def _is_running(self, analysis: StockAnalysis) -> bool:
        return analysis.status == "RUNNING" and _aware(analysis.created_at) > self.clock() - STALE_AFTER

    def latest_per_symbol(self, db: Session, user_id: int, limit: int = 8) -> list[dict]:
        """The newest finished analysis of each stock, newest first (home cards)."""
        latest_ids = (
            select(func.max(StockAnalysis.id))
            .where(StockAnalysis.user_id == user_id, StockAnalysis.status == "DONE")
            .group_by(StockAnalysis.symbol)
        )
        rows = db.scalars(
            select(StockAnalysis)
            .where(StockAnalysis.id.in_(latest_ids))
            .order_by(StockAnalysis.finished_at.desc(), StockAnalysis.id.desc())
            .limit(limit)
        ).all()
        return [self.to_dict(row) for row in rows]

    def latest_for_symbol(self, db: Session, user_id: int, symbol: str) -> StockAnalysis | None:
        """The analysis the stock page should show: running, or still valid."""
        row = db.scalars(
            select(StockAnalysis)
            .where(StockAnalysis.user_id == user_id, StockAnalysis.symbol == symbol.upper())
            .order_by(StockAnalysis.id.desc())
            .limit(1)
        ).first()
        if row is None or not (self._is_running(row) or self._is_valid(row) or row.status == "FAILED"):
            return None
        return row

    # ---- starting --------------------------------------------------------

    def start(self, db: Session, user_id: int, symbol: str, name: str) -> tuple[StockAnalysis, bool]:
        """Return (analysis, reused). Reuses a running or still-valid analysis."""
        symbol = symbol.upper()
        recent = db.scalars(
            select(StockAnalysis)
            .where(
                StockAnalysis.user_id == user_id,
                StockAnalysis.symbol == symbol,
                StockAnalysis.status.in_(("RUNNING", "DONE")),
            )
            .order_by(StockAnalysis.id.desc())
            .limit(5)
        ).all()
        for row in recent:
            if self._is_running(row) or self._is_valid(row):
                return row, True
        for row in recent:
            if row.status == "RUNNING":  # lost run
                row.status, row.error = "FAILED", "중단됨"
                row.finished_at = self.clock()

        analysis = StockAnalysis(
            user_id=user_id, symbol=symbol, name=name, status="RUNNING", created_at=self.clock()
        )
        db.add(analysis)
        db.commit()
        analysis_id = analysis.id
        self.runner(lambda: self.run(analysis_id))
        return analysis, False

    # ---- the agent run ---------------------------------------------------

    def gather(self, symbol: str) -> dict:
        overview = self.overview_service.overview(symbol)
        chart = overview.pop("chart", [])
        # Weekly closes keep the prompt short but still show the trend.
        overview["weekly_closes"] = [point for point in chart[::-5][::-1]]
        technical = []
        for strategy in TECHNICAL_STRATEGIES:
            try:
                result = self.technical_analysis_service.analyze(symbol, strategy, include_history=False)
                technical.append({
                    "strategy": result["strategy_display_name"],
                    "signal": result["latest"].get("signal"),
                    "reason": result["latest"].get("reason"),
                })
            except Exception:
                logger.info("technical %s not available for %s", strategy, symbol, exc_info=True)
        overview["technical_signals"] = technical
        if self.financial_agent is not None:
            try:
                opinion = self.financial_agent.assess(symbol)
                overview["financial_agent"] = opinion.as_dict() if opinion else None
            except Exception:
                logger.info("financial agent not available for %s", symbol, exc_info=True)
        if self.disclosure_risks is not None and US_SYMBOL.match(symbol):
            try:
                serious, cautions = self.disclosure_risks(symbol) or ([], [])
                overview["serious_disclosures"] = [f"{r.text} ({r.date})" for r in serious]
                overview["disclosures_to_know"] = [f"{r.text} ({r.date})" for r in cautions]
            except Exception:
                logger.info("disclosures not available for %s", symbol, exc_info=True)
        return overview

    def run(self, analysis_id: int) -> None:
        with self.session_factory() as db:
            analysis = db.get(StockAnalysis, analysis_id)
            try:
                data = self.gather(analysis.symbol)
                llm = self.llm_factory().with_structured_output(AnalysisOutput)
                output: AnalysisOutput = llm.invoke(
                    ANALYSIS_PROMPT.format(
                        name=analysis.name,
                        symbol=analysis.symbol,
                        data=json.dumps(data, ensure_ascii=False, default=str),
                    )
                )
                if isinstance(output, dict):
                    output = AnalysisOutput.model_validate(output)
                analysis.result = {
                    "cards": [
                        {"key": key, "title": title, **getattr(output, key).model_dump()}
                        for key, title in CARD_TITLES.items()
                    ],
                    "detail": output.detail.strip(),
                    "data": data,
                }
                analysis.status = "DONE"
                analysis.valid_until = next_valid_until(
                    self.clock(), is_us=bool(US_SYMBOL.match(analysis.symbol))
                )
            except Exception as exc:
                logger.exception("stock analysis %d failed", analysis_id)
                analysis.status = "FAILED"
                analysis.error = str(exc)[:500] or exc.__class__.__name__
            analysis.finished_at = self.clock()
            db.commit()
            self._notify(db, analysis)

    def _notify(self, db: Session, analysis: StockAnalysis) -> None:
        if analysis.status == "DONE":
            overall = analysis.result["cards"][0]
            title = f"분석 완료 · {analysis.name}"
            body = f"{overall['label']}: {overall['summary']}"
        else:
            title = f"분석 실패 · {analysis.name}"
            body = "분석을 끝내지 못했습니다. 잠시 뒤 다시 시도해 주세요."
        try:
            self.notification_service.send(
                db,
                analysis.user_id,
                title,
                body,
                {"type": "analysis", "analysis_id": analysis.id, "symbol": analysis.symbol},
            )
        except Exception:
            logger.exception("analysis push not sent: %d", analysis.id)

    # ---- follow-up chat --------------------------------------------------

    def chat(self, analysis: StockAnalysis, messages: list[dict]) -> str:
        from langchain_core.messages import AIMessage, HumanMessage, SystemMessage

        result = analysis.result or {}
        system = CHAT_PROMPT.format(
            name=analysis.name,
            symbol=analysis.symbol,
            finished=_aware(analysis.finished_at).astimezone(KST).strftime("%Y-%m-%d %H:%M"),
            result=json.dumps(
                {"cards": result.get("cards"), "detail": result.get("detail")}, ensure_ascii=False
            ),
            data=json.dumps(result.get("data"), ensure_ascii=False, default=str),
        )
        history = [SystemMessage(system)] + [
            HumanMessage(m["content"]) if m["role"] == "user" else AIMessage(m["content"])
            for m in messages
        ]
        return message_text(self.chat_llm_factory().invoke(history)).strip()
