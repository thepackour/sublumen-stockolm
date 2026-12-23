"""Hub: the LLM only chooses among what code left open, and any doubt means 유지."""
from datetime import date, datetime, timedelta, timezone

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.api.v1 import auth, hub
from app.core.config import settings
from app.core.database import get_db
from app.core.handlers import register_exception_handlers
from app.schedulers import trading_scheduler
from app.schemas.trading import (
    AgentReport,
    HubDecision,
    Order,
    Position,
    RiskLimit,
    Signal,
    StrategyConfig,
)
from app.schemas.user import User
from app.services import hub_agent
from app.services.hub_agent import HubAgent, HubAnswer, SpecialistReply
from app.services.notification_service import NotificationService
from app.services.order_service import OrderService
from tests.test_orders import (  # noqa: F401 (fixtures)
    KST, SIGNAL_DAY, add_signal, broker, clock, login, push, service, session_factory,
)

NOW = datetime(2026, 12, 18, 7, 10, tzinfo=timezone.utc)  # 16:10 KST


def answer(action="BUY", summary="흐름과 실적이 모두 좋아요.", evidence=(0,), confidence=0.7,
           ask_agent="none", ask=""):
    return HubAnswer(action=action, summary=summary, evidence=list(evidence),
                     confidence=confidence, ask_agent=ask_agent, ask=ask)


class ScriptedLLM:
    """Gives the listed outputs in order; the last one repeats."""

    def __init__(self, *outputs):
        self.outputs, self.prompts = list(outputs), []

    def with_structured_output(self, schema):
        return self

    def invoke(self, prompt):
        self.prompts.append(prompt)
        output = self.outputs.pop(0) if len(self.outputs) > 1 else self.outputs[0]
        if isinstance(output, Exception):
            raise output
        return output


def report(agent, verdict="POSITIVE", symbol="005930", checked_at=NOW, **data):
    base = {
        "technical": {"date": SIGNAL_DAY.isoformat(), "close": 70_000.0, "change": {"1": 1.2},
                      "strategies": [{"strategy": "sma_crossover", "signal": "BUY", "trades": 4,
                                      "return_rate": 12.0, "buy_and_hold": 5.0}],
                      "facts": ["RSI가 47이에요"]},
        "news": {"serious": [], "disclosures_checked": True, "facts": ["좋은 기사: 수주"]},
        "financial": {"serious": []},
        "sentiment": {},
    }[agent]
    return AgentReport(
        agent=agent, symbol=symbol, verdict=verdict, confidence=0.6, explanation=f"{agent} 설명이에요.",
        basis="기준", reasons=[{"text": f"{agent} 근거", "url": None}],
        data={**base, **data}, created_at=checked_at, checked_at=checked_at,
    )


def seed(db, *skip, **changes):
    for agent in ("technical", "news", "financial", "sentiment"):
        if agent not in skip:
            db.add(report(agent, **changes.get(agent, {})))
    db.commit()


def hold(db, quantity=10, average=80_000):
    db.add(Position(account_type="PAPER", symbol="005930", quantity=quantity, average_price=average))
    db.commit()


def gather(db, llm=None):
    user_id = db.scalar(select(User.id))
    return HubAgent(lambda: llm).gather(db, user_id, "005930", SIGNAL_DAY, now=NOW)


def decide(factory, *outputs, prepare=seed, votes=3):
    llm = ScriptedLLM(*outputs)
    with factory() as db:
        prepare(db)
        agent = HubAgent(lambda: llm)
        return agent.decide(gather(db), votes=votes), llm


# ---- what the hub reads ----------------------------------------------------

def test_material_has_opinions_signal_position_and_last_decision(session_factory):
    with session_factory() as db:
        seed(db, "sentiment")
        add_signal(db)
        hold(db)
        db.add(HubDecision(
            user_id=db.scalar(select(User.id)), symbol="005930", decision_date=date(2026, 12, 17),
            action="HOLD", source="AI", summary="지켜보기로 했어요.", model="m", prompt_version="1",
        ))
        db.commit()
        material = gather(db)
    text = "\n".join(item["text"] for item in material.items)
    for part in ("기술 의견은 긍정", "정서 의견은 오늘 자료가 없어요", "오늘 매수 신호", "과거 수익률은 12.0%",
                 "10주를 평균 80,000원", "12.5% 낮아요", "12월 17일에는 유지로"):
        assert part in text
    assert material.allowed == ("BUY", "SELL", "HOLD") and material.price == 70_000


@pytest.mark.parametrize("changes, reason", [
    ({"news": {"serious": [{"text": "거래가 정지됐어요"}]}}, "거래가 정지"),
    ({"news": {"disclosures_checked": False}}, "공시를 확인하지 못"),
    ({"news": {"checked_at": NOW - timedelta(hours=25)}}, "공시를 확인하지 못"),
    ({"financial": {"serious": [{"text": "자본잠식이에요"}]}}, "자본잠식"),
    ({"technical": {"date": "2026-12-17"}}, "오늘 시세"),
    ({"technical": {"change": {"1": 20.0}}}, "뒤따라"),
])
def test_code_blocks_buying_and_the_llm_is_not_even_asked(session_factory, changes, reason):
    outcome, llm = decide(session_factory, answer("BUY"), prepare=lambda db: seed(db, **changes))
    assert (outcome.action, outcome.source) == ("HOLD", "RULE") and reason in outcome.summary
    assert llm.prompts == []


def test_a_blocked_stock_that_is_held_can_only_be_sold(session_factory):
    def prepare(db):
        seed(db, news={"serious": [{"text": "거래가 정지됐어요"}]})
        hold(db)

    outcome, llm = decide(session_factory, answer("BUY"), prepare=prepare)
    assert (outcome.action, outcome.source) == ("HOLD", "ERROR") and len(llm.prompts) == 2


def test_a_held_stock_can_be_sold(session_factory):
    def prepare(db):
        seed(db, technical={"verdict": "NEGATIVE"})
        hold(db)

    outcome, _ = decide(session_factory, answer("SELL"), prepare=prepare)
    assert outcome.action == "SELL"


# ---- answers ----------------------------------------------------------------

def test_a_trade_needs_the_same_answer_three_times(session_factory):
    outcome, llm = decide(session_factory, answer())
    assert (outcome.action, outcome.source, outcome.confidence) == ("BUY", "AI", 0.7)
    assert outcome.answers == ["BUY"] * 3 and len(llm.prompts) == 3
    assert outcome.evidence[0]["agent"] == "기술"


@pytest.mark.parametrize("second", [answer("HOLD"), RuntimeError("timeout"), None])
def test_different_answers_mean_hold(session_factory, second):
    outcome, _ = decide(session_factory, answer(), answer(), second)
    assert (outcome.action, outcome.source) == ("HOLD", "DISAGREED")


def test_hold_is_not_asked_again(session_factory):
    outcome, llm = decide(session_factory, answer("HOLD"))
    assert (outcome.action, outcome.source) == ("HOLD", "AI") and len(llm.prompts) == 1


@pytest.mark.parametrize("bad", [
    answer("SELL"),  # not held
    answer(summary="이익이 999% 늘었어요."),
    answer(summary="지금 매수하세요."),
    answer(summary=" "),
    answer(evidence=(99,)),
    answer(confidence=70),
    None,
    RuntimeError("timeout"),
])
def test_bad_answers_mean_hold_after_one_retry(session_factory, bad):
    outcome, llm = decide(session_factory, bad)
    assert (outcome.action, outcome.source) == ("HOLD", "ERROR") and len(llm.prompts) == 2


def test_the_retry_says_what_was_wrong(session_factory):
    outcome, llm = decide(session_factory, answer(summary="이익이 999% 늘었어요."), answer())
    assert outcome.action == "BUY"
    assert "999" in llm.prompts[1] and "지난 답의 문제" not in llm.prompts[2]


# ---- questions to the specialists --------------------------------------------

def test_the_specialist_answers_from_its_own_facts(session_factory):
    question = answer("HOLD", ask_agent="technical", ask="과열됐나요?")
    outcome, llm = decide(
        session_factory, question, SpecialistReply(known=True, answer="RSI가 47이라 보통이에요."),
        answer("BUY", summary="RSI가 47이라 괜찮아요.", evidence=(0,)),
    )
    assert outcome.action == "BUY"
    assert "차트만 보는" in llm.prompts[1] and "좋은 기사" not in llm.prompts[1]
    assert "RSI가 47이라 보통이에요." in llm.prompts[2]
    assert "RSI가 47이라 보통이에요." in outcome.items[-1]["text"]


@pytest.mark.parametrize("reply", [
    SpecialistReply(known=False, answer="몰라요"),
    SpecialistReply(known=True, answer="RSI가 88이에요."),  # invented
])
def test_unusable_replies_are_not_passed_on(session_factory, reply):
    question = answer("HOLD", ask_agent="technical", ask="과열됐나요?")
    _, llm = decide(session_factory, question, reply, answer("HOLD"))
    assert "가진 자료로는 알 수 없어요" in llm.prompts[2] and "88" not in llm.prompts[2]


def test_no_more_than_two_questions(session_factory):
    question = answer("HOLD", ask_agent="news", ask="왜요?")
    reply = SpecialistReply(known=True, answer="수주 소식이에요.")
    outcome, llm = decide(session_factory, question, reply, question, reply, question)
    assert outcome.action == "HOLD" and len(llm.prompts) == 5
    assert "더 물을 수 없다" in llm.prompts[-1]


# ---- daily run and orders ------------------------------------------------------

@pytest.fixture
def now(monkeypatch):
    """``run`` reads the real clock; pretend it is the signal day."""
    class Fixed(datetime):
        @classmethod
        def now(cls, tz=None):
            return NOW.astimezone(tz)
    monkeypatch.setattr(hub_agent, "datetime", Fixed)


def test_run_decides_once_a_day_and_survives_a_failure(session_factory, now):
    with session_factory() as db:
        seed(db)
        db.scalar(select(StrategyConfig)).symbols = ["005930", "000660"]
        db.commit()
        agent = HubAgent(lambda: ScriptedLLM(answer()), "model-x")
        [other, samsung] = agent.run(db, SIGNAL_DAY)
        assert (other.symbol, other.action, other.source) == ("000660", "HOLD", "RULE")
        assert (samsung.action, samsung.model, samsung.close_price) == ("BUY", "model-x", 70_000)
        assert samsung.data["answers"] == ["BUY"] * 3 and samsung.data["items"]
        assert [d.id for d in agent.run(db, SIGNAL_DAY)] == [other.id, samsung.id]
        assert hub_agent.count_text([other, samsung]) == "매수 1 · 매도 0 · 유지 1"

        db.scalar(select(RiskLimit)).kill_switch = True
        db.commit()
        assert agent.run(db, SIGNAL_DAY) == []


def decision(db, action="BUY", symbol="005930", confidence=0.7, price=70_000.0):
    row = HubDecision(
        user_id=db.scalar(select(User.id)), symbol=symbol, decision_date=SIGNAL_DAY,
        action=action, source="AI", confidence=confidence, summary="흐름이 좋아요.",
        close_price=price, model="m", prompt_version="1",
    )
    db.add(row)
    db.commit()
    return row


@pytest.mark.parametrize("mode", ["APPROVAL", "PAPER_AUTO"])
def test_a_buy_waits_for_approval_in_every_mode(session_factory, service, push, mode):
    with session_factory() as db:
        db.scalar(select(RiskLimit)).automation_mode = mode
        row = decision(db)
        [order] = service.handle_hub_decisions(db, [row])
        assert (order.status, order.is_auto, order.quantity) == ("PROPOSED", False, 14)
        assert order.hub_decision_id == row.id and order.signal_id is None
        assert order.reason.startswith("흐름이 좋아요. → 매수 14주")
        assert push.sent[-1]["data"]["type"] == "order"
        assert service.handle_hub_decisions(db, [row]) == []  # a second run does nothing
        assert len(push.sent) == 1


def test_most_certain_buys_first_and_two_a_day(session_factory, service, push):
    with session_factory() as db:
        rows = [
            decision(db, symbol=symbol, confidence=confidence)
            for symbol, confidence in (("005930", 0.5), ("000660", 0.9), ("035720", 0.7))
        ]
        orders = service.handle_hub_decisions(db, rows)
        assert [order.symbol for order in orders] == ["000660", "035720"]
        assert "하루 2건" in rows[0].note and "하루 2건" in push.sent[-1]["body"]


def test_sell_uses_the_whole_position_and_the_brokers_price(session_factory, service, broker):
    broker.holdings = {"005930": 7}
    with session_factory() as db:
        [order] = service.handle_hub_decisions(db, [decision(db, "SELL", price=None)])
        assert (order.side, order.quantity, order.estimated_price) == ("SELL", 7, 70_000)


def test_no_second_order_while_one_is_open_and_alert_only_mode(session_factory, service, push):
    with session_factory() as db:
        service.handle_new_signals(db, [add_signal(db)])
        row = decision(db)
        assert service.handle_hub_decisions(db, [row]) == [] and "끝나지 않은" in row.note
        db.scalar(select(RiskLimit)).automation_mode = "SIGNAL_ONLY"
        other = decision(db, symbol="000660")
        assert service.handle_hub_decisions(db, [other, decision(db, "HOLD", "035720")]) == []
        assert push.sent[-1]["data"] == {
            "type": "hub", "decision_id": other.id, "symbol": "000660",
        }


@pytest.mark.parametrize("danger, status, sent", [
    (None, "SUBMITTED", 1), ("거래정지 공시", "VETOED", 0), (RuntimeError("DART down"), "APPROVED", 0),
])
def test_disclosures_are_read_again_before_buying(
        session_factory, broker, push, clock, danger, status, sent):
    def buy_danger(symbol):
        if isinstance(danger, Exception):
            raise danger
        return danger

    service = OrderService(
        lambda: broker, NotificationService(push), clock=clock, buy_danger=buy_danger
    )
    with session_factory() as db:
        [order] = service.handle_hub_decisions(db, [decision(db)])
        order.status = "APPROVED"
        db.commit()
        clock.now = datetime(2026, 12, 21, 9, 1, tzinfo=KST)
        service.submit_approved(db)
        db.refresh(order)
        assert order.status == status and len(broker.placed) == sent
        if status == "VETOED":
            assert order.veto_reason == danger and "거래정지" in push.sent[-1]["body"]


@pytest.mark.parametrize("enabled", [True, False])
def test_daily_job_uses_the_hub_or_goes_back_to_signals(
        session_factory, service, now, monkeypatch, enabled):
    class Container:
        hub_agent = HubAgent(lambda: ScriptedLLM(answer("HOLD")))
        order_service = service

        class signal_service:
            @staticmethod
            def run_daily(db, notify):
                return [add_signal(db)]

    monkeypatch.setattr(trading_scheduler, "container", Container)
    monkeypatch.setattr(trading_scheduler, "SessionLocal", session_factory)
    monkeypatch.setattr(trading_scheduler, "market_today", lambda: SIGNAL_DAY)
    monkeypatch.setattr(settings, "HUB_ENABLED", enabled)
    with session_factory() as db:
        seed(db)
    trading_scheduler.daily_signal_job()
    with session_factory() as db:
        assert len(db.scalars(select(Order)).all()) == (0 if enabled else 1)
        assert len(db.scalars(select(HubDecision)).all()) == (1 if enabled else 0)
        assert (db.scalar(select(Signal)).status == "REVIEWED") is enabled


def test_api_lists_own_decisions(session_factory):
    app = FastAPI()
    register_exception_handlers(app)
    app.include_router(auth.router)
    app.include_router(hub.router)

    def override_db():
        with session_factory() as db:
            yield db

    app.dependency_overrides[get_db] = override_db
    client = TestClient(app)
    with session_factory() as db:
        decision(db)
    assert client.get("/api/v1/hub/decisions").status_code == 401
    [item] = client.get("/api/v1/hub/decisions", headers=login(client)).json()
    assert item["action_label"] == "매수" and item["summary"] == "흐름이 좋아요."
    assert "data" not in item
