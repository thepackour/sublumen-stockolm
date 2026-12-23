from fastapi import APIRouter, Depends, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.container import container
from app.core.database import get_db
from app.core.error_code import ErrorCode
from app.core.exceptions import ProjectException
from app.core.security import get_current_user
from app.schemas.app_requests import SignalVerifyRequest
from app.schemas.trading import Signal, StrategyConfig
from app.schemas.user import User
from app.services import agent_reports
from app.services.signal_service import SignalService
from app.technical_analysis.strategies import StrategyParameterError

router = APIRouter(prefix="/api/v1/signals", tags=["Signals"])


def get_signal_service() -> SignalService:
    return container.signal_service


def _to_dict(
    signal: Signal, config_name: str | None = None, opinions: list[dict] | None = None
) -> dict:
    return {
        "id": signal.id,
        "strategy_config_id": signal.strategy_config_id,
        "strategy_config_name": config_name,
        "symbol": signal.symbol,
        "strategy": signal.strategy,
        "side": signal.side,
        "signal_date": signal.signal_date,
        "close_price": signal.close_price,
        "reason": signal.reason,
        "indicators": signal.indicators,
        "status": signal.status,
        "created_at": signal.created_at,
        "notified_at": signal.notified_at,
        "opinions": opinions or [],
    }


@router.get("")
def list_signals(
    limit: int = Query(default=50, ge=1, le=200),
    before_id: int | None = Query(default=None),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    query = (
        select(Signal, StrategyConfig.name)
        .join(StrategyConfig, Signal.strategy_config_id == StrategyConfig.id)
        .where(StrategyConfig.user_id == user.id)
        .order_by(Signal.id.desc())
        .limit(limit)
    )
    if before_id is not None:
        query = query.where(Signal.id < before_id)
    rows = db.execute(query).all()
    opinions = agent_reports.opinions_at(db, [(s.symbol, s.created_at) for s, _ in rows])
    return [_to_dict(s, name, found) for (s, name), found in zip(rows, opinions)]


@router.post("/verify")
def verify_signals(
    request: SignalVerifyRequest,
    user: User = Depends(get_current_user),
    service: SignalService = Depends(get_signal_service),
):
    """Stage-1 gate: do live daily signals match the backtest's signals?"""
    try:
        return service.verify_against_backtest(
            request.symbol.strip().upper(),
            request.strategy.value,
            request.parameters,
            request.start_date,
            request.end_date,
        )
    except StrategyParameterError as exc:
        raise ProjectException(ErrorCode.TECHNICAL_ANALYSIS400_1) from exc


@router.get("/{signal_id}")
def get_signal(
    signal_id: int,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    row = db.execute(
        select(Signal, StrategyConfig)
        .join(StrategyConfig, Signal.strategy_config_id == StrategyConfig.id)
        .where(Signal.id == signal_id)
    ).first()
    if row is None or row[1].user_id != user.id:
        raise ProjectException(ErrorCode.SIGNAL404_1)
    [opinions] = agent_reports.opinions_at(db, [(row[0].symbol, row[0].created_at)])
    return _to_dict(row[0], row[1].name, opinions)
