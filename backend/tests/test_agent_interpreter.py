"""재무 and 기술 with an LLM: numbers come from code, bad answers are thrown away."""
from datetime import date

import pandas as pd
import pytest
from sqlalchemy import select

from app.schemas.trading import AgentReport
from app.services import agent_reports
from app.services.agent_interpreter import Fact, Interpretation, interpret
from app.services.agent_reports import Opinion
from app.services.financial_agent import FinancialAgent
from app.services.technical_agent import TechnicalAgent, find_facts, judge
from app.services.technical_analysis_service import TechnicalAnalysisService
from tests.test_app_api import FakeFdrClient, make_prices, session_factory  # noqa: F401 (fixture)
from tests.test_financial_agent import FakeStatements, healthy, row
from tests.test_sentiment_agent import FakeLLM

FACTS = [Fact("이익이 1,250억 원으로 12.5% 늘었어요", 2, "u0"), Fact("빚이 자기 돈의 180%예요", -2, "u1")]
RULE = Opinion("NEUTRAL", 0.6, "규칙 설명", "기준", [{"text": "규칙", "url": None}], {"score": 0})


def answer(verdict="POSITIVE", summary="이익이 12.5% 늘어 1,250억 원이 됐어요.", evidence=(1, 0)):
    return Interpretation(verdict=verdict, summary=summary, evidence=list(evidence))


def run(output, rule=RULE, **options):
    return interpret(lambda: FakeLLM(output), "역할", FACTS, rule, "참고용이에요.", **options)


def test_answer_explains_and_reasons_are_the_facts_of_code():
    opinion = run(answer())
    assert opinion.verdict == "POSITIVE" and opinion.confidence == 0.42  # moved one step
    assert opinion.explanation == "이익이 12.5% 늘어 1,250억 원이 됐어요. 참고용이에요."
    assert opinion.reasons == [
        {"text": FACTS[1].text, "url": "u1"}, {"text": FACTS[0].text, "url": "u0"}
    ]
    assert opinion.data["interpreted"] and opinion.data["rule_verdict"] == "NEUTRAL"
    assert run(answer("NEUTRAL")).confidence == 0.6


@pytest.mark.parametrize("output", [
    answer(summary="이익이 15% 늘었어요."),  # not in the facts
    answer(summary="지금 매수하세요."),
    answer(summary=""),
    answer(summary="좋아요. " * 100),
    answer(evidence=[7]),
    None,
])
def test_bad_answers_fall_back_to_the_rules(output):
    opinion = run(output)
    assert (opinion.verdict, opinion.explanation) == ("NEUTRAL", "규칙 설명")
    assert opinion.data == {"score": 0, "interpreted": False}


def test_two_steps_or_a_locked_verdict_are_refused():
    rule = Opinion("NEGATIVE", 0.8, "규칙 설명", "기준")
    assert run(answer("POSITIVE"), rule).verdict == "NEGATIVE"
    assert run(answer("NEUTRAL"), rule).verdict == "NEUTRAL"
    assert run(answer("NEUTRAL"), rule, locked=True).verdict == "NEGATIVE"
    assert run(answer("NEGATIVE"), rule, locked=True).data["interpreted"]


def statements(**changes):
    return FakeStatements({(2026, "q3"): healthy(**changes), (2025, "annual"): healthy()})


def financial(llm, source=None):
    return FinancialAgent(
        source or statements(), today=lambda: date(2026, 12, 23), llm_factory=lambda: llm
    )


def test_same_report_is_interpreted_once(session_factory):  # noqa: F811
    llm = FakeLLM(answer("POSITIVE", "본업 이익이 1년 전보다 50% 늘었어요.", [0]))
    agent = financial(llm)
    with session_factory() as db:
        for _ in range(2):
            opinion = agent.assess("005930", agent_reports.latest(db, "financial", "005930"))
            agent_reports.save(db, "financial", "005930", opinion)
        assert len(db.scalars(select(AgentReport)).all()) == 1
    assert len(llm.prompts) == 1
    prompt = llm.prompts[0]
    assert "본업 이익이 1년 전보다 50% 늘었어요" in prompt and "POSITIVE (긍정)" in prompt


def test_capital_erosion_is_marked_and_cannot_be_softened():
    source = statements(**{"자본총계": row("자본총계", "80", "120"), "부채총계": row("부채총계", "40", "40")})
    opinion = financial(FakeLLM(answer("NEUTRAL", "괜찮아 보여요.", [0])), source).assess("005930")
    assert opinion.verdict == "NEGATIVE" and not opinion.data["interpreted"]
    assert [item["kind"] for item in opinion.data["serious"]] == ["capital"]
    assert financial(FakeLLM(None)).assess("005930").data["serious"] == []


def technical(prices, llm=None, today=None):
    service = TechnicalAnalysisService(FakeFdrClient(prices))
    return TechnicalAgent(
        service, (lambda: llm) if llm else None, lambda: today or prices.index[-1].date()
    )


def trend(daily, days=400):
    index = pd.bdate_range("2025-01-01", periods=days)
    # Small ups and downs around the trend keep RSI away from its limits.
    close = pd.Series([100 * (1 + daily) ** i * (1.02 if i % 2 else 1) for i in range(days)], index)
    return pd.DataFrame({"open": close, "close": close, "volume": 1000}, index=index)


def test_rules_follow_the_trend():
    up, down = technical(trend(0.003)).assess("005930"), technical(trend(-0.003)).assess("005930")
    assert up.verdict == "POSITIVE" and "상승 흐름" in up.reasons[0]["text"]
    assert down.verdict == "NEGATIVE" and "하락 흐름" in down.reasons[0]["text"]
    assert up.basis.endswith("시세") and len(up.data["strategies"]) == 3


def test_technical_facts_reach_the_llm_and_its_answer_is_used():
    prices = make_prices()
    facts, data = find_facts(prices, prices.index[0].date())
    rule = judge(facts, data)
    llm = FakeLLM(answer(rule.verdict, "흐름을 조금 더 지켜볼 만해요.", [1]))
    opinion = technical(prices, llm).assess("005930")
    assert opinion.explanation.startswith("흐름을 조금 더 지켜볼 만해요.")
    assert opinion.reasons == [{"text": facts[1].text, "url": None}]
    assert "RSI" in llm.prompts[0] and "그냥 가지고 있었다면" in llm.prompts[0]


def test_backtest_period_is_the_real_one():
    def periods(days):
        prices = make_prices(days)
        last = prices.index[-1].date()
        return find_facts(prices, last.replace(year=last.year - 3))[0][-1].text

    assert "같은 3년 동안" in periods(900) and "같은 9개월 동안" in periods(200)


def test_technical_without_usable_prices():
    prices = make_prices()
    assert technical(prices.iloc[:50]).assess("005930") is None
    assert technical(prices, today=date(2026, 12, 1)).assess("005930") is None  # old bars
    halted = prices.copy()
    halted.iloc[-3:, halted.columns.get_loc("open")] = 0
    assert technical(halted).assess("005930").data["date"] == prices.index[-4].date().isoformat()
