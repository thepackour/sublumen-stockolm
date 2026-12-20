"""Read-only data for the public status page (no login).

Only fields chosen here are exposed: no amounts, account numbers, order
quantities or strategy parameters. Signals are shown only after a delay so
the page is a track record, not a live feed to copy. Disabled unless
PUBLIC_STATUS_ENABLED=true.
"""
from datetime import timedelta
from pathlib import Path

from fastapi import APIRouter, Depends, Query
from fastapi.responses import FileResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.v1.trading import worker_heartbeat
from app.core.config import settings
from app.core.database import get_db
from app.core.error_code import ErrorCode
from app.core.exceptions import ProjectException
from app.schemas.trading import RiskLimit, Signal, StrategyConfig
from app.services.signal_service import market_today
from app.technical_analysis import list_strategies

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
    alive, beat_at = worker_heartbeat(db)
    risks = db.scalars(select(RiskLimit)).all()
    return {
        "worker_alive": alive,
        "worker_last_heartbeat": beat_at,
        "paused": any(risk.kill_switch for risk in risks),
        "automation_mode": risks[0].automation_mode if risks else "SIGNAL_ONLY",
        "signal_delay_days": settings.PUBLIC_SIGNAL_DELAY_DAYS,
    }


@router.get("/signals", dependencies=[Depends(require_enabled)])
def public_signals(
    limit: int = Query(default=30, ge=1, le=100),
    db: Session = Depends(get_db),
):
    cutoff = market_today() - timedelta(days=settings.PUBLIC_SIGNAL_DELAY_DAYS)
    names = {item["name"]: item["display_name"] for item in list_strategies()}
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
            "reason": signal.reason,
        }
        for signal in signals
    ]


@router.get("/strategies", dependencies=[Depends(require_enabled)])
def public_strategies(db: Session = Depends(get_db)):
    """Strategies the worker runs: names and symbols, never parameters."""
    meta = {item["name"]: item for item in list_strategies()}
    configs = db.scalars(select(StrategyConfig).order_by(StrategyConfig.id)).all()
    return [
        {
            "name": config.name,
            "strategy": meta.get(config.strategy, {}).get("display_name", config.strategy),
            "description": meta.get(config.strategy, {}).get("description", ""),
            "symbols": list(config.symbols or []),
            "enabled": config.enabled,
        }
        for config in configs
    ]


@page_router.get("/", include_in_schema=False, dependencies=[Depends(require_enabled)])
@page_router.get("/status", include_in_schema=False, dependencies=[Depends(require_enabled)])
def status_page():
    return FileResponse(STATUS_PAGE, media_type="text/html; charset=utf-8")
