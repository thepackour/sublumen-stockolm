"""Strategies made by the AI from a wish in the user's own words (login required)."""
from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.api.v1.strategy_configs import check_symbols, config_to_dict, get_stock_query_service
from app.container import container
from app.core.database import get_db
from app.core.error_code import ErrorCode
from app.core.exceptions import ProjectException
from app.core.security import get_current_user
from app.schemas.app_requests import StrategyIdeaAdoptRequest, StrategyIdeaCreateRequest
from app.schemas.trading import StrategyIdea
from app.schemas.user import User
from app.services.agent_reports import KRX_SYMBOL
from app.services.stock_query_service import StockQueryService
from app.services.strategy_maker import StrategyMaker

router = APIRouter(prefix="/api/v1/strategy-ideas", tags=["Strategy Ideas"])


def get_strategy_maker() -> StrategyMaker:
    return container.strategy_maker


def _own(db: Session, user: User, idea_id: int) -> StrategyIdea:
    idea = db.get(StrategyIdea, idea_id)
    if idea is None or idea.user_id != user.id:
        raise ProjectException(ErrorCode.STRATEGY404_2)
    return idea


@router.get("/latest")
def latest_idea(
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    maker: StrategyMaker = Depends(get_strategy_maker),
):
    idea = maker.latest(db, user.id)
    return maker.to_dict(db, idea) if idea else None


@router.post("")
def start_idea(
    body: StrategyIdeaCreateRequest,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    maker: StrategyMaker = Depends(get_strategy_maker),
    stocks: StockQueryService = Depends(get_stock_query_service),
):
    latest = maker.latest(db, user.id)
    if latest is not None and maker.is_running(latest):
        raise ProjectException(ErrorCode.STRATEGY409_1)
    # The daily signal job runs at the Korean close, so US stocks never signal.
    foreign = [symbol for symbol in body.symbols if not KRX_SYMBOL.match(symbol)]
    if foreign:
        raise ProjectException(
            ErrorCode.STRATEGY400_1, f"지금은 국내 종목만 쓸 수 있어요: {', '.join(foreign)}"
        )
    check_symbols(stocks, body.symbols)
    return maker.to_dict(db, maker.start(db, user.id, body.wish, body.symbols))


@router.get("/{idea_id}")
def get_idea(
    idea_id: int,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    maker: StrategyMaker = Depends(get_strategy_maker),
):
    return maker.to_dict(db, _own(db, user, idea_id))


@router.post("/{idea_id}/adopt")
def adopt_idea(
    idea_id: int,
    body: StrategyIdeaAdoptRequest,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    maker: StrategyMaker = Depends(get_strategy_maker),
):
    idea = _own(db, user, idea_id)
    if idea.status != "DONE" or body.candidate >= len(idea.result["candidates"]):
        raise ProjectException(ErrorCode.STRATEGY404_2)
    return config_to_dict(maker.adopt(db, idea, body.candidate))
