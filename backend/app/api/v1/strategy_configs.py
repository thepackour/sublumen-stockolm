from fastapi import APIRouter, Depends
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.container import container
from app.core.database import get_db
from app.core.error_code import ErrorCode
from app.core.exceptions import ProjectException
from app.core.security import get_current_user
from app.schemas.app_requests import StrategyConfigCreateRequest, StrategyConfigUpdateRequest
from app.schemas.database import utc_now
from app.schemas.trading import StrategyConfig
from app.schemas.user import User
from app.services import audit
from app.services.stock_query_service import StockQueryService
from app.technical_analysis import get_strategy, rules
from app.technical_analysis.strategies import CustomStrategyName, StrategyParameterError

router = APIRouter(prefix="/api/v1/strategy-configs", tags=["Strategy Configs"])


def get_stock_query_service() -> StockQueryService:
    return container.stock_query_service


def check_symbols(stocks: StockQueryService, symbols: list[str]) -> None:
    unknown = stocks.without_prices(symbols)
    if unknown:
        raise ProjectException(
            ErrorCode.STRATEGY400_1,
            f"시세를 찾을 수 없는 종목 코드예요: {', '.join(unknown)}. 코드를 다시 확인해 주세요.",
        )


def config_to_dict(config: StrategyConfig) -> dict:
    return {
        "id": config.id,
        "name": config.name,
        "strategy": config.strategy,
        "parameters": config.parameters,
        # A made strategy in plain words; null for the built-in ones.
        "rule_text": (
            rules.describe_rule(config.parameters)
            if config.strategy == CustomStrategyName.RULE.value else None
        ),
        "symbols": config.symbols,
        "enabled": config.enabled,
        "updated_at": config.updated_at,
    }


def _resolve(strategy: str, parameters: dict) -> dict:
    try:
        return get_strategy(strategy).resolve_parameters(parameters)
    except StrategyParameterError as exc:
        raise ProjectException(ErrorCode.TECHNICAL_ANALYSIS400_1) from exc


def _get_owned(db: Session, user: User, config_id: int) -> StrategyConfig:
    config = db.get(StrategyConfig, config_id)
    if config is None or config.user_id != user.id or config.deleted_at is not None:
        raise ProjectException(ErrorCode.STRATEGY404_1)
    return config


@router.get("")
def list_configs(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    configs = db.scalars(
        select(StrategyConfig)
        .where(StrategyConfig.user_id == user.id, StrategyConfig.deleted_at.is_(None))
        .order_by(StrategyConfig.id)
    ).all()
    return [config_to_dict(config) for config in configs]


@router.post("")
def create_config(
    request: StrategyConfigCreateRequest,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    stocks: StockQueryService = Depends(get_stock_query_service),
):
    parameters = _resolve(request.strategy.value, request.parameters)
    check_symbols(stocks, request.symbols)
    config = StrategyConfig(
        user_id=user.id,
        name=request.name,
        strategy=request.strategy.value,
        parameters=parameters,
        symbols=request.symbols,
        enabled=request.enabled,
    )
    db.add(config)
    db.flush()
    audit.record(db, f"user:{user.id}", "strategy_created", str(config.id))
    db.commit()
    return config_to_dict(config)


@router.patch("/{config_id}")
def update_config(
    config_id: int,
    request: StrategyConfigUpdateRequest,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    stocks: StockQueryService = Depends(get_stock_query_service),
):
    config = _get_owned(db, user, config_id)
    changes = request.model_dump(exclude_none=True)
    if "parameters" in changes:
        changes["parameters"] = _resolve(config.strategy, changes["parameters"])
    # Only new codes, so that a stock without prices can still be kept or removed.
    check_symbols(stocks, [s for s in changes.get("symbols", []) if s not in config.symbols])
    for field, value in changes.items():
        setattr(config, field, value)
    audit.record(db, f"user:{user.id}", "strategy_updated", str(config.id), **changes)
    db.commit()
    return config_to_dict(config)


@router.delete("/{config_id}")
def delete_config(
    config_id: int,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    config = _get_owned(db, user, config_id)
    config.deleted_at = utc_now()
    config.enabled = False
    audit.record(db, f"user:{user.id}", "strategy_deleted", str(config.id))
    db.commit()
    return {"deleted": config_id}
