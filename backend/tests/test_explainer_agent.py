"""Explainer: may only reword decisions, and wrong numbers never get out."""
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.api.v1 import auth, hub
from app.core.database import get_db
from app.core.handlers import register_exception_handlers
from app.schedulers import trading_scheduler
from app.schemas.trading import AgentRun, AnalysisSummary, HubDecision
from app.schemas.user import User
from app.services.explainer_agent import (
    ExplainerAgent,
    Explanation,
    SourceFact,
    check,
    plain_summary,
    summary_facts,
    weights,
)
from app.services.notification_service import NotificationService
from app.services.order_service import OrderService
from tests.test_hub_agent import ScriptedLLM
from tests.test_orders import (  # noqa: F401 (fixtures)
    SIGNAL_DAY, broker, clock, login, push, service, session_factory,
)

NAMES = {"005930": "삼성전자", "000660": "SK하이닉스", "005935": "삼성전자우"}


def said(*sentences):
    return Explanation(sentences=[{"text": text, "sources": list(ids)} for text, ids in sentences])


def decision(symbol="005930", action="HOLD", source="AI", evidence=(("기술", "RSI가 47이에요"),),
             summary="지켜보기로 했어요.", popular=False, user_id=1):
    return HubDecision(
        user_id=user_id, symbol=symbol, decision_date=SIGNAL_DAY, action=action, source=source,
        confidence=0.7, summary=summary, close_price=70_000.0,
        evidence=[{"agent": agent, "text": text} for agent, text in evidence],
        data={"popular": popular}, model="m", prompt_version="1",
    )


FACTS = [
    SourceFact("모두 3종목을 살펴보고 매수 1종목, 매도 0종목, 유지 2종목으로 정했어요."),
    SourceFact("RSI가 47이에요", "삼성전자", "유지"),
    SourceFact("이익이 42% 늘었어요", "SK하이닉스", "매수"),
    SourceFact("뉴스가 적어요", "삼성전자우", "유지"),
]


def test_a_text_that_keeps_to_its_facts_passes():
    output = said(
        ("오늘은 3종목을 보고 1종목만 매수로 정했어요.", [0]),
        ("SK하이닉스는 이익이  42% 늘어 매수로 정했어요.", [2]),
        ("삼성전자우는 소식이 적어 지켜봐요.", [3, 99]),
    )
    assert check(output, FACTS, 600).count("요.") == 3


@pytest.mark.parametrize("sentence, problem", [
    (("이익이 43% 늘었어요.", [2]), "숫자"),
    (("삼성전자는 이익이 42% 늘었어요.", [1]), "숫자"),  # another stock's number
    (("삼성전자는 이익이 42% 늘었어요.", [2]), "종목"),
    (("삼성전자우는 RSI가 47이에요.", [1]), "종목"),
    (("삼성전자는 매수로 정했어요.", [1]), "판단"),
    (("SK하이닉스를 매수하세요.", [2]), "권하는"),
    (("좋은 하루였어요.", []), "근거"),
    (("좋은 하루였어요.", [99]), "근거"),
    (("가" * 700, [1]), "길이"),
])
def test_a_text_that_says_more_is_refused(sentence, problem):
    with pytest.raises(ValueError, match=problem):
        check(said(sentence), FACTS, 600)


def test_nothing_about_the_account_reaches_the_summary():
    rows = [
        decision(evidence=(("계좌", "이 종목 10주를 80,000원에 샀어요"), ("재무", "빚이 적어요"),
                           ("기술", "질문: 80,000원보다 낮나요? / 답: 네")),
                 summary="산 가격보다 12.5% 낮아요."),
        decision("000660", source="RULE", evidence=(), summary="오늘 공시를 확인하지 못했어요."),
        decision("005935", "SELL", evidence=(("전략 신호", "매도 신호예요"), ("지난 판단", "유지였어요"))),
    ]
    facts = summary_facts(rows, NAMES)
    assert [(f.stock, f.action, f.text) for f in facts[1:]] == [
        ("삼성전자우", "매도", "매도 신호예요"),
        ("SK하이닉스", "유지", "오늘 공시를 확인하지 못했어요."),
        ("삼성전자", "유지", "빚이 적어요"),
    ]
    assert weights(rows) == {"technical": 0.667, "financial": 0.333}
    text = plain_summary(rows, NAMES)
    assert "매도 1종목" in text and "매도로 정한 종목은 삼성전자우예요" in text
    assert "1종목은 안전 규칙" in text


def test_the_second_try_hears_what_was_wrong():
    good = said(("삼성전자는 RSI가 47이라 지켜봐요.", [1]))
    llm = ScriptedLLM(said(("이익이 999% 늘었어요.", [1])), good)
    text, by_ai = ExplainerAgent(lambda: llm).summarize([decision()], NAMES)
    assert by_ai and "47" in text
    assert "999" in llm.prompts[1] and '"stock": "삼성전자"' in llm.prompts[0]
    assert "{facts}" not in llm.prompts[0]


@pytest.mark.parametrize("bad", [
    said(("이익이 999% 늘었어요.", [1])), said(), None, RuntimeError("timeout"),
])
def test_code_writes_the_summary_when_the_ai_cannot(bad):
    llm = ScriptedLLM(bad)
    text, by_ai = ExplainerAgent(lambda: llm).summarize([decision()], NAMES)
    assert not by_ai and "유지 1종목" in text and "999" not in text and len(llm.prompts) == 2


def explain_with(broker, push, clock, llm):
    agent = ExplainerAgent(lambda: None, lambda: llm)
    return OrderService(
        lambda: broker, NotificationService(push), clock=clock, explain=agent.push_text
    )


@pytest.mark.parametrize("output, start", [
    (said(("RSI가 47이라 무리 없는 수준이에요.", [1])), "RSI가 47이라 무리 없는"),
    (said(("RSI가 88이에요.", [1])), "흐름이 좋아요."),
    (RuntimeError("timeout"), "흐름이 좋아요."),
])
def test_pushes_carry_the_reason_and_never_wait_for_a_second_try(
        session_factory, broker, push, clock, output, start):
    llm = ScriptedLLM(output)
    with session_factory() as db:
        row = decision(action="BUY", summary="흐름이 좋아요.", user_id=db.scalar(select(User.id)))
        db.add(row)
        db.commit()
        [order] = explain_with(broker, push, clock, llm).handle_hub_decisions(db, [row])
    body = push.sent[-1]["body"]
    assert order.status == "PROPOSED" and len(llm.prompts) == 1
    assert body.startswith(start) and "88" not in body and "승인하면" in body


def test_job_writes_once_and_a_failure_stays_inside(session_factory, monkeypatch):
    llm = ScriptedLLM(said(("삼성전자는 RSI가 47이라 지켜봐요.", [1])))
    agent = ExplainerAgent(lambda: llm)
    monkeypatch.setattr(trading_scheduler, "SessionLocal", session_factory)
    monkeypatch.setattr(trading_scheduler, "container", SimpleNamespace(explainer_agent=agent))
    trading_scheduler.explain_job()  # no decision yet
    with session_factory() as db:
        assert db.scalar(select(AgentRun)).detail == "요약할 판단 없음"
        db.add(decision(user_id=db.scalar(select(User.id))))
        db.commit()
    trading_scheduler.explain_job()
    trading_scheduler.explain_job()
    with session_factory() as db:
        [row] = db.scalars(select(AnalysisSummary)).all()
        assert (row.summary_date, row.weights) == (SIGNAL_DAY, {"technical": 1.0})
    assert len(llm.prompts) == 1

    def fail(db):
        raise RuntimeError("down")

    ran = []
    monkeypatch.setattr(trading_scheduler, "container", SimpleNamespace(
        explainer_agent=SimpleNamespace(run=fail),
        signal_service=SimpleNamespace(run_daily=lambda db, notify: []),
        order_service=SimpleNamespace(handle_hub_decisions=lambda db, rows: ran.append(rows) or []),
    ))
    with session_factory() as db:
        rows = db.scalars(select(HubDecision)).all()
    monkeypatch.setattr(trading_scheduler, "_hub_decisions", lambda signals: rows)
    trading_scheduler.daily_signal_job()
    with session_factory() as db:
        states = {run.agent: run.status for run in db.scalars(select(AgentRun))}
    assert ran and states["hub"] == "DONE" and states["explainer"] == "FAILED"


def test_api_gives_the_latest_summary(session_factory):
    app = FastAPI()
    register_exception_handlers(app)
    app.include_router(auth.router)
    app.include_router(hub.router)

    def override_db():
        with session_factory() as db:
            yield db

    app.dependency_overrides[get_db] = override_db
    client = TestClient(app)
    assert client.get("/api/v1/hub/summary").status_code == 401
    headers = login(client)
    assert client.get("/api/v1/hub/summary", headers=headers).json() is None
    with session_factory() as db:
        db.add(AnalysisSummary(summary_date=SIGNAL_DAY, text="요약이에요.", weights={}))
        db.commit()
    assert client.get("/api/v1/hub/summary", headers=headers).json() == {
        "date": SIGNAL_DAY.isoformat(), "text": "요약이에요."
    }
