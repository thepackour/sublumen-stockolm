"""Weekly trading report (stage 3). Every number comes from the database; no LLM."""
from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.logger import logger
from app.schemas.trading import (
    AccountDaily,
    Fill,
    Order,
    Reconciliation,
    RiskLimit,
    Signal,
    StrategyConfig,
    WeeklyReport,
)
from app.services import risk_manager
from app.services.notification_service import NotificationService
from app.services.order_service import ACCOUNT, aware, market_tz
from app.services.scorecard import Scorecard


def last_completed_week(today: date) -> tuple[date, date]:
    """Monday to Friday of the latest week whose Friday is over."""
    friday = today - timedelta(days=(today.weekday() - 4) % 7 or 7)
    return friday - timedelta(days=4), friday


def _utc(day: date) -> datetime:
    return datetime.combine(day, time(0), tzinfo=market_tz()).astimezone(timezone.utc)


def realized_profit(fills: list[tuple[Fill, Order]], start: datetime) -> tuple[float, int]:
    """Average-cost profit of sells since ``start``, before fees and tax.

    Also returns how many sold shares were not bought through the app: their
    cost is unknown, so they are left out of the profit.
    """
    held: dict[str, tuple[int, float]] = {}
    profit, unknown = 0.0, 0
    for fill, order in fills:
        quantity, cost = held.get(order.symbol, (0, 0.0))
        if order.side == "BUY":
            held[order.symbol] = (quantity + fill.quantity, cost + fill.quantity * fill.price)
            continue
        known = min(quantity, fill.quantity)
        average = cost / quantity if quantity else 0.0
        if aware(fill.filled_at) >= start:
            profit += known * (fill.price - average)
            unknown += fill.quantity - known
        held[order.symbol] = (quantity - known, cost - known * average)
    return profit, unknown


class WeeklyReportService:

    def __init__(self, notifications: NotificationService, scorecard: Scorecard | None = None):
        self.notifications = notifications
        self.scorecard = scorecard

    def run(self, db: Session, today: date) -> list[WeeklyReport]:
        """Create and push the last week's report once per user."""
        start, end = last_completed_week(today)
        created = []
        for risk in db.scalars(select(RiskLimit)).all():
            existing = db.scalar(select(WeeklyReport).where(
                WeeklyReport.user_id == risk.user_id, WeeklyReport.week_start == start
            ))
            if existing is not None:
                # Prices could not be read on the first try.
                if "scorecard" not in existing.data and (
                    scores := self._scores(db, risk.user_id, end)
                ):
                    existing.data = {**existing.data, **scores}
                    db.commit()
                continue
            data = self.build(db, risk.user_id, start, end)
            if risk.automation_mode not in risk_manager.ORDER_MODES and not data["orders"]:
                continue  # signal alerts only: nothing was traded
            data |= self._scores(db, risk.user_id, end)
            report = WeeklyReport(
                user_id=risk.user_id, week_start=start, week_end=end, data=data
            )
            db.add(report)
            db.commit()
            created.append(report)
            self.notifications.send(
                db, risk.user_id, f"주간 매매 리포트 · {start:%-m/%-d}~{end:%-m/%-d}",
                self.summary(data), {"type": "weekly_report", "report_id": report.id},
            )
        return created

    def _scores(self, db: Session, user_id: int, end: date) -> dict:
        """The scorecard, or {} when it failed: the report goes out without it."""
        if self.scorecard is None:
            return {}
        try:
            return {"scorecard": self.scorecard.build(db, user_id, end)}
        except Exception:
            logger.exception("성적표를 만들지 못했습니다.")
            db.rollback()
            return {}

    def build(self, db: Session, user_id: int, start: date, end: date) -> dict:
        begin, finish = _utc(start), _utc(end + timedelta(days=1))
        # Orders are made after the close and sent the next trading day, so an
        # order belongs to the week in which it ended.
        orders = [
            order for order in db.scalars(select(Order).where(
                Order.user_id == user_id, Order.account_type == ACCOUNT
            ))
            if begin <= aware(order.submitted_at or order.expires_at or order.created_at) < finish
        ]
        fills = db.execute(
            select(Fill, Order).join(Order, Fill.order_id == Order.id)
            .where(
                Order.user_id == user_id, Order.account_type == ACCOUNT, Fill.filled_at < finish
            )
            .order_by(Fill.id)
        ).all()
        week_fills = [(f, o) for f, o in fills if aware(f.filled_at) >= begin]
        profit, unknown = realized_profit(fills, begin)

        def amount(side: str) -> float:
            return sum(f.quantity * f.price for f, o in week_fills if o.side == side)

        def count(*statuses: str) -> int:
            return sum(1 for order in orders if order.status in statuses)

        signals = db.scalars(
            select(Signal.id)
            .join(StrategyConfig, Signal.strategy_config_id == StrategyConfig.id)
            .where(
                StrategyConfig.user_id == user_id,
                Signal.signal_date >= start, Signal.signal_date <= end,
            )
        ).all()
        # Signals the hub read are not missed orders: it may have chosen 유지.
        unanswered = set(db.scalars(
            select(Signal.id).where(Signal.id.in_(signals), Signal.status != "REVIEWED")
        )) if signals else set()
        ordered = set(db.scalars(
            select(Order.signal_id).where(Order.signal_id.in_(signals))
        )) if signals else set()
        checks = db.scalars(select(Reconciliation).where(
            Reconciliation.account_type == ACCOUNT,
            Reconciliation.day >= start, Reconciliation.day <= end,
        )).all()

        return {
            "signals": len(signals),
            "signals_without_order": len([s for s in unanswered if s not in ordered]),
            "orders": len(orders),
            "auto_orders": sum(1 for order in orders if order.is_auto),
            "filled": count("FILLED"),
            "partial": count("PARTIAL", "UNFILLED"),
            "vetoed": count("VETOED"),
            "rejected": count("REJECTED"),
            "failed": count("FAILED", "UNKNOWN", "SUBMITTING"),
            # Approved by the user or the rules, but never sent.
            "missed": sum(
                1 for order in orders if order.status == "EXPIRED" and order.approved_at
            ),
            "buy_amount": round(amount("BUY")),
            "sell_amount": round(amount("SELL")),
            "realized_profit": round(profit),
            "unknown_cost_quantity": unknown,
            "account": self._account(db, start, end),
            "checks_ok": sum(1 for check in checks if check.ok),
            "checks_mismatch": sum(1 for check in checks if not check.ok),
        }

    @staticmethod
    def _account(db: Session, start: date, end: date) -> dict | None:
        def last_before(day: date) -> AccountDaily | None:
            return db.scalar(
                select(AccountDaily)
                .where(AccountDaily.account_type == ACCOUNT, AccountDaily.day < day)
                .order_by(AccountDaily.day.desc())
                .limit(1)
            )

        last = last_before(end + timedelta(days=1))
        if last is None:
            return None
        first = last_before(start)
        change = round(last.total_value - first.total_value) if first else None
        return {
            "total_value": round(last.total_value),
            "change": change,
            "change_rate": (
                round(change / first.total_value * 100, 2) if first and first.total_value else None
            ),
        }

    @staticmethod
    def summary(data: dict) -> str:
        parts = [f"체결 {data['filled']}건"]
        account = data["account"]
        if account and account["change"] is not None:
            parts.append(f"총자산 {account['change']:+,}원 ({account['change_rate'] or 0:+.2f}%)")
        problems = data["failed"] + data["missed"]
        if problems:
            parts.append(f"실패·누락 {problems}건")
        if data["checks_mismatch"]:
            parts.append(f"잔고 불일치 {data['checks_mismatch']}일")
        return ", ".join(parts) + ". 자세한 내용은 앱 주문 탭에 있습니다."
