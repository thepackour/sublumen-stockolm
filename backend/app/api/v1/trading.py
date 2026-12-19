from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.security import get_current_user
from app.schemas.app_requests import TradingSettingsUpdateRequest
from app.schemas.trading import RiskLimit, WorkerHeartbeat
from app.schemas.user import User
from app.services import audit

router = APIRouter(prefix="/api/v1/trading", tags=["Trading"])

HEARTBEAT_STALE_AFTER = timedelta(minutes=3)


def _risk(db: Session, user: User) -> RiskLimit:
    risk = db.scalar(select(RiskLimit).where(RiskLimit.user_id == user.id))
    if risk is None:
        risk = RiskLimit(user_id=user.id)
        db.add(risk)
        db.commit()
    return risk


def _settings_dict(risk: RiskLimit) -> dict:
    return {
        "kill_switch": risk.kill_switch,
        "automation_mode": risk.automation_mode,
        "max_order_amount": risk.max_order_amount,
        "max_daily_loss": risk.max_daily_loss,
        "max_positions": risk.max_positions,
        "max_weight_per_symbol": risk.max_weight_per_symbol,
        "whitelist": risk.whitelist,
    }


@router.get("/settings")
def get_settings(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return _settings_dict(_risk(db, user))


@router.patch("/settings")
def update_settings(
    request: TradingSettingsUpdateRequest,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    risk = _risk(db, user)
    if request.kill_switch is not None and request.kill_switch != risk.kill_switch:
        risk.kill_switch = request.kill_switch
        audit.record(
            db, f"user:{user.id}",
            "kill_switch_on" if request.kill_switch else "kill_switch_off",
        )
    db.commit()
    return _settings_dict(risk)


def worker_heartbeat(db: Session) -> tuple[bool, datetime | None]:
    beat = db.get(WorkerHeartbeat, "worker")
    beat_at = beat.beat_at if beat else None
    if beat_at is not None and beat_at.tzinfo is None:
        beat_at = beat_at.replace(tzinfo=timezone.utc)  # SQLite drops tzinfo
    alive = beat_at is not None and datetime.now(timezone.utc) - beat_at < HEARTBEAT_STALE_AFTER
    return alive, beat_at


@router.get("/status")
def get_status(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    alive, beat_at = worker_heartbeat(db)
    risk = _risk(db, user)
    return {
        "worker_alive": alive,
        "worker_last_heartbeat": beat_at,
        "kill_switch": risk.kill_switch,
        "automation_mode": risk.automation_mode,
    }
