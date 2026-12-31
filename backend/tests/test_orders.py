"""Tests for roadmap stage 2: KIS client, risk manager, approve-in-app orders."""
import json
import os
from datetime import date, datetime, timedelta, timezone

os.environ.setdefault("OPENAI_API_KEY", "test-key")

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.api.v1 import auth, orders, trading
from app.clients.expo_push_client import PushResult
from app.clients.kis_client import (
    Balance,
    DailyOrder,
    Holding,
    KisClient,
    KisError,
    KisUncertainError,
    OrderResult,
    StoredToken,
    parse_account,
)
from app.core.config import settings
from app.core.database import get_db
from app.core.handlers import register_exception_handlers
from app.core.security import hash_password
from app.schemas import Base
from app.schemas.trading import (
    AccountSnapshot,
    Device,
    Fill,
    Order,
    Position,
    RiskLimit,
    Signal,
    StrategyConfig,
)
from app.schemas.user import User
from app.services import order_service, risk_manager
from app.services.auth_service import ensure_admin_user
from app.services.notification_service import NotificationService
from app.services.order_service import OrderService

PASSWORD = "correct horse battery"
PAPER_URL = "https://openapivts.koreainvestment.com:29443"
KST = timezone(timedelta(hours=9))


# ---- KIS client ---------------------------------------------------------------

class KisServer:
    """httpx transport that imitates the KIS paper API."""

    def __init__(self):
        self.calls: list[httpx.Request] = []
        self.tokens_issued = 0
        self.reject_token_once = False
        self.rate_limit_once = False
        self.fail_network = False

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.calls.append(request)
        if self.fail_network:
            raise httpx.ConnectTimeout("timeout", request=request)
        path = request.url.path
        if path == "/oauth2/tokenP":
            self.tokens_issued += 1
            return httpx.Response(200, json={
                "access_token": f"tok{self.tokens_issued}", "expires_in": 86400,
            })
        if self.rate_limit_once:
            self.rate_limit_once = False
            return httpx.Response(500, json={
                "rt_cd": "1", "msg_cd": "EGW00201", "msg1": "초당 거래건수를 초과하였습니다.",
            })
        if self.reject_token_once:
            self.reject_token_once = False
            return httpx.Response(500, json={
                "rt_cd": "1", "msg_cd": "EGW00123", "msg1": "기간이 만료된 token 입니다.",
            })
        if path.endswith("/inquire-balance"):
            return httpx.Response(200, json={
                "rt_cd": "0", "msg1": "ok",
                "output1": [
                    {"pdno": "005930", "prdt_name": "삼성전자", "hldg_qty": "10",
                     "pchs_avg_pric": "70000.0000", "prpr": "72000", "evlu_amt": "720000",
                     "evlu_pfls_amt": "20000"},
                    {"pdno": "000660", "prdt_name": "SK하이닉스", "hldg_qty": "0"},
                ],
                "output2": [{
                    "dnca_tot_amt": "9000000", "prvs_rcdl_excc_amt": "8500000",
                    "scts_evlu_amt": "720000", "tot_evlu_amt": "9720000",
                    "evlu_pfls_smtl_amt": "20000", "asst_icdc_amt": "-15000",
                }],
            })
        if path.endswith("/inquire-price"):
            return httpx.Response(200, json={"rt_cd": "0", "output": {"stck_prpr": "71500"}})
        if path.endswith("/order-cash"):
            return httpx.Response(200, json={
                "rt_cd": "0", "msg1": "모의투자 매수주문이 완료 되었습니다.",
                "output": {"KRX_FWDG_ORD_ORGNO": "00950", "ODNO": "0000012345", "ORD_TMD": "090100"},
            })
        if path.endswith("/inquire-daily-ccld"):
            return httpx.Response(200, json={"rt_cd": "0", "output1": [{
                "odno": "0000012345", "pdno": "005930", "sll_buy_dvsn_cd": "02",
                "ord_qty": "3", "tot_ccld_qty": "3", "avg_prvs": "71600", "rmn_qty": "0",
                "cncl_yn": "N",
            }]})
        return httpx.Response(404, json={"rt_cd": "1", "msg1": "unknown"})


def make_kis(server: KisServer, store: dict | None = None) -> KisClient:
    store = store if store is not None else {}
    return KisClient(
        "key", "secret", "50123456-01", PAPER_URL,
        load_token=lambda: store.get("token"),
        save_token=lambda token: store.__setitem__("token", token),
        http_client=httpx.Client(transport=httpx.MockTransport(server)),
        min_interval=0,
        sleep=lambda seconds: None,
    )


def test_parse_account():
    assert parse_account("50123456-01") == ("50123456", "01")
    assert parse_account("5012345601") == ("50123456", "01")
    assert parse_account("50123456") == ("50123456", "01")
    with pytest.raises(ValueError):
        parse_account("123")


def test_kis_refuses_live_server():
    with pytest.raises(ValueError):
        KisClient("k", "s", "50123456-01", "https://openapi.koreainvestment.com:9443")


def test_kis_token_is_reused_and_stored():
    server, store = KisServer(), {}
    kis = make_kis(server, store)
    kis.balance()
    kis.current_price("005930")
    assert server.tokens_issued == 1
    assert store["token"].access_token == "tok1"
    # A new client (worker restart) reuses the stored token.
    make_kis(server, store).balance()
    assert server.tokens_issued == 1


def test_kis_renews_token_once_when_rejected():
    server = KisServer()
    kis = make_kis(server)
    kis.balance()
    server.reject_token_once = True
    assert kis.current_price("005930") == 71500
    assert server.tokens_issued == 2


def test_kis_retries_when_rate_limited():
    server = KisServer()
    kis = make_kis(server)
    kis.balance()
    server.rate_limit_once = True
    assert kis.place_market_order("005930", "BUY", 1).broker_order_id == "0000012345"
    assert server.tokens_issued == 1


def test_kis_balance_order_and_fills_parse():
    server = KisServer()
    kis = make_kis(server)
    balance = kis.balance()
    assert balance.cash == 9_000_000 and balance.settled_cash == 8_500_000
    assert balance.asset_change == -15000
    assert [h.symbol for h in balance.holdings] == ["005930"]  # zero rows dropped

    result = kis.place_market_order("005930", "BUY", 3)
    assert result.broker_order_id == "0000012345"
    request = server.calls[-1]
    assert request.headers["tr_id"] == "VTTC0012U"
    body = json.loads(request.content)
    assert body["ORD_DVSN"] == "01" and body["ORD_QTY"] == "3" and body["ORD_UNPR"] == "0"
    assert body["CANO"] == "50123456" and body["ACNT_PRDT_CD"] == "01"

    kis.place_market_order("005930", "SELL", 1)
    assert server.calls[-1].headers["tr_id"] == "VTTC0011U"

    [row] = kis.daily_orders(date(2026, 12, 21))
    assert row.filled_quantity == 3 and row.average_price == 71600 and row.side == "BUY"


def test_kis_network_failure_is_uncertain():
    server = KisServer()
    kis = make_kis(server)
    kis.balance()
    server.fail_network = True
    with pytest.raises(KisUncertainError):
        kis.place_market_order("005930", "BUY", 1)


# ---- risk manager ---------------------------------------------------------------

def limits(**overrides) -> risk_manager.Limits:
    values = dict(
        max_order_amount=1_000_000, max_positions=5, max_weight_per_symbol=0.2,
        max_daily_loss=None, whitelist=[],
    )
    values.update(overrides)
    return risk_manager.Limits(**values)


def account(**overrides) -> risk_manager.Account:
    values = dict(cash=10_000_000, total_value=10_000_000, asset_change=0, holdings={})
    values.update(overrides)
    return risk_manager.Account(**values)


def test_size_order_respects_every_cap():
    assert risk_manager.size_order("BUY", "005930", 70_000, limits(), account()) == 14  # 1,000,000 cap
    small = account(cash=300_000)
    assert risk_manager.size_order("BUY", "005930", 70_000, limits(), small) == 4  # cash / buffer
    held = account(holdings={"005930": (20, 1_400_000)})
    assert risk_manager.size_order("BUY", "005930", 70_000, limits(), held) == 8  # 20% weight
    assert risk_manager.size_order("SELL", "005930", 70_000, limits(), held) == 20
    assert risk_manager.size_order("SELL", "000660", 70_000, limits(), held) == 0


def test_risk_manager_vetoes():
    ok = risk_manager.evaluate("BUY", "005930", 10, 70_000, limits(), account(), False, "APPROVAL")
    assert ok.approved and ok.veto_reason is None

    killed = risk_manager.evaluate("BUY", "005930", 10, 70_000, limits(), account(), True, "APPROVAL")
    assert not killed.approved and "긴급 정지" in killed.veto_reason

    too_big = risk_manager.evaluate("BUY", "005930", 20, 70_000, limits(), account(), False, "APPROVAL")
    assert not too_big.approved and "1회 한도" in too_big.veto_reason

    full = account(holdings={f"00000{i}": (1, 10) for i in range(5)})
    no_slot = risk_manager.evaluate("BUY", "005930", 1, 70_000, limits(), full, False, "APPROVAL")
    assert not no_slot.approved and "보유 종목" in no_slot.veto_reason

    loss = risk_manager.evaluate(
        "BUY", "005930", 1, 70_000, limits(max_daily_loss=100_000),
        account(asset_change=-100_000), False, "APPROVAL",
    )
    assert not loss.approved

    listed = risk_manager.evaluate(
        "BUY", "005930", 1, 70_000, limits(whitelist=["000660"]), account(), False, "APPROVAL",
    )
    assert not listed.approved

    us = risk_manager.evaluate("BUY", "AAPL", 1, 200, limits(), account(), False, "APPROVAL")
    assert not us.approved

    oversell = risk_manager.evaluate(
        "SELL", "005930", 5, 70_000, limits(), account(holdings={"005930": (3, 210_000)}),
        False, "APPROVAL",
    )
    assert not oversell.approved
    # Selling ignores buy-side limits such as the daily loss stop.
    sell = risk_manager.evaluate(
        "SELL", "005930", 3, 70_000, limits(max_daily_loss=1),
        account(asset_change=-1_000_000, holdings={"005930": (3, 210_000)}), False, "APPROVAL",
    )
    assert sell.approved


# ---- order flow ----------------------------------------------------------------

class RecordingPush:
    def __init__(self):
        self.sent: list[dict] = []

    def send(self, messages):
        self.sent.extend(m.payload() for m in messages)
        return PushResult(sent=len(messages))


class FakeBroker:
    def __init__(self, cash=10_000_000, holdings=None, price=70_000):
        self.cash = cash
        self.holdings = holdings or {}
        self.price = price
        self.placed: list[tuple] = []
        self.fail_with: Exception | None = None
        self.fills: dict[str, int] = {}

    def balance(self):
        holdings = [
            Holding(s, s, q, self.price, self.price, q * self.price, 0)
            for s, q in self.holdings.items()
        ]
        stock = sum(h.value for h in holdings)
        return Balance(self.cash, self.cash, stock, self.cash + stock, 0, 0, holdings)

    def current_price(self, symbol):
        return self.price

    def place_market_order(self, symbol, side, quantity):
        if self.fail_with:
            raise self.fail_with
        self.placed.append((symbol, side, quantity))
        return OrderResult(broker_order_id=f"{len(self.placed):010d}", message="ok")

    def daily_orders(self, day):
        rows = []
        for index, (symbol, side, quantity) in enumerate(self.placed, start=1):
            filled = self.fills.get(symbol, quantity)
            rows.append(DailyOrder(str(index), symbol, side, quantity, filled, self.price, quantity - filled, False))
        return rows


class Clock:
    def __init__(self, now: datetime):
        self.now = now

    def __call__(self):
        return self.now


@pytest.fixture
def session_factory(monkeypatch):
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    Base.metadata.create_all(engine)
    monkeypatch.setattr(settings, "JWT_SECRET", "x" * 40)
    monkeypatch.setattr(settings, "ADMIN_EMAIL", "me@example.com")
    monkeypatch.setattr(settings, "ADMIN_PASSWORD_HASH", hash_password(PASSWORD))
    monkeypatch.setattr(settings, "ADMIN_TOTP_SECRET", "")
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    with factory() as db:
        ensure_admin_user(db)
        user = db.scalar(select(User))
        db.add(Device(user_id=user.id, expo_push_token="ExponentPushToken[abc]"))
        db.add(StrategyConfig(
            user_id=user.id, name="골든크로스", strategy="golden_cross", parameters={},
            symbols=["005930"],
        ))
        risk = db.scalar(select(RiskLimit)) or RiskLimit(user_id=user.id)
        risk.automation_mode = "APPROVAL"
        db.add(risk)
        db.commit()
    return factory


@pytest.fixture
def push():
    return RecordingPush()


@pytest.fixture
def broker():
    return FakeBroker()


SIGNAL_DAY = date(2026, 12, 18)  # Friday


@pytest.fixture
def clock(monkeypatch):
    clock = Clock(datetime(2026, 12, 18, 16, 10, tzinfo=KST))
    # The approve API checks expiry against this clock too, not the real date.
    monkeypatch.setattr(order_service, "utc_now", lambda: clock().astimezone(timezone.utc))
    return clock


@pytest.fixture
def service(broker, push, clock):
    return OrderService(lambda: broker, NotificationService(push), clock=clock)


def add_signal(db, side="BUY", symbol="005930", price=70_000) -> Signal:
    config = db.scalar(select(StrategyConfig))
    signal = Signal(
        dedup_key=f"{config.id}:{symbol}:{SIGNAL_DAY}:{side}", strategy_config_id=config.id,
        symbol=symbol, strategy="golden_cross", side=side, signal_date=SIGNAL_DAY,
        close_price=price, reason="단기 이동평균이 장기선을 올라탔습니다.", indicators={},
    )
    db.add(signal)
    db.commit()
    return signal


@pytest.fixture
def client(session_factory):
    app = FastAPI()
    register_exception_handlers(app)
    for module in (auth, trading, orders):
        app.include_router(module.router)

    def override_db():
        with session_factory() as db:
            yield db

    app.dependency_overrides[get_db] = override_db
    return TestClient(app)


def login(client) -> dict:
    response = client.post(
        "/api/v1/auth/login", json={"email": "me@example.com", "password": PASSWORD}
    )
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


def test_full_approval_flow(session_factory, service, broker, push, clock, client):
    with session_factory() as db:
        signal = add_signal(db)
        [order] = service.handle_new_signals(db, [signal])
        assert order.status == "PROPOSED" and order.quantity == 14
        # Expires at 15:00 KST on the next trading day (Monday).
        assert order_service.aware(order.expires_at) == datetime(2026, 12, 21, 15, 0, tzinfo=KST)
        assert db.get(AccountSnapshot, "PAPER").cash == 10_000_000
    assert push.sent[-1]["data"] == {"type": "order", "order_id": order.id, "symbol": "005930"}
    assert "승인 요청" in push.sent[-1]["title"]

    headers = login(client)
    status = client.get("/api/v1/trading/status", headers=headers).json()
    assert status["pending_approvals"] == 1 and status["broker_connected"] is True
    listed = client.get("/api/v1/orders", params={"scope": "open"}, headers=headers).json()
    assert [o["id"] for o in listed] == [order.id]
    assert listed[0]["risk_checks"] and listed[0]["estimated_amount"] == 980_000

    approved = client.post(f"/api/v1/orders/{order.id}/approve", headers=headers)
    assert approved.status_code == 200 and approved.json()["status"] == "APPROVED"
    again = client.post(f"/api/v1/orders/{order.id}/approve", headers=headers)
    assert again.status_code == 409
    assert broker.placed == []  # the API never sends orders

    clock.now = datetime(2026, 12, 21, 9, 1, tzinfo=KST)
    with session_factory() as db:
        [sent] = service.submit_approved(db)
        assert sent.status == "SUBMITTED" and sent.broker_order_id == "0000000001"
        # Running again does not send twice.
        assert service.submit_approved(db) == []
    assert broker.placed == [("005930", "BUY", 14)]

    broker.holdings = {"005930": 14}
    with session_factory() as db:
        [filled] = service.sync_fills(db)
        assert filled.status == "FILLED" and filled.filled_quantity == 14
        assert db.scalar(select(Fill)).quantity == 14
        assert db.scalar(select(Position)).quantity == 14
        assert db.get(Signal, signal.id).status == "APPROVED"
    assert "체결" in push.sent[-1]["title"]

    account_view = client.get("/api/v1/account", headers=headers).json()
    assert account_view["connected"] and account_view["positions"][0]["quantity"] == 14


def test_account_shows_profit_per_holding(session_factory, service, broker, client):
    rows = [
        Holding("005930", "삼성전자", 10, 70_000, 77_000, 770_000, 70_000),
        Holding("000660", "SK하이닉스", 2, 200_000, 180_000, 360_000, -40_000),
        Holding("069500", "KODEX 200", 1, 40_000, 0, 0, 0),  # no price from the broker
    ]
    broker.balance = lambda: Balance(0, 0, 1_130_000, 1_130_000, 30_000, 0, rows)
    with session_factory() as db:
        service.sync_account(db)
    view = client.get("/api/v1/account", headers=login(client)).json()["positions"]
    found = {p["symbol"]: p for p in view}
    assert found["005930"] == {
        "symbol": "005930", "name": "삼성전자", "quantity": 10, "average_price": 70_000,
        "current_price": 77_000, "profit_loss": 70_000, "profit_rate": pytest.approx(0.1),
    }
    assert found["000660"]["profit_loss"] == -40_000
    assert found["000660"]["profit_rate"] == pytest.approx(-0.1)
    unpriced = found["069500"]
    assert unpriced["name"] == "KODEX 200"
    assert unpriced["current_price"] is unpriced["profit_loss"] is unpriced["profit_rate"] is None


def test_signal_only_mode_sends_plain_alert(session_factory, service, push, broker):
    with session_factory() as db:
        db.scalar(select(RiskLimit)).automation_mode = "SIGNAL_ONLY"
        db.commit()
        signal = add_signal(db)
        assert service.handle_new_signals(db, [signal]) == []
        assert db.scalar(select(Order)) is None
    assert push.sent[-1]["data"]["type"] == "signal"
    assert "직접 판단" in push.sent[-1]["body"]


def test_sell_without_holding_is_vetoed_and_alerted(session_factory, service, push):
    with session_factory() as db:
        signal = add_signal(db, side="SELL")
        [order] = service.handle_new_signals(db, [signal])
        assert order.status == "VETOED" and "수량" in order.veto_reason
    assert push.sent[-1]["data"]["type"] == "signal"
    assert "리스크 관리" in push.sent[-1]["body"]


def test_no_broker_falls_back_to_signal_alert(session_factory, push, clock):
    service = OrderService(lambda: None, NotificationService(push), clock=clock)
    with session_factory() as db:
        signal = add_signal(db)
        assert service.handle_new_signals(db, [signal]) == []
    assert "증권사 연결" in push.sent[-1]["body"]


def test_kill_switch_blocks_approval_and_submission(session_factory, service, broker, clock, client):
    with session_factory() as db:
        [order] = service.handle_new_signals(db, [add_signal(db)])
    headers = login(client)
    client.post(f"/api/v1/orders/{order.id}/approve", headers=headers)
    client.patch("/api/v1/trading/settings", json={"kill_switch": True}, headers=headers)

    clock.now = datetime(2026, 12, 21, 9, 1, tzinfo=KST)
    with session_factory() as db:
        assert service.submit_approved(db) == []
        assert db.get(Order, order.id).status == "VETOED"
    assert broker.placed == []

    with session_factory() as db:
        [second] = service.handle_new_signals(db, [add_signal(db, symbol="000660")])
    blocked = client.post(f"/api/v1/orders/{second.id}/approve", headers=headers)
    assert blocked.status_code == 409


def test_price_jump_is_vetoed_before_sending(session_factory, service, broker, clock):
    with session_factory() as db:
        [order] = service.handle_new_signals(db, [add_signal(db)])
        order_service.approve(db, order.user_id, order)
    broker.price = 80_000  # 14 shares now cost 1,120,000 > 1,000,000 limit
    clock.now = datetime(2026, 12, 21, 9, 1, tzinfo=KST)
    with session_factory() as db:
        service.submit_approved(db)
        assert db.get(Order, order.id).status == "VETOED"
    assert broker.placed == []


def test_proposals_expire(session_factory, service, clock, client):
    with session_factory() as db:
        [order] = service.handle_new_signals(db, [add_signal(db)])
    clock.now = datetime(2026, 12, 21, 15, 1, tzinfo=KST)
    with session_factory() as db:
        assert service.expire_stale(db) == 1
        assert db.get(Order, order.id).status == "EXPIRED"
    late = client.post(f"/api/v1/orders/{order.id}/approve", headers=login(client))
    assert late.status_code == 409


def test_broker_refusal_and_unknown_answer(session_factory, service, broker, clock, push):
    with session_factory() as db:
        [first] = service.handle_new_signals(db, [add_signal(db)])
        [second] = service.handle_new_signals(db, [add_signal(db, symbol="000660")])
        order_service.approve(db, first.user_id, first)
        order_service.approve(db, second.user_id, second)
    clock.now = datetime(2026, 12, 21, 9, 1, tzinfo=KST)
    broker.fail_with = KisError("주문가능금액을 초과했습니다", "APBK0952")
    with session_factory() as db:
        service.submit_approved(db)
        assert db.get(Order, first.id).status == "FAILED"
        assert db.get(Order, second.id).status == "FAILED"
    assert "거절" in push.sent[-1]["body"]

    # An order whose answer was lost is found again in the day's broker orders.
    with session_factory() as db:
        [third] = service.handle_new_signals(db, [add_signal(db, symbol="035720")])
        order_service.approve(db, third.user_id, third)
    broker.fail_with = KisUncertainError("timeout")
    with session_factory() as db:
        service.submit_approved(db)
        assert db.get(Order, third.id).status == "UNKNOWN"
    broker.fail_with = None
    broker.placed.append(("035720", "BUY", third.quantity))  # it did reach the broker
    with session_factory() as db:
        service.sync_fills(db)
        found = db.get(Order, third.id)
        assert found.status == "FILLED" and found.broker_order_id == "1"


def test_partial_fill_closes_after_market(session_factory, service, broker, clock):
    with session_factory() as db:
        [order] = service.handle_new_signals(db, [add_signal(db)])
        order_service.approve(db, order.user_id, order)
    clock.now = datetime(2026, 12, 21, 9, 1, tzinfo=KST)
    broker.fills = {"005930": 5}
    with session_factory() as db:
        service.submit_approved(db)
        service.sync_fills(db)
        assert db.get(Order, order.id).status == "SUBMITTED"
        clock.now = datetime(2026, 12, 21, 15, 45, tzinfo=KST)
        service.sync_fills(db, final=True)
        closed = db.get(Order, order.id)
        assert closed.status == "PARTIAL" and closed.filled_quantity == 5


def test_settings_update_mode_and_limits(client):
    headers = login(client)
    response = client.patch(
        "/api/v1/trading/settings",
        json={"automation_mode": "APPROVAL", "max_order_amount": 500000, "whitelist": ["005930 "]},
        headers=headers,
    )
    body = response.json()
    assert response.status_code == 200
    assert body["automation_mode"] == "APPROVAL"
    assert body["effective"]["max_order_amount"] == 500000
    assert body["whitelist"] == ["005930"]
    assert body["effective"]["max_positions"] == settings.DEFAULT_MAX_POSITIONS

    reset = client.patch("/api/v1/trading/settings", json={"max_order_amount": None}, headers=headers)
    assert reset.json()["effective"]["max_order_amount"] == settings.DEFAULT_MAX_ORDER_AMOUNT

    live = client.patch("/api/v1/trading/settings", json={"automation_mode": "LIVE_AUTO"}, headers=headers)
    assert live.status_code == 422


def test_broker_status_is_shown_in_app_status(session_factory, push, clock, client):
    class BrokenBroker(FakeBroker):
        def balance(self):
            raise KisError("유효하지 않은 AppKey입니다.", "EGW00103")

    headers = login(client)
    assert client.get("/api/v1/trading/status", headers=headers).json()["broker_status"] is None

    service = OrderService(lambda: BrokenBroker(), NotificationService(push), clock=clock)
    with session_factory() as db:
        assert service.sync_account(db) is None
    status = client.get("/api/v1/trading/status", headers=headers).json()
    assert status["broker_status"]["ok"] is False
    assert "EGW00103" in status["broker_status"]["message"]
    assert status["broker_connected"] is False

    def bad_config():
        raise ValueError("KIS_ACCOUNT_NO는 8자리 또는 10자리 계좌번호여야 합니다")

    with session_factory() as db:
        OrderService(bad_config, NotificationService(push), clock=clock).sync_account(db)
    assert "설정 오류" in client.get("/api/v1/trading/status", headers=headers).json()["broker_status"]["message"]

    with session_factory() as db:
        OrderService(lambda: FakeBroker(), NotificationService(push), clock=clock).sync_account(db)
    status = client.get("/api/v1/trading/status", headers=headers).json()
    assert status["broker_status"]["ok"] is True and status["broker_connected"] is True
