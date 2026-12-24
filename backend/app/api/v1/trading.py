from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.security import get_current_user
from app.schemas.app_requests import TradingSettingsUpdateRequest
from app.core.config import settings
from app.schemas.trading import AccountSnapshot, BrokerStatus, Order, RiskLimit, WorkerHeartbeat
from app.schemas.user import User
from app.services import audit, reconciliation_service
from app.services.order_service import ACCOUNT, aware
from app.services.risk_manager import Limits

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
    limits = Limits.from_risk(risk)
    return {
        "kill_switch": risk.kill_switch,
        "automation_mode": risk.automation_mode,
        "max_order_amount": risk.max_order_amount,
        "max_daily_loss": risk.max_daily_loss,
        "max_positions": risk.max_positions,
        "max_weight_per_symbol": risk.max_weight_per_symbol,
        "whitelist": risk.whitelist,
        "stop_loss_rate": risk.stop_loss_rate,
        "stop_loss_auto": risk.stop_loss_auto,
        "market_filter": risk.market_filter,
        # Limits the risk manager actually uses (server defaults filled in).
        "effective": {
            "max_order_amount": limits.max_order_amount,
            "max_positions": limits.max_positions,
            "max_weight_per_symbol": limits.max_weight_per_symbol,
            "max_daily_loss": limits.max_daily_loss,
            "stop_loss_rate": limits.stop_loss_rate,
        },
    }


@router.get("/settings")
def get_settings(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return _settings_dict(_risk(db, user))


_LIMIT_FIELDS = (
    "max_order_amount", "max_positions", "max_weight_per_symbol", "max_daily_loss", "whitelist",
    "stop_loss_rate",
)
_SWITCHES = ("stop_loss_auto", "market_filter")


@router.patch("/settings")
def update_settings(
    request: TradingSettingsUpdateRequest,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    risk = _risk(db, user)
    actor = f"user:{user.id}"
    if request.kill_switch is not None and request.kill_switch != risk.kill_switch:
        risk.kill_switch = request.kill_switch
        audit.record(db, actor, "kill_switch_on" if request.kill_switch else "kill_switch_off")
    if request.automation_mode is not None and request.automation_mode != risk.automation_mode:
        audit.record(
            db, actor, "automation_mode_changed",
            before=risk.automation_mode, after=request.automation_mode,
        )
        risk.automation_mode = request.automation_mode
    changed = {}
    for name in _LIMIT_FIELDS:
        if name in request.model_fields_set:
            value = getattr(request, name)
            if name == "whitelist":
                value = value or []
            if getattr(risk, name) != value:
                changed[name] = value
                setattr(risk, name, value)
    for name in _SWITCHES:
        value = getattr(request, name)
        if value is not None and getattr(risk, name) != value:
            changed[name] = value
            setattr(risk, name, value)
    if changed:
        audit.record(db, actor, "risk_limits_changed", **changed)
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
    return _status_dict(db, user)


@router.post("/auto/resume")
def resume_auto(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Accept the broker's holdings as the new starting point and restart."""
    reconciliation_service.resume_auto(db, user.id)
    return _status_dict(db, user)


def _status_dict(db: Session, user: User) -> dict:
    alive, beat_at = worker_heartbeat(db)
    risk = _risk(db, user)
    check = reconciliation_service.latest(db)
    snapshot = db.get(AccountSnapshot, ACCOUNT)
    broker = db.get(BrokerStatus, settings.KIS_ENV)
    pending = db.scalar(
        select(func.count()).select_from(Order).where(
            Order.user_id == user.id, Order.status == "PROPOSED"
        )
    )
    return {
        "worker_alive": alive,
        "worker_last_heartbeat": beat_at,
        "kill_switch": risk.kill_switch,
        "automation_mode": risk.automation_mode,
        # The worker has read the KIS paper account at least once.
        "broker_connected": snapshot is not None,
        "broker_synced_at": aware(snapshot.synced_at) if snapshot else None,
        "pending_approvals": pending or 0,
        # Set while automatic trading is stopped by a holdings mismatch.
        "auto_halted_at": aware(risk.auto_halted_at),
        "auto_halt_reason": risk.auto_halt_reason,
        "last_reconciliation": None if check is None else {
            "day": check.day,
            "ok": check.ok,
            "checked_at": aware(check.checked_at),
            "differences": check.differences,
        },
        # None: the worker has no KIS keys. Otherwise the last call's result.
        "broker_status": None if broker is None else {
            "ok": broker.ok,
            "message": broker.message,
            "checked_at": aware(broker.checked_at),
        },
    }
