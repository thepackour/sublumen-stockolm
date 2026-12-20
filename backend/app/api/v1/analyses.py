"""Deep stock analysis for the app's analysis tab (login required)."""
from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.container import container
from app.core.database import get_db
from app.core.error_code import ErrorCode
from app.core.exceptions import ProjectException
from app.core.security import get_current_user
from app.schemas.app_requests import AnalysisChatRequest, StockAnalysisRequest
from app.schemas.trading import StockAnalysis
from app.schemas.user import User
from app.services.stock_analysis_service import StockAnalysisService

router = APIRouter(prefix="/api/v1/analyses", tags=["Analysis"])


def get_stock_analysis_service() -> StockAnalysisService:
    return container.stock_analysis_service


def _own(db: Session, user: User, analysis_id: int) -> StockAnalysis:
    analysis = db.get(StockAnalysis, analysis_id)
    if analysis is None or analysis.user_id != user.id:
        raise ProjectException(ErrorCode.ANALYSIS404_1)
    return analysis


@router.get("")
def list_analyses(
    symbol: str | None = Query(default=None, max_length=20),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    service: StockAnalysisService = Depends(get_stock_analysis_service),
):
    """Without symbol: the latest finished analysis per stock (home cards).
    With symbol: the running or still-valid analysis of that stock, if any."""
    if symbol is None:
        return service.latest_per_symbol(db, user.id)
    row = service.latest_for_symbol(db, user.id, symbol)
    return [service.to_dict(row)] if row else []


@router.post("")
def start_analysis(
    body: StockAnalysisRequest,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    service: StockAnalysisService = Depends(get_stock_analysis_service),
):
    stock = service.overview_service.stock_search_service.find_by_symbol(body.symbol)
    analysis, reused = service.start(db, user.id, stock.symbol, stock.name)
    return {**service.to_dict(analysis), "reused": reused}


@router.get("/{analysis_id}")
def get_analysis(
    analysis_id: int,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    service: StockAnalysisService = Depends(get_stock_analysis_service),
):
    return service.to_dict(_own(db, user, analysis_id))


@router.post("/{analysis_id}/chat")
def chat_about_analysis(
    analysis_id: int,
    body: AnalysisChatRequest,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    service: StockAnalysisService = Depends(get_stock_analysis_service),
):
    analysis = _own(db, user, analysis_id)
    if analysis.status != "DONE":
        raise ProjectException(ErrorCode.ANALYSIS400_1)
    answer = service.chat(analysis, [m.model_dump() for m in body.messages])
    return {"answer": answer}
