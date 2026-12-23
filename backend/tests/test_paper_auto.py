"""Tests for roadmap stage 3: automatic paper orders, holdings check, weekly report."""
from datetime import date, datetime, timedelta, timezone

import pytest
from sqlalchemy import select, update

from app.api.v1 import reports
from app.clients.kis_client import KisError
from app.core.market_calendar import is_trading_day, next_trading_day
from app.schemas.trading import (
    AccountDaily,
    Fill,
    Order,
    Reconciliation,
    RiskLimit,
    WeeklyReport,
)
from app.services.notification_service import NotificationService
from app.services.reconciliation_service import ReconciliationService
from app.services.weekly_report_service import WeeklyReportService, last_completed_week
from tests.test_orders import (  # noqa: F401 (fixtures)
    KST,
    add_signal,
    broker,
    client,
    clock,
    login,
    push,
    service,
    session_factory,
)

MONDAY = datetime(2026, 12, 21, 9, 1, tzinfo=KST)


@pytest.fixture
def auto(session_factory):
    with session_factory() as db:
        db.scalar(select(RiskLimit)).automation_mode = "PAPER_AUTO"
        db.commit()


@pytest.fixture
def checker(service, push):
    return ReconciliationService(service, NotificationService(push))


def propose(session_factory, service, **kwargs) -> int:
    with session_factory() as db:
        [order] = service.handle_new_signals(db, [add_signal(db, **kwargs)])
        return order.id


def submit(session_factory, service, checker=None) -> list[Order]:
    with session_factory() as db:
        if checker:
            checker.run(db)
        return service.submit_approved(db)


def status_of(session_factory, order_id) -> str:
    with session_factory() as db:
        return db.get(Order, order_id).status


# ---- trading days -----------------------------------------------------------------

def test_trading_days_skip_holidays_and_year_end():
    assert not is_trading_day(date(2026, 12, 25))
    assert not is_trading_day(date(2026, 12, 31))
    assert next_trading_day(date(2026, 12, 24)) == date(2026, 12, 28)
    assert next_trading_day(date(2026, 12, 30)) == date(2027, 1, 4)


# ---- automatic orders ---------------------------------------------------------------

def test_auto_order_is_sent_without_approval(session_factory, service, checker, broker, push, clock, auto):
    order_id = propose(session_factory, service)
    assert status_of(session_factory, order_id) == "APPROVED"
    assert "자동 주문 예정" in push.sent[-1]["title"]

    clock.now = MONDAY
    # No holdings check today yet: nothing is sent.
    assert submit(session_factory, service) == []
    assert broker.placed == []
    [sent] = submit(session_factory, service, checker)
    assert sent.id == order_id and sent.is_auto
    assert submit(session_factory, service, checker) == []
    assert broker.placed == [("005930", "BUY", 14)]


def test_approval_mode_still_needs_approval(session_factory, service, checker, broker, clock):
    order_id = propose(session_factory, service)
    assert status_of(session_factory, order_id) == "PROPOSED"
    clock.now = MONDAY
    assert submit(session_factory, service, checker) == []
    assert broker.placed == []


@pytest.mark.parametrize("change", [
    {"automation_mode": "APPROVAL"}, {"automation_mode": "SIGNAL_ONLY"}, {"kill_switch": True},
])
def test_turning_auto_off_blocks_waiting_orders(
    session_factory, service, checker, broker, clock, client, auto, change
):
    order_id = propose(session_factory, service)
    client.patch("/api/v1/trading/settings", json=change, headers=login(client))
    clock.now = MONDAY
    submit(session_factory, service, checker)
    assert status_of(session_factory, order_id) == "VETOED"
    assert broker.placed == []


def test_auto_order_can_be_cancelled_and_respects_limits(
    session_factory, service, checker, broker, clock, client, auto
):
    order_id = propose(session_factory, service)
    response = client.post(f"/api/v1/orders/{order_id}/reject", headers=login(client))
    assert response.json()["status"] == "REJECTED"
    second = propose(session_factory, service, symbol="000660")
    broker.price = 80_000  # over the per-order limit now
    clock.now = MONDAY
    submit(session_factory, service, checker)
    assert status_of(session_factory, second) == "VETOED"
    assert broker.placed == []


def test_cancel_during_submission_wins(session_factory, service, checker, broker, clock, auto):
    order_id = propose(session_factory, service)
    clock.now = MONDAY
    price = broker.current_price

    def cancel_then_price(symbol):
        with session_factory() as other:
            other.execute(update(Order).values(status="REJECTED"))
            other.commit()
        return price(symbol)

    broker.current_price = cancel_then_price
    assert submit(session_factory, service, checker) == []
    assert status_of(session_factory, order_id) == "REJECTED"
    assert broker.placed == []


def test_unknown_holiday_postpones_the_order(session_factory, service, checker, broker, clock, auto):
    order_id = propose(session_factory, service)
    clock.now = MONDAY
    broker.fail_with = KisError("모의투자 영업일이 아닙니다.", "40100000")
    submit(session_factory, service, checker)
    assert status_of(session_factory, order_id) == "APPROVED"
    broker.fail_with = None
    submit(session_factory, service, checker)  # not tried again that day
    assert broker.placed == []
    clock.now = MONDAY + timedelta(days=1)
    submit(session_factory, service, checker)
    assert broker.placed == [("005930", "BUY", 14)]


def test_before_open_answer_is_retried(session_factory, service, checker, broker, clock, auto):
    propose(session_factory, service)
    clock.now = MONDAY
    broker.fail_with = KisError("모의투자 장시작전 입니다.")
    submit(session_factory, service, checker)
    broker.fail_with = None
    submit(session_factory, service, checker)
    assert broker.placed == [("005930", "BUY", 14)]


def test_order_stuck_while_sending_is_looked_up(session_factory, service, broker, clock, auto):
    order_id = propose(session_factory, service)
    clock.now = MONDAY
    with session_factory() as db:
        order = db.get(Order, order_id)
        order.status, order.submitted_at = "SUBMITTING", MONDAY.astimezone(timezone.utc)
        db.commit()
    broker.placed.append(("005930", "BUY", 14))
    with session_factory() as db:
        service.sync_fills(db)
    assert status_of(session_factory, order_id) == "SUBMITTING"  # may still be sending
    clock.now = MONDAY + timedelta(minutes=6)
    with session_factory() as db:
        service.sync_fills(db)
    assert status_of(session_factory, order_id) == "FILLED"


# ---- morning holdings check ------------------------------------------------------------

def trade_monday(session_factory, service, checker, broker, clock):
    order_id = propose(session_factory, service)
    clock.now = MONDAY
    submit(session_factory, service, checker)
    broker.holdings = {"005930": 14}
    with session_factory() as db:
        service.sync_fills(db)
    assert status_of(session_factory, order_id) == "FILLED"
    broker.placed = []
    clock.now = datetime(2026, 12, 22, 8, 30, tzinfo=KST)


def test_check_passes_when_fills_explain_holdings(session_factory, service, checker, broker, clock, auto):
    trade_monday(session_factory, service, checker, broker, clock)
    with session_factory() as db:
        row = checker.run(db)
        assert row.ok and row.holdings == {"005930": 14}
        assert checker.run(db).id == row.id  # once a day
        assert db.scalar(select(RiskLimit)).auto_halted_at is None


def test_mismatch_halts_auto_until_resumed(
    session_factory, service, checker, broker, push, clock, client, auto
):
    trade_monday(session_factory, service, checker, broker, clock)
    # The 10-minute account sync overwrites positions; the check must still notice.
    broker.holdings = {"005930": 10}
    with session_factory() as db:
        service.sync_account(db)
        row = checker.run(db)
        assert row.differences == [{"symbol": "005930", "expected": 14, "actual": 10}]
    assert "멈춤" in push.sent[-1]["title"]

    headers = login(client)
    status = client.get("/api/v1/trading/status", headers=headers).json()
    assert status["auto_halted_at"] and "005930" in status["auto_halt_reason"]
    assert status["last_reconciliation"]["ok"] is False

    blocked = propose(session_factory, service, symbol="000660")
    assert status_of(session_factory, blocked) == "VETOED"

    status = client.post("/api/v1/trading/auto/resume", headers=headers).json()
    assert status["auto_halted_at"] is None
    clock.now += timedelta(days=1)
    with session_factory() as db:
        assert checker.run(db).ok  # the accepted holdings are the new start


def test_halted_order_waits_and_goes_out_after_resume(
    session_factory, service, checker, broker, clock, client, auto
):
    with session_factory() as db:
        checker.run(db)  # first run: starting point
    propose(session_factory, service)
    broker.holdings = {"000660": 1}  # bought outside the app
    clock.now = MONDAY
    assert submit(session_factory, service, checker) == []
    client.post("/api/v1/trading/auto/resume", headers=login(client))
    assert len(submit(session_factory, service, checker)) == 1


def test_check_waits_for_broker_and_open_orders(session_factory, service, checker, broker, clock, auto):
    propose(session_factory, service)
    clock.now = MONDAY
    broker.fills = {"005930": 5}
    submit(session_factory, service, checker)
    with session_factory() as db:
        service.sync_fills(db)
        db.execute(Reconciliation.__table__.delete())
        db.commit()
        assert checker.run(db) is None  # still filling
    balance = broker.balance
    clock.now = datetime(2026, 12, 22, 8, 30, tzinfo=KST)
    broker.balance = lambda: (_ for _ in ()).throw(KisError("점검 중"))
    with session_factory() as db:
        assert checker.run(db) is None
        assert db.scalar(select(RiskLimit)).auto_halted_at is None
    broker.balance = balance
    with session_factory() as db:
        assert checker.run(db) is not None


def test_signal_only_mode_never_halts(session_factory, service, checker, broker, clock):
    with session_factory() as db:
        db.scalar(select(RiskLimit)).automation_mode = "SIGNAL_ONLY"
        db.commit()
        checker.run(db)
    broker.holdings = {"000660": 3}
    clock.now += timedelta(days=3)
    with session_factory() as db:
        assert checker.run(db).ok


# ---- weekly report ----------------------------------------------------------------------

def test_last_completed_week():
    week = (date(2026, 12, 21), date(2026, 12, 25))
    for day in (26, 27, 28):
        assert last_completed_week(date(2026, 12, day)) == week
    assert last_completed_week(date(2026, 12, 25)) == (date(2026, 12, 14), date(2026, 12, 18))


def test_weekly_report(session_factory, service, checker, broker, push, clock, client, auto):
    trade_monday(session_factory, service, checker, broker, clock)
    with session_factory() as db:
        checker.run(db)
        # Tuesday: sold 14 shares, 5,000 won above the buy price each.
        user_id = db.scalar(select(RiskLimit)).user_id
        sell = Order(
            idempotency_key="sell", user_id=user_id, account_type="PAPER", symbol="005930",
            side="SELL", order_type="MARKET", quantity=14, status="FILLED", is_auto=True,
            submitted_at=clock().astimezone(timezone.utc),
        )
        db.add(sell)
        db.flush()
        db.add(Fill(order_id=sell.id, quantity=14, price=75_000,
                    filled_at=clock().astimezone(timezone.utc)))
        db.query(AccountDaily).delete()
        db.add(AccountDaily(account_type="PAPER", day=date(2026, 12, 18), total_value=10_000_000, cash=0, stock_value=0))
        db.add(AccountDaily(account_type="PAPER", day=date(2026, 12, 22), total_value=10_070_000, cash=0, stock_value=0))
        db.commit()
        reporter = WeeklyReportService(NotificationService(push))
        [report] = reporter.run(db, date(2026, 12, 26))
        assert reporter.run(db, date(2026, 12, 27)) == []  # once per week
    data = report.data
    assert data["orders"] == data["filled"] == data["auto_orders"] == 2
    assert data["realized_profit"] == 70_000 and data["unknown_cost_quantity"] == 0
    assert data["account"] == {"total_value": 10_070_000, "change": 70_000, "change_rate": 0.7}
    assert data["checks_ok"] == 2 and data["missed"] == data["failed"] == 0
    assert "+70,000원" in push.sent[-1]["body"]

    client.app.include_router(reports.router)
    [listed] = client.get("/api/v1/reports/weekly", headers=login(client)).json()
    assert listed["week_start"] == "2026-12-21" and listed["filled"] == 2


def test_weekly_report_counts_missed_auto_orders(session_factory, service, push, clock, auto):
    propose(session_factory, service)
    clock.now = datetime(2026, 12, 21, 15, 1, tzinfo=KST)
    with session_factory() as db:
        service.expire_stale(db)
        WeeklyReportService(NotificationService(push)).run(db, date(2026, 12, 26))
        assert db.scalar(select(WeeklyReport)).data["missed"] == 1
    assert "실패·누락 1건" in push.sent[-1]["body"]
