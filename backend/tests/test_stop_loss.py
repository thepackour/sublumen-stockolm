"""Stop-loss sells and the market filter."""
from datetime import date, datetime, timezone

import pandas as pd
import pytest
from sqlalchemy import select

from app.clients.kis_client import Balance, Holding
from app.core.config import settings
from app.schedulers import trading_scheduler
from app.schemas.trading import Order, Reconciliation, RiskLimit
from app.services.hub_agent import HubAgent
from app.services.market_filter import MarketFilter
from app.services.notification_service import NotificationService
from app.services.order_service import OrderService, approve
from app.services.scorecard import simulate, _Market
from tests.test_hub_agent import NOW, ScriptedLLM, answer
from tests.test_orders import (  # noqa: F401 (fixtures)
    KST, SIGNAL_DAY, add_signal, broker, client, clock, login, push, service, session_factory,
)

MONDAY = datetime(2026, 12, 21, 9, 1, tzinfo=KST)


@pytest.fixture
def holding(broker, monkeypatch):
    """10 shares bought at 70,000; the test sets today's price."""
    broker.holdings = {"005930": 10}

    def balance():
        rows = [
            Holding(s, s, q, 70_000, broker.price, q * broker.price, 0)
            for s, q in broker.holdings.items()
        ]
        stock = sum(row.value for row in rows)
        return Balance(5_000_000, 5_000_000, stock, 5_000_000 + stock, 0, 0, rows)

    monkeypatch.setattr(broker, "balance", balance)
    return broker


def set_risk(db, **values):
    risk = db.scalar(select(RiskLimit))
    for name, value in values.items():
        setattr(risk, name, value)
    db.commit()
    return risk


@pytest.mark.parametrize("price, rate, sells", [
    (63_001, None, False), (63_000, None, True), (66_000, 0.05, True), (10_000, 0, False),
])
def test_only_a_fall_past_the_limit_sells(session_factory, service, holding, price, rate, sells):
    holding.price = price
    with session_factory() as db:
        set_risk(db, stop_loss_rate=rate)
        assert bool(service.stop_losses(db, SIGNAL_DAY)) is sells


def test_asks_for_approval_by_default(session_factory, service, holding, push, clock):
    holding.price = 60_000
    with session_factory() as db:
        user_id = set_risk(db, whitelist=["000660"]).user_id  # does not trap the stock
        [order] = service.stop_losses(db, SIGNAL_DAY)
        assert (order.status, order.side, order.quantity) == ("PROPOSED", "SELL", 10)
        assert "14.3%" in order.reason and push.sent[-1]["title"].startswith("손절 매도 승인 요청")
        assert service.stop_losses(db, SIGNAL_DAY) == []  # once
        clock.now = MONDAY
        assert service.submit_approved(db) == []
        approve(db, user_id, order, now=MONDAY)
        service.submit_approved(db)
        assert holding.placed == [("005930", "SELL", 10)]


def test_sells_without_approval_only_when_switched_on(session_factory, service, holding, clock):
    holding.price = 60_000
    with session_factory() as db:
        set_risk(db, stop_loss_auto=True)
        [order] = service.stop_losses(db, SIGNAL_DAY)
        assert (order.status, order.is_auto) == ("APPROVED", True)
        clock.now = MONDAY
        assert service.submit_approved(db) == []  # waits for the holdings check
        db.add(Reconciliation(
            account_type="PAPER", day=date(2026, 12, 21), checked_at=MONDAY.astimezone(timezone.utc),
            ok=True, holdings={}, differences=[], last_fill_id=0,
        ))
        db.commit()
        service.submit_approved(db)
        assert holding.placed == [("005930", "SELL", 10)]


def test_switching_it_off_stops_the_waiting_sell(session_factory, service, holding, clock):
    holding.price = 60_000
    with session_factory() as db:
        set_risk(db, stop_loss_auto=True)
        [order] = service.stop_losses(db, SIGNAL_DAY)
        set_risk(db, stop_loss_auto=False)
        clock.now = MONDAY
        service.submit_approved(db)
        assert holding.placed == [] and order.status == "VETOED"


def test_other_orders_still_need_approval(session_factory, service, holding):
    with session_factory() as db:
        set_risk(db, stop_loss_auto=True)
        [order] = service.handle_new_signals(db, [add_signal(db, side="SELL")])
        assert (order.status, order.is_auto) == ("PROPOSED", False)


def test_holdings_mismatch_asks_the_user(session_factory, service, holding):
    holding.price = 60_000
    with session_factory() as db:
        set_risk(db, stop_loss_auto=True, auto_halted_at=NOW)
        [order] = service.stop_losses(db, SIGNAL_DAY)
        assert (order.status, order.is_auto) == ("PROPOSED", False)


@pytest.mark.parametrize("values", [{"kill_switch": True}, {"automation_mode": "SIGNAL_ONLY"}])
def test_nothing_while_orders_are_stopped(session_factory, service, holding, values):
    holding.price = 60_000
    with session_factory() as db:
        set_risk(db, **values)
        assert service.stop_losses(db, SIGNAL_DAY) == []


def test_daily_job_sells_even_when_the_hub_fails(session_factory, service, holding, monkeypatch):
    holding.price = 60_000

    class Container:
        order_service = service

        class signal_service:
            @staticmethod
            def run_daily(db, notify):
                raise RuntimeError("down")

    monkeypatch.setattr(trading_scheduler, "container", Container)
    monkeypatch.setattr(trading_scheduler, "SessionLocal", session_factory)
    monkeypatch.setattr(trading_scheduler, "market_today", lambda: SIGNAL_DAY)
    monkeypatch.setattr(settings, "KIS_APP_KEY", "key")
    with pytest.raises(RuntimeError):
        trading_scheduler.daily_signal_job()
    with session_factory() as db:
        assert db.scalar(select(Order)).is_stop_loss


# ---- market filter --------------------------------------------------------------

def index(last: float, count=250, end="2026-12-18"):
    days = pd.bdate_range(end=end, periods=count)
    return pd.DataFrame({"Close": [100.0] * (count - 1) + [last]}, index=days)


@pytest.mark.parametrize("frame, block", [
    (index(110), None),
    (index(90), "낮아"),
    (index(110, count=150), "확인하지 못했어요"),
    (index(110, end="2026-11-30"), "확인하지 못했어요"),
    (pd.DataFrame(), "확인하지 못했어요"),
])
def test_market_filter(frame, block):
    reason = MarketFilter(lambda *args: frame).buy_block(SIGNAL_DAY)
    assert reason is None if block is None else block in reason


@pytest.mark.parametrize("on, action", [(True, "HOLD"), (False, "BUY")])
def test_hub_does_not_buy_while_the_filter_blocks(session_factory, monkeypatch, on, action):
    monkeypatch.setattr("app.services.hub_agent.buy_blocks", lambda reports, as_of: [])
    with session_factory() as db:
        set_risk(db, market_filter=on)
        hub = HubAgent(lambda: ScriptedLLM(answer()), market_block=lambda day: "코스피가 낮아요")
        [row] = hub.run(db, SIGNAL_DAY)
        assert row.action == action
        if on:
            assert row.source == "RULE" and "코스피가 낮아요" in row.summary


def test_filter_also_covers_plain_signals(session_factory, broker, push, clock):
    service = OrderService(
        lambda: broker, NotificationService(push), clock=clock, market_block=lambda day: "쉬어요"
    )
    with session_factory() as db:
        set_risk(db, market_filter=True)
        assert service.handle_new_signals(db, [add_signal(db)]) == []
        assert "쉬어요" in push.sent[-1]["body"]


# ---- settings and scorecard -------------------------------------------------------

def test_settings(client):
    headers = login(client)
    url = "/api/v1/trading/settings"
    before = client.get(url, headers=headers).json()
    assert before["effective"]["stop_loss_rate"] == 0.1
    assert before["stop_loss_auto"] is False and before["market_filter"] is False
    after = client.patch(url, headers=headers, json={
        "stop_loss_rate": 0, "stop_loss_auto": True, "market_filter": True,
    }).json()
    assert after["effective"]["stop_loss_rate"] == 0
    assert after["stop_loss_auto"] and after["market_filter"]
    assert client.patch(url, headers=headers, json={"stop_loss_rate": 0.9}).status_code == 422


def test_virtual_account_has_the_stop_loss_too():
    days = pd.bdate_range("2026-11-02", periods=6)
    close = [100.0, 100.0, 85.0, 50.0, 50.0, 50.0]
    prices = pd.DataFrame({"open": [100.0, 100.0, 85.0, 80.0, 50.0, 50.0], "close": close}, index=days)
    market = _Market(pd.Series([1.0] * 6, index=days), {"000001": prices})
    buy = {days[0].date(): [("000001", "BUY")]}
    kept = simulate(market, days[0].date(), buy)
    stopped = simulate(market, days[0].date(), buy, 0.1)
    assert kept["holding"] == 1 and stopped["holding"] == 0
    assert stopped["return_rate"] == pytest.approx(-2.0, abs=0.05)
    assert kept["return_rate"] < stopped["return_rate"]
