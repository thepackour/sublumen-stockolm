from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.clients.expo_push_client import ExpoPushClient, PushMessage, PushResult
from app.core.logger import logger
from app.schemas.trading import Device, Signal
from app.services import audit

_SIDE_LABEL = {"BUY": "매수", "SELL": "매도"}


class NotificationService:

    def __init__(self, push_client: ExpoPushClient):
        self.push = push_client

    def _send(self, db: Session, user_id: int, title: str, body: str, data: dict) -> PushResult:
        devices = db.scalars(
            select(Device).where(Device.user_id == user_id, Device.active.is_(True))
        ).all()
        if not devices:
            logger.info("사용자 %d에게 등록된 기기가 없어 알림을 보내지 않습니다.", user_id)
            return PushResult()

        result = self.push.send([
            PushMessage(
                to=device.expo_push_token,
                title=title,
                body=body,
                data=data,
                channel_id="signals",
            )
            for device in devices
        ])
        if result.invalid_tokens:
            for device in devices:
                if device.expo_push_token in result.invalid_tokens:
                    device.active = False
            db.commit()
        return result

    def send(self, db: Session, user_id: int, title: str, body: str, data: dict) -> PushResult:
        return self._send(db, user_id, title, body, data)

    def send_signal(self, db: Session, user_id: int, signal: Signal, config_name: str) -> PushResult:
        side = _SIDE_LABEL.get(signal.side, signal.side)
        title = f"{side} 신호 · {signal.symbol}"
        body = (
            f"[{config_name}] {signal.reason} "
            f"종가 {signal.close_price:,.0f}. 주문은 직접 판단해 주세요."
        )
        result = self._send(
            db,
            user_id,
            title,
            body,
            {"type": "signal", "signal_id": signal.id, "symbol": signal.symbol},
        )
        if result.sent:
            signal.status = "NOTIFIED"
            signal.notified_at = datetime.now(timezone.utc)
        audit.record(
            db, "worker", "signal_notified", signal.dedup_key,
            sent=result.sent, failed=result.failed,
        )
        db.commit()
        return result

    def send_test(self, db: Session, user_id: int) -> PushResult:
        return self._send(
            db, user_id, "Stock-olm 테스트 알림", "알림이 잘 도착했습니다.", {"type": "test"}
        )
