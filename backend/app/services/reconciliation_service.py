"""Morning check (stage 3): do the broker's holdings match the app's fills?

A mismatch means an order was lost, sent twice or made outside the app, so
automatic trading stops until the user has looked at it.
"""
from __future__ import annotations

import threading

from sqlalchemy import case, func, or_, select
from sqlalchemy.orm import Session

from app.core.logger import logger
from app.schemas.trading import Fill, Order, Reconciliation, RiskLimit
from app.services import audit, risk_manager
from app.services.notification_service import NotificationService
from app.services.order_service import ACCOUNT, IN_FLIGHT, OrderService, risk_for, utc_now


def latest(db: Session) -> Reconciliation | None:
    return db.scalar(
        select(Reconciliation)
        .where(Reconciliation.account_type == ACCOUNT)
        .order_by(Reconciliation.day.desc())
        .limit(1)
    )


def resume_auto(db: Session, user_id: int) -> None:
    """Called by the API: the user accepts the broker's holdings and restarts."""
    risk = risk_for(db, user_id)
    if risk.auto_halted_at is None:
        return
    now = utc_now()
    row = latest(db)
    if row is not None and not row.ok:
        row.accepted_at = now
    risk.auto_halted_at = None
    risk.auto_halt_reason = None
    audit.record(db, f"user:{user_id}", "auto_resumed")
    db.commit()


def describe(differences: list[dict]) -> str:
    shown = [
        f"{d['symbol']} 앱 {d['expected']}주 / 증권사 {d['actual']}주" for d in differences[:3]
    ]
    more = len(differences) - len(shown)
    return ", ".join(shown) + (f" 외 {more}종목" if more else "")


class ReconciliationService:

    def __init__(self, orders: OrderService, notifications: NotificationService):
        self.orders = orders
        self.notifications = notifications
        self._lock = threading.Lock()

    def run(self, db: Session) -> Reconciliation | None:
        """Check once per day. None: not possible yet, call again later."""
        with self._lock:
            today = self.orders.today()
            row = db.scalar(select(Reconciliation).where(
                Reconciliation.account_type == ACCOUNT, Reconciliation.day == today
            ))
            return row or self._check(db, today)

    def _check(self, db: Session, today) -> Reconciliation | None:
        # Settle what is left from earlier days first. While an order is still
        # open its fills keep changing, so there is nothing firm to compare.
        self.orders.sync_fills(db)
        if db.scalar(select(func.count()).select_from(Order).where(Order.status.in_(IN_FLIGHT))):
            logger.info("진행 중인 주문이 있어 잔고 비교를 미룹니다.")
            return None
        last_fill_id = db.scalar(select(func.max(Fill.id))) or 0
        balance = self.orders.sync_account(db)
        if balance is None:
            return None
        actual = {h.symbol: h.quantity for h in balance.holdings if h.quantity}

        baseline = db.scalar(
            select(Reconciliation)
            .where(
                Reconciliation.account_type == ACCOUNT,
                or_(Reconciliation.ok.is_(True), Reconciliation.accepted_at.is_not(None)),
            )
            .order_by(Reconciliation.day.desc())
            .limit(1)
        )
        risks = db.scalars(select(RiskLimit)).all()
        ordering = any(r.automation_mode in risk_manager.ORDER_MODES for r in risks)
        if baseline is None or not ordering:
            # First run, or the app places no orders now: whatever the broker
            # holds is the starting point.
            differences = []
        else:
            expected = self._expected(db, baseline, last_fill_id)
            differences = [
                {"symbol": s, "expected": expected.get(s, 0), "actual": actual.get(s, 0)}
                for s in sorted(expected.keys() | actual.keys())
                if expected.get(s, 0) != actual.get(s, 0)
            ]

        now = self.orders.clock()
        row = Reconciliation(
            account_type=ACCOUNT, day=today, checked_at=now, ok=not differences,
            holdings=actual, differences=differences, last_fill_id=last_fill_id,
        )
        db.add(row)
        text = describe(differences)
        if differences:
            for risk in risks:
                risk.auto_halted_at = now
                risk.auto_halt_reason = f"증권사 잔고와 앱 기록이 다릅니다: {text}"
        audit.record(
            db, "worker", "reconciled" if row.ok else "reconcile_mismatch",
            today.isoformat(), differences=differences,
        )
        db.commit()
        if differences:
            logger.error("잔고 불일치, 자동 매매를 멈춥니다: %s", text)
            for risk in risks:
                self.notifications.send(
                    db, risk.user_id, "자동 매매 멈춤 · 잔고가 다릅니다",
                    f"{text}. 앱 대시보드에서 확인한 뒤 다시 시작해 주세요.",
                    {"type": "reconciliation"},
                )
        return row

    @staticmethod
    def _expected(db: Session, baseline: Reconciliation, last_fill_id: int) -> dict[str, int]:
        expected = dict(baseline.holdings)
        signed = case((Order.side == "BUY", Fill.quantity), else_=-Fill.quantity)
        for symbol, change in db.execute(
            select(Order.symbol, func.sum(signed))
            .join(Order, Fill.order_id == Order.id)
            .where(
                Order.account_type == ACCOUNT,
                Fill.id > baseline.last_fill_id,
                Fill.id <= last_fill_id,
            )
            .group_by(Order.symbol)
        ):
            expected[symbol] = expected.get(symbol, 0) + int(change)
        return {symbol: quantity for symbol, quantity in expected.items() if quantity}
