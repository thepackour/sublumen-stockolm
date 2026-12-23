"""Tests for roadmap stage 0-1: login, devices, strategy configs, signals."""
import os
from datetime import date, timedelta

os.environ.setdefault("GEMINI_API_KEY", "test-key")

import httpx
import numpy as np
import pandas as pd
import pyotp
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.api.v1 import auth, devices, signals, strategy_configs, trading
from app.clients.expo_push_client import ExpoPushClient, PushMessage
from app.core.config import settings
from app.core.database import get_db
from app.core.handlers import register_exception_handlers
from app.core.security import hash_password
from app.schemas import Base
from app.schemas.trading import AuditLog, Device, Signal, StrategyConfig
from app.schemas.user import User
from app.services.auth_service import ensure_admin_user
from app.services.notification_service import NotificationService
from app.services.signal_service import SignalService
from app.services.stock_query_service import StockQueryService
from app.services.technical_analysis_service import TechnicalAnalysisService

PASSWORD = "correct horse battery"
TOKEN = "ExponentPushToken[abc123]"


class FakeFdrClient:
    def __init__(self, frame: pd.DataFrame):
        self.frame = frame

    def get_stock_price(self, symbol, start, end=None):
        frame = self.frame.loc[str(start):str(end)] if end else self.frame.loc[str(start):]
        return frame.rename(columns={"open": "Open", "close": "Close"})


class KnownStocks:
    """Prices for two stocks; an empty table or an error for any other code."""

    def get_stock_price(self, symbol, start, end=None):
        if symbol == "BROKEN":
            raise ValueError("no such page")
        return pd.DataFrame({"Close": [1.0] if symbol in ("005930", "000660") else []})


def make_prices(days: int = 400, seed: int = 7) -> pd.DataFrame:
    index = pd.bdate_range("2025-01-01", periods=days)
    rng = np.random.default_rng(seed)
    close = 100 * np.exp(np.cumsum(rng.normal(0, 0.02, days)))
    return pd.DataFrame({"open": close * 0.999, "close": close}, index=index)


class RecordingPush:
    def __init__(self, responses=None):
        self.sent: list[list[dict]] = []

    def send(self, messages):
        from app.clients.expo_push_client import PushResult
        self.sent.append([m.payload() for m in messages])
        return PushResult(sent=len(messages))


@pytest.fixture
def session_factory(monkeypatch):
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    Base.metadata.create_all(engine)
    monkeypatch.setattr(settings, "JWT_SECRET", "x" * 40)
    monkeypatch.setattr(settings, "ADMIN_EMAIL", "Me@Example.com")
    monkeypatch.setattr(settings, "ADMIN_PASSWORD_HASH", hash_password(PASSWORD))
    monkeypatch.setattr(settings, "ADMIN_TOTP_SECRET", "")
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    with factory() as db:
        ensure_admin_user(db)
    return factory


@pytest.fixture
def prices():
    return make_prices()


@pytest.fixture
def push():
    return RecordingPush()


@pytest.fixture
def signal_service(prices, push):
    return SignalService(
        TechnicalAnalysisService(FakeFdrClient(prices)), NotificationService(push)
    )


@pytest.fixture
def client(session_factory, signal_service):
    app = FastAPI()
    register_exception_handlers(app)
    for module in (auth, devices, strategy_configs, signals, trading):
        app.include_router(module.router)

    def override_db():
        with session_factory() as db:
            yield db

    app.dependency_overrides[get_db] = override_db
    app.dependency_overrides[signals.get_signal_service] = lambda: signal_service
    app.dependency_overrides[strategy_configs.get_stock_query_service] = (
        lambda: StockQueryService(None, KnownStocks())
    )
    app.dependency_overrides[devices.get_notification_service] = (
        lambda: signal_service.notifications
    )
    return TestClient(app)


def login(client, **extra) -> dict:
    response = client.post(
        "/api/v1/auth/login",
        json={"email": "me@example.com", "password": PASSWORD, **extra},
    )
    assert response.status_code == 200, response.text
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


# ---- auth ----------------------------------------------------------------

def test_login_and_me(client):
    headers = login(client)
    me = client.get("/api/v1/auth/me", headers=headers)
    assert me.status_code == 200
    assert me.json()["email"] == "me@example.com"
    assert me.json()["role"] == "admin"


def test_wrong_password_and_missing_token_are_rejected(client):
    bad = client.post(
        "/api/v1/auth/login", json={"email": "me@example.com", "password": "nope"}
    )
    assert bad.status_code == 401
    assert bad.json()["code"] == "AUTH401_1"
    assert client.get("/api/v1/signals").status_code == 401
    forged = {"Authorization": "Bearer not-a-jwt"}
    assert client.get("/api/v1/signals", headers=forged).status_code == 401


def test_totp_is_required_when_configured(client, monkeypatch):
    secret = pyotp.random_base32()
    monkeypatch.setattr(settings, "ADMIN_TOTP_SECRET", secret)
    without = client.post(
        "/api/v1/auth/login", json={"email": "me@example.com", "password": PASSWORD}
    )
    assert without.status_code == 401
    assert without.json()["code"] == "AUTH401_2"
    login(client, otp=pyotp.TOTP(secret).now())


def test_weak_jwt_secret_refuses_login(client, monkeypatch):
    monkeypatch.setattr(settings, "JWT_SECRET", "short")
    response = client.post(
        "/api/v1/auth/login", json={"email": "me@example.com", "password": PASSWORD}
    )
    assert response.status_code == 500
    assert response.json()["code"] == "AUTH500_1"


# ---- devices & push --------------------------------------------------------

def test_device_registration_is_idempotent(client, session_factory, push):
    headers = login(client)
    body = {"expo_push_token": TOKEN, "platform": "ios", "name": "phone"}
    first = client.post("/api/v1/devices", json=body, headers=headers)
    second = client.post("/api/v1/devices", json=body, headers=headers)
    assert first.status_code == second.status_code == 200
    assert first.json()["id"] == second.json()["id"]

    bad = client.post(
        "/api/v1/devices", json={"expo_push_token": "not-an-expo-token"}, headers=headers
    )
    assert bad.status_code == 400

    test_push = client.post("/api/v1/devices/test-push", headers=headers)
    assert test_push.json() == {"sent": 1, "failed": 0}
    assert push.sent[-1][0]["to"] == TOKEN


def test_expo_client_batches_and_reports_unregistered_tokens():
    calls = []

    def handler(request: httpx.Request):
        payload = __import__("json").loads(request.content)
        calls.append(len(payload))
        data = [{"status": "ok", "id": "x"} for _ in payload]
        if len(calls) == 1:
            data[0] = {
                "status": "error",
                "message": "gone",
                "details": {"error": "DeviceNotRegistered"},
            }
        return httpx.Response(200, json={"data": data})

    client = ExpoPushClient(httpx.Client(transport=httpx.MockTransport(handler)))
    messages = [
        PushMessage(to=f"ExponentPushToken[{i}]", title="t", body="b") for i in range(150)
    ]
    result = client.send(messages)
    assert calls == [100, 50]
    assert result.sent == 149
    assert result.invalid_tokens == ["ExponentPushToken[0]"]


# ---- strategy configs & kill switch ---------------------------------------

def test_strategy_config_crud(client):
    headers = login(client)
    created = client.post(
        "/api/v1/strategy-configs",
        json={
            "name": "삼성 이평",
            "strategy": "sma_crossover",
            "parameters": {"short_window": 5},
            "symbols": ["005930", " 005930 ", "000660"],
        },
        headers=headers,
    )
    assert created.status_code == 200, created.text
    config = created.json()
    assert config["symbols"] == ["005930", "000660"]
    assert config["parameters"] == {"short_window": 5, "long_window": 60}

    invalid = client.post(
        "/api/v1/strategy-configs",
        json={"name": "x", "strategy": "sma_crossover",
              "parameters": {"unknown": 1}, "symbols": ["005930"]},
        headers=headers,
    )
    assert invalid.status_code == 400

    updated = client.patch(
        f"/api/v1/strategy-configs/{config['id']}", json={"enabled": False}, headers=headers
    )
    assert updated.json()["enabled"] is False
    assert client.delete(
        f"/api/v1/strategy-configs/{config['id']}", headers=headers
    ).status_code == 200
    assert client.get("/api/v1/strategy-configs", headers=headers).json() == []


def test_strategy_refuses_codes_without_prices(client, session_factory):
    headers = login(client)
    body = {"name": "x", "strategy": "sma_crossover", "symbols": ["005930", "003500", "BROKEN"]}
    refused = client.post("/api/v1/strategy-configs", json=body, headers=headers)
    assert refused.status_code == 400 and refused.json()["code"] == "STRATEGY400_1"
    assert "003500, BROKEN" in refused.json()["message"]
    assert client.get("/api/v1/strategy-configs", headers=headers).json() == []

    with session_factory() as db:  # saved before codes were checked
        config = StrategyConfig(
            user_id=db.scalar(select(User.id)), name="old", strategy="sma_crossover",
            parameters={}, symbols=["005930", "003500"],
        )
        db.add(config)
        db.commit()
        url = f"/api/v1/strategy-configs/{config.id}"
    for symbols, status in ((["003500", "000660"], 200), (["003500", "111111"], 400)):
        assert client.patch(url, json={"symbols": symbols}, headers=headers).status_code == status


def test_kill_switch_toggle_is_audited(client, session_factory):
    headers = login(client)
    assert client.get("/api/v1/trading/settings", headers=headers).json()["kill_switch"] is False
    on = client.patch("/api/v1/trading/settings", json={"kill_switch": True}, headers=headers)
    assert on.json()["kill_switch"] is True
    with session_factory() as db:
        actions = db.scalars(select(AuditLog.action)).all()
    assert "kill_switch_on" in actions
    status = client.get("/api/v1/trading/status", headers=headers).json()
    assert status["worker_alive"] is False
    assert status["automation_mode"] == "SIGNAL_ONLY"


# ---- daily signals ---------------------------------------------------------

def _signal_days(prices, strategy="sma_crossover", parameters=None):
    from app.technical_analysis import get_strategy
    analyzed, _ = get_strategy(strategy).apply(prices, parameters or {"short_window": 5, "long_window": 20})
    return analyzed[analyzed["signal"].isin(["BUY", "SELL"])]


def _add_config(session_factory, **overrides):
    with session_factory() as db:
        config = StrategyConfig(
            user_id=1,
            name="테스트",
            strategy="sma_crossover",
            parameters={"short_window": 5, "long_window": 20},
            symbols=["005930"],
            **overrides,
        )
        db.add(config)
        db.add(Device(user_id=1, expo_push_token=TOKEN))
        db.commit()
        return config.id


def test_run_daily_creates_one_signal_and_pushes(session_factory, signal_service, prices, push):
    _add_config(session_factory)
    signal_day = _signal_days(prices).index[-1].date()

    with session_factory() as db:
        created = signal_service.run_daily(db, as_of=signal_day)
        again = signal_service.run_daily(db, as_of=signal_day)
        stored = db.scalars(select(Signal)).all()

    assert len(created) == 1 and again == []
    assert len(stored) == 1
    assert stored[0].status == "NOTIFIED"
    assert stored[0].signal_date == signal_day
    assert len(push.sent) == 1
    assert push.sent[0][0]["data"]["symbol"] == "005930"


def test_run_daily_skips_holidays_hold_days_and_kill_switch(
    session_factory, signal_service, prices, push
):
    _add_config(session_factory)
    signal_days = set(_signal_days(prices).index.date)
    hold_day = next(d for d in prices.index.date[100:] if d not in signal_days)
    saturday = date(2026, 1, 3)

    with session_factory() as db:
        assert signal_service.run_daily(db, as_of=hold_day) == []
        assert signal_service.run_daily(db, as_of=saturday) == []

        from app.schemas.trading import RiskLimit
        db.scalar(select(RiskLimit)).kill_switch = True
        db.commit()
        last_signal_day = max(signal_days)
        assert signal_service.run_daily(db, as_of=last_signal_day) == []
    assert push.sent == []


@pytest.mark.parametrize(
    "strategy,parameters",
    [
        ("sma_crossover", {"short_window": 5, "long_window": 20}),
        ("rsi_rebound", {}),
        ("bollinger_rebound", {}),
    ],
)
def test_live_signals_match_backtest(signal_service, strategy, parameters):
    """Stage-1 gate: day-by-day live evaluation equals the backtest's signals."""
    report = signal_service.verify_against_backtest(
        "005930", strategy, parameters, date(2025, 6, 2), date(2026, 5, 29)
    )
    assert report["trading_days"] > 200
    assert report["backtest_signal_count"] > 0
    assert report["passed"], report["mismatches"][:5]


def test_verify_endpoint(client):
    headers = login(client)
    response = client.post(
        "/api/v1/signals/verify",
        json={"symbol": "005930", "strategy": "rsi_rebound",
              "start_date": "2025-06-02", "end_date": "2026-01-30"},
        headers=headers,
    )
    assert response.status_code == 200, response.text
    assert response.json()["passed"] is True


def test_signal_list_is_scoped_to_user(client, session_factory, signal_service, prices):
    _add_config(session_factory)
    with session_factory() as db:
        signal_service.run_daily(db, as_of=_signal_days(prices).index[-1].date())
    headers = login(client)
    items = client.get("/api/v1/signals", headers=headers).json()
    assert len(items) == 1
    assert items[0]["strategy_config_name"] == "테스트"
    detail = client.get(f"/api/v1/signals/{items[0]['id']}", headers=headers)
    assert detail.status_code == 200
    assert client.get("/api/v1/signals/999", headers=headers).status_code == 404


# ---- public status page ----------------------------------------------------

@pytest.fixture
def public_client(client):
    from app.api.v1 import public
    client.app.include_router(public.router)
    client.app.include_router(public.page_router)
    return client


def test_public_endpoints_are_off_by_default(public_client, monkeypatch):
    monkeypatch.setattr(settings, "PUBLIC_STATUS_ENABLED", False)
    assert public_client.get("/api/v1/public/status").status_code == 404
    assert public_client.get("/api/v1/public/signals").status_code == 404
    assert public_client.get("/api/v1/public/agents").status_code == 404
    assert public_client.get("/status").status_code == 404


def test_public_page_is_served_when_enabled(public_client, monkeypatch):
    monkeypatch.setattr(settings, "PUBLIC_STATUS_ENABLED", True)
    page = public_client.get("/status")
    assert page.status_code == 200
    assert page.headers["content-type"].startswith("text/html")
    assert "/api/v1/public/status" in page.text
    assert public_client.get("/").text == page.text


def test_public_signals_are_delayed_and_minimal(
    public_client, session_factory, signal_service, prices, monkeypatch
):
    import app.api.v1.public as public

    monkeypatch.setattr(settings, "PUBLIC_STATUS_ENABLED", True)
    monkeypatch.setattr(settings, "PUBLIC_SIGNAL_DELAY_DAYS", 1)
    _add_config(session_factory)
    signal_day = _signal_days(prices).index[-1].date()
    with session_factory() as db:
        assert signal_service.run_daily(db, as_of=signal_day)

    # Same day: hidden. A day later: visible, without price or parameters.
    monkeypatch.setattr(public, "market_today", lambda: signal_day)
    assert public_client.get("/api/v1/public/signals").json() == []
    monkeypatch.setattr(public, "market_today", lambda: signal_day + timedelta(days=1))
    items = public_client.get("/api/v1/public/signals").json()
    assert len(items) == 1
    assert set(items[0]) == {"symbol", "side", "signal_date", "strategy", "reason"}
    assert items[0]["strategy"] == "이동평균 교차"

    status = public_client.get("/api/v1/public/status").json()
    assert status["paused"] is False
    assert "kill_switch" not in status and "whitelist" not in status



def test_old_open_endpoints_are_gone_or_need_login():
    from fastapi.testclient import TestClient
    from app.main import app

    client = TestClient(app)
    for path in ("/api/v1/news", "/api/v1/exchange-rates"):
        assert client.get(path).status_code in (404, 405)
    assert client.post("/api/v1/backtests", json={}).status_code in (404, 405)
    assert client.post("/api/v1/chat", json={"question": "hi"}).status_code == 401
    assert client.get("/api/v1/stocks").status_code == 401
    assert client.get("/api/v1/technical-analysis/strategies").status_code == 401


def test_agent_runs_feed_the_public_agent_map(public_client, session_factory, monkeypatch):
    import asyncio
    import json as jsonlib

    from app.api.v1 import public
    from app.services.agent_activity import track

    monkeypatch.setattr(settings, "PUBLIC_STATUS_ENABLED", True)
    states = {a["id"]: a["state"] for a in public_client.get("/api/v1/public/agents").json()}
    assert states["technical"] == "idle" and states["explainer"] == "planned"

    with track(session_factory, "technical") as run:
        run.detail = "신호 2건"
    with pytest.raises(RuntimeError):
        with track(session_factory, "news"):
            raise RuntimeError("boom")

    agents = {a["id"]: a for a in public_client.get("/api/v1/public/agents").json()}
    assert agents["technical"]["state"] == "done"
    assert agents["technical"]["detail"] == "신호 2건"
    assert agents["news"]["state"] == "failed"

    async def first_frame():
        async for frame in public.agent_events(session_factory, poll=0, max_events=1):
            return frame

    frame = asyncio.run(first_frame())
    assert frame.startswith("event: agents\ndata: ")
    payload = jsonlib.loads(frame.split("data: ", 1)[1])
    assert {a["id"] for a in payload["agents"]} >= {"news", "hub", "risk", "order"}
    assert "worker_alive" in payload["status"]


def test_public_summary_is_null_until_written(public_client, session_factory, monkeypatch):
    from app.schemas.trading import AnalysisSummary

    monkeypatch.setattr(settings, "PUBLIC_STATUS_ENABLED", True)
    assert public_client.get("/api/v1/public/summary").json() is None
    with session_factory() as db:
        db.add(AnalysisSummary(summary_date=date(2026, 1, 5), text="요약", weights={"technical": 1.0}))
        db.commit()
    body = public_client.get("/api/v1/public/summary").json()
    assert body["text"] == "요약" and body["weights"] == {"technical": 1.0}
