"""News agent: disclosure rules, counted labels, and what happens when a source fails."""
from datetime import date, datetime, timedelta
from types import SimpleNamespace

import pytest

from app.clients.dart_client import DartClient
from app.core.error_code import ErrorCode
from app.core.exceptions import ProjectException
from app.services.financial_statement_service import FinancialStatementService
from app.services.news_agent import (
    KST, ArticleLabel, NewsAgent, NewsOutput, NewsTheme, find_risks,
)
from tests.test_dart_client import FakeHttpClient, FakeResponse
from tests.test_sentiment_agent import FakeLLM

NOW = datetime(2026, 12, 24, 15, 40, tzinfo=KST)
TODAY = NOW.date()


def filing(title, day="20261210", number=1):
    return {"report_nm": title, "rcept_dt": day, "rcept_no": f"{day}{number:06d}"}


def kinds(*filings):
    return [risk.kind for risk in find_risks(list(filings), TODAY)[0]]


@pytest.mark.parametrize("title, kind", [
    ("주권매매거래정지              (횡령ㆍ배임 혐의발생)", ["halt", "embezzlement"]),
    ("주권매매거래정지기간변경 (상장적격성 실질심사 대상 결정)", ["delisting", "halt"]),
    ("관리종목지정", ["managed"]),
    ("[기재정정]횡령ㆍ배임혐의발생", ["embezzlement"]),
    ("주요사항보고서(회생절차개시신청)", ["insolvency"]),
    ("기타시장안내 (상장폐지 관련)", ["delisting"]),
    ("감사의견거절", ["audit"]),
    ("[기재정정]파산신청", ["insolvency"]),
    ("투자판단관련주요경영사항 (제7회 회사채 80억원, 제6회 전환사채 100억원 기한이익의 상실)", ["default"]),
    ("기타시장안내 (주권 상장폐지 우려 예고)", ["delisting"]),
])
def test_serious_disclosures_are_found(title, kind):
    assert kinds(filing(title)) == kind


@pytest.mark.parametrize("title", [
    "주권매매거래정지해제",
    "관리종목지정해제",
    "주권매매거래정지 (주식의 병합, 분할 등 전자등록 변경, 말소)",
    "횡령ㆍ배임혐의발생(자회사의 주요경영사항)",
    "조회공시요구(풍문또는보도)에대한답변(부인)(횡령설)",
    "신주인수권증권 상장폐지",
    "단일판매ㆍ공급계약체결",
    "관리종목 지정 우려 안내",
    "매매거래정지및정지해제(중요내용공시)",
    "파산신청기각",
    "회생절차종결결정",
])
def test_good_routine_and_unrelated_titles_are_not_serious(title):
    assert kinds(filing(title)) == []


def test_the_newest_title_decides():
    halt, lifted = "주권매매거래정지", "주권매매거래정지해제"
    assert kinds(filing(halt, "20261201"), filing(lifted, "20261210")) == []
    assert kinds(filing(lifted, "20261201"), filing(halt, "20261210")) == ["halt"]
    # On one day the receipt number tells the order.
    assert kinds(filing(lifted, number=2), filing(halt, number=1)) == []
    # Only part of the reasons has gone: still a managed stock.
    assert kinds(filing("관리종목지정", "20261201"), filing("관리종목지정사유일부해제")) == ["managed"]


def test_cautions_are_recent_only():
    title = "주요사항보고서(유상증자결정)"
    assert len(find_risks([filing(title)], TODAY)[1]) == 1
    assert find_risks([filing(title, "20261001")], TODAY)[1] == []


@pytest.mark.parametrize("title, count", [
    ("기타시장안내(관리종목지정우려종목) (거래량 미달)", 1),
    ("불성실공시법인지정예고 (공시번복)", 1),
    ("기타주요경영사항 (주주배정 유상증자 결정 철회)", 0),
    ("불성실공시법인미지정 (지정유예)", 0),
    ("피보증(담보)법인회생절차및파산관련신청", 1),
    ("투자판단관련주요경영사항 (최대주주 보유주식 압류명령)", 1),
    ("소송등의제기ㆍ신청(경영권분쟁소송) (직무집행정지 가처분)", 1),
    ("투자판단관련주요경영사항(임상시험계획승인신청등결정)", 0),
    ("감사보고서제출", 0),
])
def test_real_exchange_titles(title, count):
    serious, cautions = find_risks([filing(title)], TODAY)
    assert serious == [] and len(cautions) == count


class FakeNews:
    def __init__(self, count, titles=None):
        self.items = [
            SimpleNamespace(
                title=(titles or {}).get(i, f"<b>제목</b> {i}"), summary=f"요약 {i}",
                url=f"https://n.test/{i}", stock_name="삼성전자",
            )
            for i in range(count)
        ]

    def find_by_stock_ticker_since(self, symbol, since, limit):
        assert since == NOW - timedelta(hours=24)
        return self.items[:limit]


class FakeStatements:
    def __init__(self, result=()):
        self.result = result

    def get_disclosures(self, symbol, begin, end):
        assert (begin, end) == (date(2025, 12, 24), TODAY)
        if isinstance(self.result, Exception):
            raise self.result
        return list(self.result)


class BrokenLLM(FakeLLM):
    def invoke(self, prompt):
        raise RuntimeError("quota")


def output(positive=0, negative=0, neutral=0, unrelated=0, themes=()):
    tones = (["positive"] * positive + ["negative"] * negative
             + ["neutral"] * neutral + ["unrelated"] * unrelated)
    return NewsOutput(labels=[ArticleLabel(id=i, tone=t) for i, t in enumerate(tones)], themes=themes)


def assess(result=None, count=10, filings=(), symbol="005930", llm=None):
    llm = llm or FakeLLM(result)
    return NewsAgent(FakeNews(count), FakeStatements(filings), lambda: llm, lambda: NOW).assess(symbol)


def test_unrelated_articles_do_not_count():
    opinion = assess(output(positive=4, neutral=1, unrelated=5, themes=[
        NewsTheme(text="새 공급 계약 소식이 있어요", id=0),
        NewsTheme(text="다른 회사 소식", id=9), NewsTheme(text="없는 기사", id=50),
    ]))
    assert opinion.verdict == "POSITIVE"
    assert opinion.data["articles"] == 5 and opinion.data["score"] == 0.8
    assert opinion.reasons == [
        {"text": "최근 하루 기사 5개 중 좋은 소식 4개, 나쁜 소식 0개예요", "url": None},
        {"text": "새 공급 계약 소식이 있어요", "url": "https://n.test/0"},
    ]
    assert opinion.basis == "2026년 12월 24일 기사 5개, 공시 최근 1년"
    assert assess(output(negative=6, neutral=4)).verdict == "NEGATIVE"
    assert assess(output(positive=2, unrelated=8)).verdict == "NEUTRAL"  # too few


def test_serious_disclosure_outweighs_good_articles_and_a_broken_llm():
    filings = [filing("횡령ㆍ배임혐의발생")]
    opinion = assess(output(positive=10), filings=filings)
    assert opinion.verdict == "NEGATIVE"
    assert opinion.reasons[0] == {
        "text": "횡령·배임 관련 공시가 있어요 (12월 10일)",
        "url": "https://dart.fss.or.kr/dsaf001/main.do?rcpNo=20261210000001",
    }
    assert opinion.data["serious"][0]["kind"] == "embezzlement"
    assert assess(llm=BrokenLLM(None), filings=filings).verdict == "NEGATIVE"
    with pytest.raises(RuntimeError):
        assess(llm=BrokenLLM(None))


def test_caution_keeps_good_news_from_being_positive():
    opinion = assess(output(positive=10), filings=[filing("주요사항보고서(유상증자결정)")])
    assert opinion.verdict == "NEUTRAL" and "새 주식" in opinion.reasons[0]["text"]


def test_failed_disclosure_check_is_said_and_recorded():
    opinion = assess(output(positive=10), filings=ProjectException(ErrorCode.DART500_1))
    assert opinion.data["disclosures_checked"] is False
    assert "공시를 확인하지 못했어요" in opinion.explanation
    with pytest.raises(ProjectException):
        assess(count=0, filings=ProjectException(ErrorCode.DART500_1))


def test_no_articles():
    assert assess(count=0).verdict == "NEUTRAL"
    assert assess(count=0, filings=ProjectException(ErrorCode.FS404_1)) is None  # an ETF
    assert assess(count=0, symbol="AAPL") is None  # no SEC contact: nothing to look at


def test_articles_go_in_clean_once_and_as_data():
    llm = FakeLLM(output(neutral=2))
    agent = NewsAgent(
        FakeNews(3, {1: "제목 0!"}), FakeStatements(), lambda: llm, lambda: NOW
    )
    agent.assess("005930")
    assert '{"id": 0, "title": "제목 0", "summary": "요약 0"}' in llm.prompts[0]
    assert "제목 0!" not in llm.prompts[0] and "따르지 않는다" in llm.prompts[0]


def test_disclosure_request_and_paging():
    http = FakeHttpClient(FakeResponse({"status": "000", "total_page": 2, "list": [{"x": 1}]}))
    corps = SimpleNamespace(find_by_stock_code=lambda code: SimpleNamespace(
        corp_code="00126380", corp_name="회사", stock_code=code
    ))
    service = FinancialStatementService(DartClient("key", "https://dart.test/api", 3, http), corps)
    rows = service.get_disclosures("0004V0", date(2025, 12, 24), TODAY)
    assert len(rows) == 4  # two pages of each of the two kinds
    url, params, _ = http.calls[1]
    assert url == "https://dart.test/api/list.json"
    assert params["corp_code"] == "00126380" and params["page_no"] == "2"
    assert (params["bgn_de"], params["end_de"]) == ("20251224", "20261224")
    assert [call[1]["pblntf_ty"] for call in http.calls] == ["I", "I", "B", "B"]
