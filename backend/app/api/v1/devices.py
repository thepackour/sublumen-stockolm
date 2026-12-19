from datetime import datetime, timezone

from fastapi import APIRouter, Depends
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.clients.expo_push_client import is_expo_push_token
from app.container import container
from app.core.database import get_db
from app.core.error_code import ErrorCode
from app.core.exceptions import ProjectException
from app.core.security import get_current_user
from app.schemas.app_requests import DeviceRegisterRequest
from app.schemas.trading import Device
from app.schemas.user import User
from app.services import audit
from app.services.notification_service import NotificationService

router = APIRouter(prefix="/api/v1/devices", tags=["Devices"])


def get_notification_service() -> NotificationService:
    return container.notification_service


def _device_dict(device: Device) -> dict:
    return {
        "id": device.id,
        "platform": device.platform,
        "name": device.name,
        "active": device.active,
        "last_seen_at": device.last_seen_at,
    }


@router.get("")
def list_devices(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    devices = db.scalars(select(Device).where(Device.user_id == user.id)).all()
    return [_device_dict(device) for device in devices]


@router.post("")
def register_device(
    request: DeviceRegisterRequest,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if not is_expo_push_token(request.expo_push_token):
        raise ProjectException(ErrorCode.PUSH400_1)
    device = db.scalar(
        select(Device).where(Device.expo_push_token == request.expo_push_token)
    )
    if device is None:
        device = Device(expo_push_token=request.expo_push_token, user_id=user.id)
        db.add(device)
        audit.record(db, f"user:{user.id}", "device_registered", request.platform)
    device.user_id = user.id
    device.platform = request.platform
    device.name = request.name
    device.active = True
    device.last_seen_at = datetime.now(timezone.utc)
    db.commit()
    return _device_dict(device)


@router.delete("/{device_id}")
def delete_device(
    device_id: int,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    device = db.get(Device, device_id)
    if device is None or device.user_id != user.id:
        raise ProjectException(ErrorCode.DEVICE404_1)
    db.delete(device)
    audit.record(db, f"user:{user.id}", "device_removed", str(device_id))
    db.commit()
    return {"deleted": device_id}


@router.post("/test-push")
def send_test_push(
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    service: NotificationService = Depends(get_notification_service),
):
    result = service.send_test(db, user.id)
    return {"sent": result.sent, "failed": result.failed}
