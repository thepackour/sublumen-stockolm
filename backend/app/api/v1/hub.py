"""The hub's daily 매수/매도/유지 decisions, with their reasons."""
from fastapi import APIRouter, Depends, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.security import get_current_user
from app.schemas.trading import AnalysisSummary, HubDecision
from app.schemas.user import User
from app.services import hub_agent, popular_stocks
from app.services.stock_names import stock_names

router = APIRouter(prefix="/api/v1/hub", tags=["Hub"])


@router.get("/popular")
def list_popular(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """The popular stocks of the last picking day."""
    return [popular_stocks.to_dict(row) for row in popular_stocks.latest_picks(db)]


@router.get("/summary")
def latest_summary(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """The explainer's summary of the last day, or null before the first one."""
    row = db.scalar(select(AnalysisSummary).order_by(AnalysisSummary.summary_date.desc()).limit(1))
    return None if row is None else {"date": row.summary_date, "text": row.text}


@router.get("/decisions")
def list_decisions(
    limit: int = Query(default=30, ge=1, le=200),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    rows = db.scalars(
        select(HubDecision)
        .where(HubDecision.user_id == user.id)
        .order_by(HubDecision.decision_date.desc(), HubDecision.id)
        .limit(limit)
    ).all()
    names = stock_names(db, (row.symbol for row in rows))
    return [hub_agent.to_dict(row, names.get(row.symbol)) for row in rows]
