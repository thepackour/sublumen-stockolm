from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.clients.expo_push_client import ExpoPushClient, PushMessage, PushResult
from app.core.logger import logger
from app.schemas.trading import Device, HubDecision, Order, Signal
from app.services import agent_reports, audit
from app.services.stock_names import stock_label

_SIDE_LABEL = {"BUY": "매수", "SELL": "매도"}


class NotificationService:

    def __init__(self, push_client: ExpoPushClient):
        self.push = push_client

    def _send(
        self, db: Session, user_id: int, title: str, body: str, data: dict,
        channel_id: str = "signals",
    ) -> PushResult:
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
                channel_id=channel_id,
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

    def send_signal(
        self, db: Session, user_id: int, signal: Signal, config_name: str,
        note: str = "주문은 직접 판단해 주세요.",
    ) -> PushResult:
        side = _SIDE_LABEL.get(signal.side, signal.side)
        title = f"{side} 신호 · {stock_label(db, signal.symbol)}"
        body = (
            f"[{config_name}] {signal.reason} "
            f"종가 {signal.close_price:,.0f}. {note}"
            f"{agent_reports.push_note(db, signal.symbol)}"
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

    def send_hub_decision(self, db: Session, decision: HubDecision, why: str) -> PushResult:
        """A BUY or SELL of the hub that did not become an order."""
        return self._send(
            db,
            decision.user_id,
            f"허브 판단: {_SIDE_LABEL[decision.action]} · {stock_label(db, decision.symbol)}",
            f"{why} {decision.note}.",
            {"type": "hub", "decision_id": decision.id, "symbol": decision.symbol},
        )

    def send_test(self, db: Session, user_id: int) -> PushResult:
        return self._send(
            db, user_id, "Stock-olm 테스트 알림", "알림이 잘 도착했습니다.", {"type": "test"}
        )

    def send_order_proposal(
        self, db: Session, order: Order, config_name: str, why: str | None = None
    ) -> PushResult:
        """``why``: the reason in plain words, in place of the agents' opinions."""
        side = _SIDE_LABEL.get(order.side, order.side)
        amount = order.quantity * (order.estimated_price or 0)
        if order.is_auto:
            title = f"{'손절 ' * order.is_stop_loss}{side} 자동 주문 예정 · {stock_label(db, order.symbol)} {order.quantity}주"
            note = "다음 장 시작 뒤 시장가로 자동 주문합니다. 원하지 않으면 앱에서 취소하세요."
        else:
            title = f"{'손절 ' * order.is_stop_loss}{side} 승인 요청 · {stock_label(db, order.symbol)} {order.quantity}주"
            note = "앱에서 승인하면 다음 장 시작 뒤 시장가로 주문합니다."
        body = f"약 {amount:,.0f}원 (모의투자). {note}"
        if why:
            body = f"{why}\n{body}"
        else:
            body = f"[{config_name}] {body}{agent_reports.push_note(db, order.symbol)}"
        result = self._send(
            db,
            order.user_id,
            title,
            body,
            {"type": "order", "order_id": order.id, "symbol": order.symbol},
        )
        audit.record(
            db, "worker", "order_proposal_notified", order.idempotency_key,
            sent=result.sent, failed=result.failed,
        )
        db.commit()
        return result

    def send_order_update(self, db: Session, order: Order, title: str, body: str) -> PushResult:
        return self._send(
            db,
            order.user_id,
            title,
            body,
            {"type": "order", "order_id": order.id, "symbol": order.symbol},
        )
