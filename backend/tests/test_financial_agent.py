"""Financial agent: rules on DART reports, stored opinions, and where they show."""
from datetime import date, datetime, timedelta, timezone

import pytest
from sqlalchemy import select

from app.core.error_code import ErrorCode
from app.core.exceptions import ProjectException
from app.schemas.trading import AgentReport, Order, Position, Signal
from app.services import agent_reports
from app.services.financial_agent import FinancialAgent, report_periods
from tests.test_orders import (  # noqa: F401 (fixtures)
    add_signal,
    broker,
    client,
    clock,
    login,
    push,
    service,
    session_factory,
)

TODAY = date(2026, 12, 23)


def row(name, now, before=None, older=None, **extra):
    return {
        "fs_div": "CFS", "account_nm": name, "rcept_no": "20261114000123",
        "thstrm_amount": now, "frmtrm_amount": before, "bfefrmtrm_amount": older, **extra,
    }


def healthy(**changes):
    rows = {
        "매출액": row("매출액", "1,200", "1,000"),
        "영업이익(손실)": row("영업이익(손실)", "150", "100", "90"),
        "유동자산": row("유동자산", "600", "500"),
        "유동부채": row("유동부채", "300", "300"),
        "부채총계": row("부채총계", "400", "400"),
        "자본금": row("자본금", "100", "100"),
        "자본총계": row("자본총계", "1,000", "900"),
    }
    rows.update(changes)
    return [item for item in rows.values() if item]


class FakeStatements:
    def __init__(self, reports, error=None):
        self.reports = reports  # (year, kind) -> rows
        self.error = error
        self.calls = []

    def get_key_financial_accounts(self, symbol, year, kind):
        self.calls.append((year, kind))
        if self.error:
            raise self.error
        return {"items": self.reports.get((year, kind), [])}


def assess(reports, symbol="005930"):
    return FinancialAgent(FakeStatements(reports), today=lambda: TODAY).assess(symbol)


def test_periods_are_newest_first_and_only_ended_ones():
    assert report_periods(TODAY)[:4] == [
        (2026, "q3"), (2026, "half"), (2026, "q1"), (2025, "annual")
    ]
    assert report_periods(date(2026, 2, 1))[0] == (2025, "annual")
    # Early in the year last year's annual report is not filed yet.
    assert (2024, "annual") in report_periods(date(2026, 2, 1))


def test_healthy_company_is_positive_with_a_source_link():
    opinion = assess({(2026, "q3"): healthy(), (2025, "annual"): healthy()})
    assert opinion.verdict == "POSITIVE" and 0 < opinion.confidence <= 0.9
    assert opinion.basis == "2026년 3분기 보고서"
    assert opinion.reasons[0] == {
        "text": "본업 이익이 1년 전보다 50% 늘었어요",
        "url": "https://dart.fss.or.kr/dsaf001/main.do?rcpNo=20261114000123",
    }
    assert len(opinion.reasons) == 3


def test_falls_back_to_the_newest_report_that_is_filed():
    statements = FakeStatements({(2026, "half"): healthy(), (2025, "annual"): healthy()})
    opinion = FinancialAgent(statements, today=lambda: TODAY).assess("005930")
    assert opinion.basis == "2026년 반기 보고서"
    assert statements.calls == [(2026, "q3"), (2026, "half"), (2025, "annual")]


def test_cumulative_amounts_are_used_when_reported():
    profit = row("영업이익", "10", "50", thstrm_add_amount="300", frmtrm_add_amount="200")
    opinion = assess({(2026, "q3"): healthy(**{"영업이익(손실)": profit})})
    assert opinion.data["operating_profit"] == 300 and opinion.data["operating_profit_before"] == 200


def test_repeated_losses_are_negative_unless_recovered():
    losses = healthy(**{"영업이익(손실)": row("영업이익(손실)", "-50", "-40", "-30")})
    still = healthy(**{"영업이익(손실)": row("영업이익(손실)", "-20", "-30")})
    opinion = assess({(2026, "q3"): still, (2025, "annual"): losses})
    assert opinion.verdict == "NEGATIVE" and "3년 연속 적자" in opinion.reasons[0]["text"]

    recovered = healthy(**{"영업이익(손실)": row("영업이익(손실)", "30", "-30")})
    opinion = assess({(2026, "q3"): recovered, (2025, "annual"): losses})
    assert opinion.verdict != "NEGATIVE"
    assert any("흑자" in reason["text"] for reason in opinion.reasons)


def test_debt_jump_and_capital_erosion_are_negative_even_with_good_profit():
    jump = healthy(**{"부채총계": row("부채총계", "1,800", "900"), "자본총계": row("자본총계", "1,000", "900")})
    opinion = assess({(2026, "q3"): jump})
    assert opinion.verdict == "NEGATIVE" and "100%에서 180%로" in opinion.reasons[0]["text"]

    eroded = healthy(**{"자본총계": row("자본총계", "80", "120"), "부채총계": row("부채총계", "40", "40")})
    assert "자본잠식" in assess({(2026, "q3"): eroded}).reasons[0]["text"]


def test_bank_debt_is_not_judged():
    bank = healthy(**{
        "매출액": None, "유동자산": None, "유동부채": None,
        "부채총계": row("부채총계", "13,000", "9,000"),
    })
    opinion = assess({(2026, "q3"): bank})
    assert opinion.data["financial_company"] and opinion.verdict == "POSITIVE"
    assert not any("빚" in reason["text"] for reason in opinion.reasons)


def test_no_report_and_unknown_company_give_no_opinion():
    assert assess({}) is None
    assert assess({}, symbol="AAPL") is None
    missing = FakeStatements({}, error=ProjectException(ErrorCode.FS404_1))
    assert FinancialAgent(missing, today=lambda: TODAY).assess("069500") is None


def test_run_stores_changes_only_and_reports_failures(session_factory):
    statements = FakeStatements({(2026, "q3"): healthy()})
    agent = FinancialAgent(statements, today=lambda: TODAY)
    with session_factory() as db:
        db.add(Position(account_type="PAPER", symbol="000660", quantity=1))
        db.commit()
        symbols = agent_reports.watched_symbols(db)
        assert "000660" in symbols
        detail = agent.run(db)
        assert detail == f"{len(symbols)}종목 점검"
        agent.run(db)
        rows = db.scalars(select(AgentReport).where(AgentReport.symbol == "000660")).all()
        assert len(rows) == 1

        statements.reports = {(2026, "q3"): healthy(**{"매출액": row("매출액", "500", "1,000")})}
        agent.run(db)
        rows = db.scalars(select(AgentReport).where(AgentReport.symbol == "000660")).all()
        assert len(rows) == 2

        statements.error = ProjectException(ErrorCode.DART401_1)
        with pytest.raises(ProjectException):
            agent.run(db)


def test_opinion_shows_on_orders_and_pushes_but_does_not_change_the_order(
    client, session_factory, service, push
):
    def propose():
        with session_factory() as db:
            [order] = service.handle_new_signals(db, [add_signal(db)])
            return order

    plain = propose()
    assert "재무 의견" not in push.sent[-1]["body"]
    with session_factory() as db:
        db.delete(db.get(Order, plain.id))
        opinion = agent_reports.Opinion(
            "NEGATIVE", 0.7, "설명", "2026년 3분기 보고서", [{"text": "2년 연속 적자예요", "url": None}]
        )
        report = agent_reports.save(db, "financial", plain.symbol, opinion)
        # The API uses the order's own (test clock) time.
        report.created_at = datetime(2020, 1, 1, tzinfo=timezone.utc)
        db.commit()
        [again] = service.handle_new_signals(db, [db.get(Signal, plain.signal_id)])
    assert (again.quantity, again.status) == (plain.quantity, plain.status)
    assert "재무 의견(참고) 주의: 2년 연속 적자예요" in push.sent[-1]["body"]

    [item] = client.get("/api/v1/orders", headers=login(client)).json()
    assert item["opinions"][0]["agent_label"] == "재무"
    assert item["opinions"][0]["verdict_label"] == "주의"


def test_opinion_is_the_one_known_at_that_time(session_factory):
    now = datetime.now(timezone.utc)
    with session_factory() as db:
        for days, verdict in ((10, "POSITIVE"), (2, "NEGATIVE")):
            db.add(AgentReport(
                agent="financial", symbol="005930", verdict=verdict, confidence=0.5,
                explanation="x", basis="b", created_at=now - timedelta(days=days),
            ))
        db.commit()
        before, between, latest = agent_reports.opinions_at(
            db, [("005930", now - timedelta(days=d)) for d in (20, 5, 0)]
        )
    assert before == []
    assert between[0]["verdict"] == "POSITIVE" and latest[0]["verdict"] == "NEGATIVE"
