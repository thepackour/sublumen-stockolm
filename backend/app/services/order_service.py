"""Roadmap stages 2 and 3: orders on the KIS paper account.

Flow (no LLM in this file):

1. After the close the worker turns each BUY or SELL of the hub into an order
   proposal (or each technical signal, with HUB_ENABLED=false).
   The risk manager sizes it and may veto it. The user gets a push.
2. The user approves or rejects in the app. The API only changes the status;
   it has no broker keys and never sends orders.
3. In market hours the worker re-checks every approved order with fresh
   prices and balance, and only then sends a market order.
4. The worker reads fills and the balance back from the broker.

Stage 3 (PAPER_AUTO) skips step 2: a proposal that passes the risk manager is
approved at once (``is_auto``), and can be cancelled in the app until it is
sent. A holding that closed too far below its buy price is sold whatever the
hub thinks (``stop_losses``); that sell skips step 2 too if the user chose so.
Automatic orders also need that day's holdings check
(``reconciliation_service``) to have passed. Orders of the hub always wait for
the user, in PAPER_AUTO too, until its record has been reviewed.
"""
from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
from typing import Callable
from zoneinfo import ZoneInfo

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app.clients.kis_client import (
    Balance,
    KisClient,
    KisError,
    KisUncertainError,
    same_order_id,
)
from app.core.config import settings
from app.core.error_code import ErrorCode
from app.core.exceptions import ProjectException
from app.core.logger import logger
from app.core.market_calendar import next_trading_day
from app.schemas.trading import (
    AccountDaily,
    AccountSnapshot,
    BrokerStatus,
    Fill,
    HubDecision,
    Order,
    Position,
    Reconciliation,
    RiskLimit,
    Signal,
    StrategyConfig,
)
from app.services import audit, hub_agent, risk_manager
from app.services.notification_service import NotificationService
from app.services.stock_names import stock_names

ACCOUNT = "PAPER"
PAPER_AUTO = "PAPER_AUTO"
_SIDE = {"BUY": "매수", "SELL": "매도"}
# An approval is good until 15:00 on the next trading day after the signal.
EXPIRY_TIME = time(15, 0)
OPEN_STATUSES = ("PROPOSED", "APPROVED")
# Sent to the broker (or being sent), final result not known yet.
IN_FLIGHT = ("SUBMITTING", "SUBMITTED", "UNKNOWN")
# A worker that died while sending leaves SUBMITTING behind. After this long
# it is treated as UNKNOWN and looked up in the broker's order list.
SUBMITTING_TIMEOUT = timedelta(minutes=5)


def market_tz() -> ZoneInfo:
    return ZoneInfo(settings.MARKET_TIMEZONE)


def aware(value: datetime | None) -> datetime | None:
    if value is not None and value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)  # SQLite drops tzinfo
    return value


def proposal_expiry(signal_date: date) -> datetime:
    local = datetime.combine(next_trading_day(signal_date), EXPIRY_TIME, tzinfo=market_tz())
    return local.astimezone(timezone.utc)  # stored in UTC (SQLite drops tzinfo)


def risk_for(db: Session, user_id: int) -> RiskLimit:
    risk = db.scalar(select(RiskLimit).where(RiskLimit.user_id == user_id))
    if risk is None:
        risk = RiskLimit(user_id=user_id)
        db.add(risk)
        db.flush()
    return risk


def account_from_balance(balance: Balance) -> risk_manager.Account:
    # D+2 cash already subtracts unsettled buys; use the smaller of the two.
    known = [value for value in (balance.cash, balance.settled_cash) if value > 0]
    return risk_manager.Account(
        cash=min(known) if known else 0.0,
        total_value=balance.total_value,
        asset_change=balance.asset_change,
        holdings={h.symbol: (h.quantity, h.value) for h in balance.holdings},
    )


# ---- called by the API (no broker access) --------------------------------------

def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def approve(db: Session, user_id: int, order: Order, now: datetime | None = None) -> Order:
    now = now or utc_now()
    if order.status != "PROPOSED":
        raise ProjectException(ErrorCode.ORDER409_1)
    if aware(order.expires_at) and aware(order.expires_at) <= now:
        raise ProjectException(ErrorCode.ORDER409_2)
    if risk_for(db, user_id).kill_switch:
        raise ProjectException(ErrorCode.ORDER409_3)
    order.status = "APPROVED"
    order.approved_at = now
    _set_signal_status(db, order, "APPROVED")
    audit.record(db, f"user:{user_id}", "order_approved", order.idempotency_key)
    db.commit()
    return order


def _claim(db: Session, order: Order, allowed: tuple[str, ...], **values) -> bool:
    """Change the status only if it is still one of ``allowed`` in the database.

    The user can cancel in the app at the moment the worker sends the order;
    exactly one of the two wins.
    """
    result = db.execute(
        update(Order)
        .where(Order.id == order.id, Order.status.in_(allowed))
        .values(**values)
        .execution_options(synchronize_session=False)
    )
    if result.rowcount != 1:
        db.rollback()
        db.refresh(order)
        return False
    for name, value in values.items():
        setattr(order, name, value)
    return True


def reject(db: Session, user_id: int, order: Order) -> Order:
    if not _claim(db, order, OPEN_STATUSES, status="REJECTED"):
        raise ProjectException(ErrorCode.ORDER409_1)
    _set_signal_status(db, order, "REJECTED")
    audit.record(db, f"user:{user_id}", "order_rejected", order.idempotency_key)
    db.commit()
    return order


def _set_signal_status(db: Session, order: Order, status: str):
    if order.signal_id is not None:
        signal = db.get(Signal, order.signal_id)
        if signal is not None:
            signal.status = status


# ---- worker side ---------------------------------------------------------------

class OrderService:

    def __init__(
        self,
        broker_factory: Callable[[], KisClient | None],
        notifications: NotificationService,
        clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
        buy_danger: Callable[[str], str | None] | None = None,
        explain: Callable[[HubDecision, str], str] | None = None,
        market_block: Callable[[date], str | None] | None = None,
    ):
        """``buy_danger(symbol)``: reason not to buy, asked just before a hub order.
        ``explain(decision, stock name)``: the reason to put in a push.
        ``market_block(day)``: reason to buy nothing that day (market filter)."""
        self._broker_factory = broker_factory
        self._broker: KisClient | None = None
        self._config_error: str | None = None
        self.notifications = notifications
        self._clock = clock
        self._buy_danger = buy_danger
        self._explain = explain
        self._market_block = market_block
        self._closed_day: date | None = None  # broker said: not a business day

    def today(self) -> date:
        return self.clock().astimezone(market_tz()).date()

    def clock(self) -> datetime:
        return self._clock().astimezone(timezone.utc)

    @property
    def broker(self) -> KisClient | None:
        if self._broker is None:
            try:
                self._broker = self._broker_factory()
                self._config_error = None
            except ValueError as exc:
                logger.error("KIS 설정 오류: %s", exc)
                self._config_error = f"설정 오류: {exc}"
                return None
        return self._broker

    def _record_status(self, db: Session, ok: bool, message: str | None):
        db.merge(BrokerStatus(
            env=settings.KIS_ENV, ok=ok, message=message, checked_at=self.clock(),
        ))
        db.commit()

    # account ------------------------------------------------------------------

    def sync_account(self, db: Session) -> Balance | None:
        """Read the balance and store it. None when the broker is not reachable."""
        broker = self.broker
        if broker is None:
            if self._config_error:
                self._record_status(db, False, self._config_error)
            return None
        try:
            balance = broker.balance()
        except Exception as exc:  # also unexpected answers: keep the jobs alive
            logger.warning("KIS 잔고 조회 실패: %s", exc)
            db.rollback()
            self._record_status(db, False, f"잔고 조회 실패: {exc}"[:500])
            return None
        now = self.clock()
        snapshot = db.get(AccountSnapshot, ACCOUNT) or AccountSnapshot(account_type=ACCOUNT)
        snapshot.cash = balance.cash
        snapshot.settled_cash = balance.settled_cash
        snapshot.stock_value = balance.stock_value
        snapshot.total_value = balance.total_value
        snapshot.profit_loss = balance.profit_loss
        snapshot.asset_change = balance.asset_change
        snapshot.synced_at = now
        db.merge(snapshot)
        db.merge(BrokerStatus(env=settings.KIS_ENV, ok=True, message=None, checked_at=now))

        db.merge(AccountDaily(
            account_type=ACCOUNT, day=self.today(), total_value=balance.total_value,
            cash=balance.cash, stock_value=balance.stock_value,
        ))

        held = {h.symbol: h for h in balance.holdings}
        for position in db.scalars(select(Position).where(Position.account_type == ACCOUNT)):
            if position.symbol not in held:
                db.delete(position)
        for symbol, holding in held.items():
            position = db.scalar(select(Position).where(
                Position.account_type == ACCOUNT, Position.symbol == symbol
            ))
            if position is None:
                position = Position(account_type=ACCOUNT, symbol=symbol)
                db.add(position)
            position.quantity = holding.quantity
            position.average_price = holding.average_price
            position.name = holding.name or None
            # Without a price the broker's profit means nothing either.
            priced = holding.current_price > 0
            position.current_price = holding.current_price if priced else None
            position.profit_loss = holding.profit_loss if priced else None
        db.commit()
        return balance

    # 1. proposals ---------------------------------------------------------------

    def handle_new_signals(self, db: Session, signals: list[Signal]) -> list[Order]:
        """Turn the day's signals into proposals, or plain alerts in SIGNAL_ONLY mode."""
        if not signals:
            return []
        balance: Balance | None = None
        balance_read = False
        created: list[Order] = []
        for signal in signals:
            config = db.get(StrategyConfig, signal.strategy_config_id)
            risk = risk_for(db, config.user_id)
            if risk.automation_mode not in risk_manager.ORDER_MODES:
                self.notifications.send_signal(db, config.user_id, signal, config.name)
                continue
            if signal.side == "BUY" and risk.market_filter and self._market_block:
                if blocked := self._market_block(signal.signal_date):
                    self.notifications.send_signal(
                        db, config.user_id, signal, config.name, note=f"{blocked}.",
                    )
                    continue
            if not balance_read:
                balance = self.sync_account(db)
                balance_read = True
            if balance is None:
                self.notifications.send_signal(
                    db, config.user_id, signal, config.name,
                    note="증권사 연결이 안 되어 주문은 만들지 못했습니다.",
                )
                continue
            order = self._propose(
                db, key=f"signal:{signal.id}", risk=risk, account=account_from_balance(balance),
                symbol=signal.symbol, side=signal.side, price=signal.close_price,
                reason=signal.reason, day=signal.signal_date,
                is_auto=risk.automation_mode == PAPER_AUTO, signal_id=signal.id,
            )
            if order is None:
                continue
            created.append(order)
            if order.status in OPEN_STATUSES:
                self.notifications.send_order_proposal(db, order, config.name)
                signal.status = "NOTIFIED"
                signal.notified_at = self.clock()
                db.commit()
            else:
                self.notifications.send_signal(
                    db, config.user_id, signal, config.name,
                    note=f"리스크 관리에서 주문을 막았습니다: {order.veto_reason}",
                )
        return created

    def stop_losses(self, db: Session, day: date) -> list[Order]:
        """After the close, propose to sell every holding that fell too far.

        Runs before the hub's orders, so that a stop-loss takes precedence.
        """
        # The account belongs to the first user who trades with it.
        risk = db.scalar(
            select(RiskLimit)
            .where(
                RiskLimit.automation_mode.in_(risk_manager.ORDER_MODES),
                RiskLimit.kill_switch.is_(False),
            )
            .order_by(RiskLimit.id).limit(1)
        )
        rate = risk_manager.Limits.from_risk(risk).stop_loss_rate if risk else 0
        if not rate:
            return []
        self.expire_stale(db)
        balance = self.sync_account(db)
        if balance is None:
            raise RuntimeError("잔고를 읽지 못해 손절을 확인하지 못했습니다.")
        created = []
        for holding in balance.holdings:
            if holding.quantity < 1 or holding.average_price <= 0 or holding.current_price <= 0:
                continue
            fall = 1 - holding.current_price / holding.average_price
            if fall < rate - 1e-9:
                continue
            if db.scalar(select(Order.id).where(
                Order.account_type == ACCOUNT, Order.symbol == holding.symbol,
                Order.status.in_(OPEN_STATUSES + IN_FLIGHT),
            )) is not None:
                continue
            # While the holdings do not match, only the user can decide.
            is_auto = risk_manager.auto_allowed(risk, True) and risk.auto_halted_at is None
            why = f"산 가격보다 {fall * 100:.1f}% 떨어져 손절 기준({rate * 100:g}%)에 닿았어요."
            order = self._propose(
                db, key=f"stop:{day.isoformat()}:{holding.symbol}", risk=risk,
                account=account_from_balance(balance), symbol=holding.symbol, side="SELL",
                price=holding.current_price, reason=why, day=day, is_auto=is_auto,
            )
            if order is None:
                continue
            created.append(order)
            if order.status in OPEN_STATUSES:
                self.notifications.send_order_proposal(db, order, "손절", why=why)
        return created

    def handle_hub_decisions(self, db: Session, decisions: list[HubDecision]) -> list[Order]:
        """Turn the hub's BUY and SELL into proposals, or alerts in SIGNAL_ONLY mode.

        The user has to approve each one, whatever the automation mode is.
        """
        actions = [d for d in decisions if d.action in _SIDE and d.handled_at is None]
        if not actions:
            return []
        created: list[Order] = []
        balance: Balance | None = None
        balance_read = False
        # Popular stocks can bring many buys at once; do not send a push for each.
        popular_alerts = settings.HUB_MAX_BUYS_PER_DAY
        # Sells first, then the buys the hub is most sure of.
        for decision in sorted(actions, key=lambda d: (d.action != "SELL", -d.confidence, d.id)):
            risk = risk_for(db, decision.user_id)
            order = None
            if risk.automation_mode not in risk_manager.ORDER_MODES:
                decision.note = "알림만 받는 모드라 주문은 만들지 않았어요"
            else:
                if not balance_read:
                    balance, balance_read = self.sync_account(db), True
                decision.note = self._hub_obstacle(db, decision, balance)
                if decision.note is None:
                    account = account_from_balance(balance)
                    price = decision.close_price or self._price_from(balance, decision.symbol)
                    order = self._propose(
                        db, key=f"hub:{decision.id}", risk=risk, account=account,
                        symbol=decision.symbol, side=decision.action, price=price,
                        reason=decision.summary, day=decision.decision_date,
                        is_auto=False, hub_decision_id=decision.id,
                    )
            if order is not None:
                created.append(order)
                if order.status == "VETOED":
                    decision.note = f"리스크 관리에서 막았어요: {order.veto_reason}"
            decision.handled_at = self.clock()
            db.commit()
            if order is not None and order.status == "PROPOSED":
                self.notifications.send_order_proposal(
                    db, order, "허브 판단", why=self._why(db, decision)
                )
            elif not hub_agent.is_popular(decision) or popular_alerts > 0:
                popular_alerts -= hub_agent.is_popular(decision)
                self.notifications.send_hub_decision(db, decision, self._why(db, decision))
        return created

    def _why(self, db: Session, decision: HubDecision) -> str:
        if self._explain is None:
            return decision.summary
        name = stock_names(db, [decision.symbol]).get(decision.symbol, decision.symbol)
        return self._explain(decision, name)

    @staticmethod
    def _price_from(balance: Balance, symbol: str) -> float:
        return next((h.current_price for h in balance.holdings if h.symbol == symbol), 0.0)

    def _hub_obstacle(self, db: Session, decision: HubDecision, balance: Balance | None) -> str | None:
        """Why this decision gets no order at all, or None."""
        if balance is None:
            return "증권사 연결이 안 되어 주문은 만들지 못했어요"
        if db.scalar(select(Order.id).where(
            Order.user_id == decision.user_id, Order.symbol == decision.symbol,
            Order.status.in_(OPEN_STATUSES + IN_FLIGHT),
        )) is not None:
            return "이 종목에 아직 끝나지 않은 주문이 있어 새로 만들지 않았어요"
        if decision.action == "BUY":
            buys = db.scalar(
                select(func.count()).select_from(Order)
                .join(HubDecision, Order.hub_decision_id == HubDecision.id)
                .where(
                    HubDecision.user_id == decision.user_id,
                    HubDecision.decision_date == decision.decision_date,
                    Order.side == "BUY", Order.status != "VETOED",
                )
            )
            if buys >= settings.HUB_MAX_BUYS_PER_DAY:
                return f"새로 사는 주문은 하루 {settings.HUB_MAX_BUYS_PER_DAY}건까지라 만들지 않았어요"
        return None

    def _propose(
        self,
        db: Session,
        *,
        key: str,
        risk: RiskLimit,
        account: risk_manager.Account,
        symbol: str,
        side: str,
        price: float,
        reason: str,
        day: date,
        is_auto: bool,
        signal_id: int | None = None,
        hub_decision_id: int | None = None,
    ) -> Order | None:
        if db.scalar(select(Order.id).where(Order.idempotency_key == key)) is not None:
            return None
        is_stop_loss = key.startswith("stop:")
        limits = risk_manager.Limits.from_risk(risk)
        quantity = risk_manager.size_order(side, symbol, price, limits, account)
        decision = risk_manager.evaluate(
            side, symbol, quantity, price, limits, account,
            risk.kill_switch, risk.automation_mode,
            is_auto=is_auto, auto_halted=risk.auto_halted_at is not None,
            is_stop_loss=is_stop_loss, stop_loss_auto=risk.stop_loss_auto,
        )
        if not decision.approved:
            status = "VETOED"
        else:
            status = "APPROVED" if is_auto else "PROPOSED"
        order = Order(
            idempotency_key=key,
            signal_id=signal_id,
            hub_decision_id=hub_decision_id,
            user_id=risk.user_id,
            account_type=ACCOUNT,
            symbol=symbol,
            side=side,
            order_type="MARKET",
            quantity=quantity,
            estimated_price=price,
            reason=(
                f"{reason} → {_SIDE.get(side, side)} {quantity}주 "
                f"(종가 {price:,.0f}원 기준 약 {quantity * price:,.0f}원)"
            ),
            status=status,
            is_auto=is_auto,
            approved_at=self.clock() if status == "APPROVED" else None,
            veto_reason=decision.veto_reason,
            risk_checks=decision.as_list(),
            expires_at=proposal_expiry(day),
        )
        db.add(order)
        db.flush()
        audit.record(
            db, "worker", "order_proposed" if decision.approved else "order_vetoed", key,
            quantity=quantity, veto=decision.veto_reason, auto=is_auto,
        )
        db.commit()
        logger.info("주문 %s: %s", order.status, key)
        return order

    # 2. expiry --------------------------------------------------------------

    def expire_stale(self, db: Session) -> int:
        now = self.clock()
        count = 0
        for order in db.scalars(select(Order).where(Order.status.in_(OPEN_STATUSES))):
            if aware(order.expires_at) and aware(order.expires_at) <= now:
                was_approved = order.status == "APPROVED"
                order.status = "EXPIRED"
                _set_signal_status(db, order, "EXPIRED")
                audit.record(db, "worker", "order_expired", order.idempotency_key)
                count += 1
                if was_approved:
                    db.commit()
                    self.notifications.send_order_update(
                        db, order, f"주문 만료 · {order.symbol}",
                        "기한 안에 주문하지 못해 취소했습니다."
                        if order.is_auto
                        else "승인했지만 기한 안에 주문하지 못해 취소했습니다.",
                    )
        db.commit()
        return count

    # 3. submission ------------------------------------------------------------

    def submit_approved(self, db: Session) -> list[Order]:
        """Re-check and send approved orders. Call only in market hours."""
        self.expire_stale(db)
        if self._closed_day == self.today():
            return []
        approved = [
            order for order in db.scalars(
                select(Order).where(Order.status == "APPROVED").order_by(Order.id)
            )
            if not order.is_auto or self._auto_ready(db, order)
        ]
        if not approved:
            return []
        broker = self.broker
        balance = self.sync_account(db) if broker else None
        if broker is None or balance is None:
            logger.warning("승인된 주문 %d건이 있지만 증권사에 연결하지 못했습니다.", len(approved))
            return []
        account = account_from_balance(balance)
        sent: list[Order] = []
        # Sells first: they free up cash and slots for buys.
        for order in sorted(approved, key=lambda o: (o.side != "SELL", o.id)):
            if self._closed_day == self.today():
                break
            if order.side == "BUY" and order.hub_decision_id is not None:
                # News can break between the decision and the opening.
                try:
                    danger = self._buy_danger(order.symbol) if self._buy_danger else None
                except Exception as exc:
                    logger.warning("%s 공시 재확인 실패, 다음 회차에 다시 시도: %s", order.symbol, exc)
                    continue
                if danger:
                    self._veto(db, order, danger)
                    continue
            try:
                price = broker.current_price(order.symbol)
            except (KisError, KisUncertainError) as exc:
                logger.warning("%s 현재가 조회 실패, 다음 회차에 다시 시도: %s", order.symbol, exc)
                continue
            # Read again for every order: the user may just have pressed stop.
            risk = risk_for(db, order.user_id)
            db.refresh(risk)
            decision = risk_manager.evaluate(
                order.side, order.symbol, order.quantity, price,
                risk_manager.Limits.from_risk(risk), account,
                risk.kill_switch, risk.automation_mode,
                is_auto=order.is_auto, auto_halted=risk.auto_halted_at is not None,
                is_stop_loss=order.is_stop_loss, stop_loss_auto=risk.stop_loss_auto,
            )
            order.risk_checks = decision.as_list()
            if not decision.approved:
                self._veto(db, order, decision.veto_reason)
                continue
            # Mark first, so a crash after sending can never send it twice.
            if not _claim(
                db, order, ("APPROVED",),
                status="SUBMITTING", submitted_at=self.clock(), estimated_price=price,
            ):
                continue  # cancelled in the app meanwhile
            db.commit()
            self._send(db, broker, order)
            if order.status == "SUBMITTED":
                sent.append(order)
                qty, value = account.holdings.get(order.symbol, (0, 0.0))
                delta = order.quantity if order.side == "BUY" else -order.quantity
                account.holdings[order.symbol] = (qty + delta, value + delta * price)
                if order.side == "BUY":
                    account.cash -= order.quantity * price * risk_manager.CASH_BUFFER
        return sent

    def _veto(self, db: Session, order: Order, reason: str):
        """Stop an approved order right before sending; not if it was just cancelled."""
        if not _claim(db, order, ("APPROVED",), status="VETOED", veto_reason=reason):
            return
        audit.record(db, "worker", "order_vetoed", order.idempotency_key, veto=reason)
        db.commit()
        self.notifications.send_order_update(
            db, order, f"주문 취소 · {order.symbol}", f"주문 직전 점검에서 막았습니다: {reason}",
        )

    def _auto_ready(self, db: Session, order: Order) -> bool:
        """Automatic orders wait for today's holdings check, and while halted."""
        risk = risk_for(db, order.user_id)
        if not risk_manager.auto_allowed(risk, order.is_stop_loss) or risk.kill_switch:
            return True  # let the risk manager veto it now, with the reason
        if risk.auto_halted_at is not None:
            return False
        return db.scalar(select(Reconciliation.id).where(
            Reconciliation.account_type == order.account_type,
            Reconciliation.day == self.today(),
        )) is not None

    def _market_closed(self, db: Session, order: Order, exc: KisError) -> bool:
        """The broker refused because the market is not open: keep the order."""
        message = str(exc).replace(" ", "")
        if "영업일이아닙니다" in message:  # a closing our calendar does not know
            self._closed_day = self.today()
            order.expires_at = proposal_expiry(self.today())
        elif "장시작전" not in message:
            return False
        order.status = "APPROVED"
        order.submitted_at = None
        audit.record(db, "worker", "order_postponed", order.idempotency_key, error=str(exc))
        db.commit()
        logger.info("장이 열리지 않아 주문을 미룹니다: %s (%s)", order.idempotency_key, exc)
        return True

    def _send(self, db: Session, broker: KisClient, order: Order):
        side = _SIDE.get(order.side, order.side)
        try:
            result = broker.place_market_order(order.symbol, order.side, order.quantity)
        except KisError as exc:
            if self._market_closed(db, order, exc):
                return
            order.status = "FAILED"
            order.error_message = str(exc)
            audit.record(db, "worker", "order_failed", order.idempotency_key, error=str(exc))
            db.commit()
            self.notifications.send_order_update(
                db, order, f"주문 실패 · {order.symbol}", f"증권사가 {side} 주문을 거절했습니다: {exc}",
            )
            return
        except KisUncertainError as exc:
            order.status = "UNKNOWN"
            order.error_message = str(exc)
            audit.record(db, "worker", "order_unknown", order.idempotency_key, error=str(exc))
            db.commit()
            self.notifications.send_order_update(
                db, order, f"주문 확인 필요 · {order.symbol}",
                "증권사 응답을 받지 못했습니다. 체결 조회로 다시 확인합니다.",
            )
            return
        order.status = "SUBMITTED"
        order.broker_order_id = result.broker_order_id
        order.filled_quantity = 0
        audit.record(db, "worker", "order_submitted", order.idempotency_key, broker_order_id=result.broker_order_id)
        db.commit()
        logger.info("주문 전송: %s %s %d주 (%s)", order.symbol, order.side, order.quantity, result.broker_order_id)

    # 4. fills -------------------------------------------------------------------

    def sync_fills(self, db: Session, final: bool = False) -> list[Order]:
        """Read today's orders from the broker. final=True after the close."""
        broker = self.broker
        if broker is None:
            return []
        tracked = []
        for order in db.scalars(select(Order).where(Order.status.in_(IN_FLIGHT))):
            if order.status == "SUBMITTING":
                sent_at = aware(order.submitted_at)
                if sent_at and self.clock() - sent_at < SUBMITTING_TIMEOUT:
                    continue  # another job is sending it right now
                order.status = "UNKNOWN"
                order.error_message = "주문을 보내는 중에 서버가 멈췄습니다."
            tracked.append(order)
        if not tracked:
            if final:
                self.sync_account(db)
            return []
        by_day: dict[date, list[Order]] = {}
        for order in tracked:
            submitted = aware(order.submitted_at) or self.clock()
            by_day.setdefault(submitted.astimezone(market_tz()).date(), []).append(order)

        today = self.clock().astimezone(market_tz()).date()
        changed: list[Order] = []
        for day, orders in by_day.items():
            try:
                rows = broker.daily_orders(day)
            except (KisError, KisUncertainError) as exc:
                logger.warning("KIS 체결 조회 실패 (%s): %s", day, exc)
                continue
            # Broker order numbers restart every day, so look at this day only.
            day_start = datetime.combine(day, time(0), tzinfo=market_tz()).astimezone(timezone.utc)
            linked = set(db.scalars(select(Order.broker_order_id).where(
                Order.broker_order_id.is_not(None),
                Order.submitted_at >= day_start,
                Order.submitted_at < day_start + timedelta(days=1),
            )))
            for order in orders:
                row = None
                if order.broker_order_id:
                    row = next((r for r in rows if same_order_id(r.broker_order_id, order.broker_order_id)), None)
                elif order.status == "UNKNOWN":
                    # The order may have gone through: find an unclaimed match.
                    row = next((
                        r for r in rows
                        if r.symbol == order.symbol and r.side == order.side
                        and r.quantity == order.quantity
                        and not any(same_order_id(r.broker_order_id, x) for x in linked)
                    ), None)
                    if row is not None:
                        order.broker_order_id = row.broker_order_id
                        order.status = "SUBMITTED"
                        order.filled_quantity = 0
                        linked.add(row.broker_order_id)
                if row is not None and self._apply_fill(db, order, row):
                    changed.append(order)
                if (final or day < today) and order.status in ("SUBMITTED", "UNKNOWN"):
                    self._close_day(db, order)
                    changed.append(order)
        db.commit()
        if changed or final:
            self.sync_account(db)
        return changed

    def _apply_fill(self, db: Session, order: Order, row) -> bool:
        before = order.filled_quantity or 0
        if row.filled_quantity <= before:
            return False
        db.add(Fill(
            order_id=order.id,
            quantity=row.filled_quantity - before,
            price=row.average_price,
            filled_at=self.clock(),
        ))
        order.filled_quantity = row.filled_quantity
        order.average_fill_price = row.average_price
        side = _SIDE.get(order.side, order.side)
        if row.filled_quantity >= order.quantity:
            order.status = "FILLED"
            audit.record(db, "worker", "order_filled", order.idempotency_key)
            db.commit()
            self.notifications.send_order_update(
                db, order, f"{side} 체결 · {order.symbol}",
                f"{order.quantity}주가 평균 {row.average_price:,.0f}원에 체결됐습니다 (모의투자).",
            )
        else:
            db.commit()
        return True

    def _close_day(self, db: Session, order: Order):
        filled = order.filled_quantity or 0
        if order.status == "UNKNOWN":
            order.status = "FAILED"
            order.error_message = (order.error_message or "") + " / 장 마감까지 증권사에서 찾지 못했습니다."
            body = "증권사에 주문이 없었습니다. 주문되지 않은 것으로 처리했습니다."
        elif filled > 0:
            order.status = "PARTIAL"
            body = f"{order.quantity}주 중 {filled}주만 체결되고 장이 끝났습니다."
        else:
            order.status = "UNFILLED"
            body = "장이 끝날 때까지 체결되지 않았습니다."
        audit.record(db, "worker", "order_closed", order.idempotency_key, status=order.status)
        db.commit()
        self.notifications.send_order_update(db, order, f"주문 마감 · {order.symbol}", body)
