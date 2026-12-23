from fastapi import APIRouter, Depends, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.security import get_current_user
from app.schemas.trading import WeeklyReport
from app.schemas.user import User

router = APIRouter(prefix="/api/v1/reports", tags=["Reports"])


@router.get("/weekly")
def weekly_reports(
    limit: int = Query(default=8, ge=1, le=52),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    reports = db.scalars(
        select(WeeklyReport)
        .where(WeeklyReport.user_id == user.id)
        .order_by(WeeklyReport.week_start.desc())
        .limit(limit)
    )
    return [
        {"id": r.id, "week_start": r.week_start, "week_end": r.week_end, **r.data}
        for r in reports
    ]
