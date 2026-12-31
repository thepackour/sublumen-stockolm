"""Read-only data for the public status page (no login).

Only fields chosen here are exposed: no amounts, account numbers, order
quantities or strategy parameters. Signals are shown only after a delay so
the page is a track record, not a live feed to copy. Disabled unless
PUBLIC_STATUS_ENABLED=true.
"""
import asyncio
import json
from datetime import timedelta
from pathlib import Path

from fastapi import APIRouter, Depends, Query
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, StreamingResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.v1.trading import worker_heartbeat
from app.core.config import settings
from app.core.database import SessionLocal, get_db
from app.core.error_code import ErrorCode
from app.core.exceptions import ProjectException
from app.schemas.trading import AnalysisSummary, RiskLimit, Signal
from app.services import agent_activity
from app.services.signal_service import market_today
from app.technical_analysis import get_strategy, list_strategies
from app.technical_analysis.strategies import CustomStrategyName

router = APIRouter(prefix="/api/v1/public", tags=["Public"])
# The HTML page itself, served by the backend so any reverse proxy only
# needs to forward /status here.
page_router = APIRouter(tags=["Public"])

STATUS_PAGE = Path(__file__).resolve().parents[2] / "static" / "status.html"


def require_enabled():
    if not settings.PUBLIC_STATUS_ENABLED:
        raise ProjectException(ErrorCode.GENERAL404_1)


@router.get("/status", dependencies=[Depends(require_enabled)])
def public_status(db: Session = Depends(get_db)):
    return _status(db)


@router.get("/signals", dependencies=[Depends(require_enabled)])
def public_signals(
    limit: int = Query(default=30, ge=1, le=100),
    db: Session = Depends(get_db),
):
    cutoff = market_today() - timedelta(days=settings.PUBLIC_SIGNAL_DELAY_DAYS)
    names = {item["name"]: item["display_name"] for item in list_strategies()}
    custom = CustomStrategyName.RULE.value
    names[custom] = get_strategy(custom).display_name
    signals = db.scalars(
        select(Signal)
        .where(Signal.signal_date <= cutoff)
        .order_by(Signal.signal_date.desc(), Signal.id.desc())
        .limit(limit)
    ).all()
    return [
        {
            "symbol": signal.symbol,
            "side": signal.side,
            "signal_date": signal.signal_date,
            "strategy": names.get(signal.strategy, signal.strategy),
            # The reason of a strategy made by the user spells out its rule.
            "reason": (
                "직접 만든 전략의 조건이 맞았습니다." if signal.strategy == custom else signal.reason
            ),
        }
        for signal in signals
    ]


def _status(db: Session) -> dict:
    alive, beat_at = worker_heartbeat(db)
    risks = db.scalars(select(RiskLimit)).all()
    return {
        "worker_alive": alive,
        "worker_last_heartbeat": beat_at,
        "paused": any(risk.kill_switch for risk in risks),
        "automation_mode": risks[0].automation_mode if risks else "SIGNAL_ONLY",
        "signal_delay_days": settings.PUBLIC_SIGNAL_DELAY_DAYS,
    }


@router.get("/agents", dependencies=[Depends(require_enabled)])
def public_agents(db: Session = Depends(get_db)):
    """Latest run of each pipeline stage: state, times and a short result."""
    return agent_activity.snapshot(db)


@router.get("/summary", dependencies=[Depends(require_enabled)])
def public_summary(db: Session = Depends(get_db)):
    """Latest daily summary from the explainer agent, or null before it exists."""
    cutoff = market_today() - timedelta(days=settings.PUBLIC_SIGNAL_DELAY_DAYS)
    summary = db.scalars(
        select(AnalysisSummary)
        .where(AnalysisSummary.summary_date <= cutoff)
        .order_by(AnalysisSummary.summary_date.desc())
        .limit(1)
    ).first()
    if summary is None:
        return None
    return {"date": summary.summary_date, "text": summary.text, "weights": summary.weights}


def get_session_factory():
    return SessionLocal


STREAM_POLL_SECONDS = 3
STREAM_KEEPALIVE_SECONDS = 15
STREAM_MAX_CLIENTS = 100
_stream_clients = 0


async def agent_events(session_factory, poll=STREAM_POLL_SECONDS, max_events=None):
    """Yield SSE frames: the agent snapshot and status whenever they change."""
    def read():
        with session_factory() as db:
            return {"agents": agent_activity.snapshot(db), "status": _status(db)}

    last, idle, sent = None, 0.0, 0
    while True:
        payload = json.dumps(await run_in_threadpool(read), default=str, ensure_ascii=False)
        if payload != last:
            last, idle = payload, 0.0
            sent += 1
            yield f"event: agents\ndata: {payload}\n\n"
            if max_events and sent >= max_events:
                return
        elif idle >= STREAM_KEEPALIVE_SECONDS:
            idle = 0.0
            yield ": keep-alive\n\n"
        await asyncio.sleep(poll)
        idle += poll


@router.get("/agents/stream", dependencies=[Depends(require_enabled)])
async def public_agent_stream(session_factory=Depends(get_session_factory)):
    """Server-sent events for the dashboard's agent map."""
    global _stream_clients
    if _stream_clients >= STREAM_MAX_CLIENTS:
        raise ProjectException(ErrorCode.GENERAL503_1)

    async def body():
        global _stream_clients
        _stream_clients += 1
        try:
            async for frame in agent_events(session_factory):
                yield frame
        finally:
            _stream_clients -= 1

    return StreamingResponse(
        body(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@page_router.get("/", include_in_schema=False, dependencies=[Depends(require_enabled)])
@page_router.get("/status", include_in_schema=False, dependencies=[Depends(require_enabled)])
def status_page():
    return FileResponse(STATUS_PAGE, media_type="text/html; charset=utf-8")
