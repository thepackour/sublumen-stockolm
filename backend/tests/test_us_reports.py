"""US stocks: SEC numbers and filings judged by the same rules as DART ones."""
import os
from datetime import date, datetime, timezone

os.environ.setdefault("GEMINI_API_KEY", "test-key")

import httpx
import pytest

from app.clients.fdr_client import FdrClient
from app.clients.sec_client import SecClient, SecNotConfigured
from app.dto.StockInfo import StockInfo
from app.services.financial_agent import FinancialAgent, _money
from app.services.news_agent import NewsAgent
from app.services.stock_analysis_service import next_valid_until
from app.services.stock_overview_service import StockOverviewService
from app.services.stock_search_service import StockSearchService
from app.services.us_reports import UsReports, build_reports, find_filing_risks

TODAY = date(2026, 12, 24)


def fact(end, val, start=None, form="10-K", accn="0000000001-25-000001", filed="2025-11-01"):
    row = {"end": end, "val": val, "form": form, "accn": accn, "filed": filed, "fy": 1, "fp": "FY"}
    return {**row, "start": start} if start else row


K25 = dict(form="10-K", accn="0000000001-25-000009", filed="2025-10-31")
Q26 = dict(form="10-Q", accn="0000000001-26-000005", filed="2026-08-01")


def facts(**changes):
    """A company whose year ends in September, with nine months filed since."""
    items = {
        "Assets": [fact("2024-09-28", 900, **K25), fact("2025-09-27", 1000, **K25),
                   fact("2025-09-27", 1000, **Q26), fact("2026-06-27", 1100, **Q26)],
        "StockholdersEquity": [fact("2024-09-28", 500, **K25), fact("2025-09-27", 600, **K25),
                               fact("2026-06-27", 700, **Q26)],
        "AssetsCurrent": [fact("2025-09-27", 400, **K25), fact("2026-06-27", 500, **Q26)],
        "LiabilitiesCurrent": [fact("2025-09-27", 200, **K25), fact("2026-06-27", 200, **Q26)],
        "RevenueFromContractWithCustomerExcludingAssessedTax": [
            fact("2024-09-28", 1800, "2023-10-01", **K25),
            fact("2025-09-27", 2000, "2024-09-29", **K25),
            fact("2025-06-28", 1500, "2024-09-29", **Q26),
            fact("2026-06-27", 1800, "2025-09-28", **Q26),
            fact("2026-06-27", 600, "2026-03-29", **Q26),  # the quarter alone
        ],
        "OperatingIncomeLoss": [
            fact("2023-09-30", 250, "2022-09-25", **K25),
            fact("2024-09-28", 300, "2023-10-01", **K25),
            fact("2025-09-27", 400, "2024-09-29", **K25),
            fact("2025-06-28", 300, "2024-09-29", **Q26),
            fact("2026-06-27", 390, "2025-09-28", **Q26),
            fact("2026-06-27", 130, "2026-03-29", **Q26),
        ],
    }
    items.update(changes)
    return {"facts": {"us-gaap": {
        name: {"units": {"USD": rows}} for name, rows in items.items() if rows
    }}}


def test_newest_quarter_is_cumulative_and_compared_with_the_year_before():
    latest, annual = build_reports(facts(), 320193, TODAY)
    assert latest.income("매출액") == (1800, 1500)
    assert latest.income("영업이익") == (390, 300)
    assert latest.basis == "2026년 6월까지의 분기 보고서"
    # Total debts are not reported, so they come from the balance.
    assert latest.amount("부채총계") == 400
    assert latest.amount("부채총계", "frmtrm_amount") == 400
    assert [annual.amount("영업이익", c) for c in
            ("thstrm_amount", "frmtrm_amount", "bfefrmtrm_amount")] == [400, 300, 250]
    assert latest.url == (
        "https://www.sec.gov/Archives/edgar/data/320193/000000000126000005/"
        "0000000001-26-000005-index.htm"
    )


def test_a_correction_filed_later_wins():
    data = facts()
    data["facts"]["us-gaap"]["OperatingIncomeLoss"]["units"]["USD"].append(
        fact("2025-09-27", 350, "2024-09-29", form="10-K/A", accn="0000000001-26-000001", filed="2026-01-05")
    )
    assert build_reports(data, 1, TODAY)[1].amount("영업이익") == 350


def test_old_reports_and_empty_data_give_nothing():
    assert build_reports(facts(), 1, date(2029, 1, 1)) is None
    assert build_reports({"facts": {}}, 1, TODAY) is None


def test_foreign_filer_keeps_its_currency():
    form = dict(form="20-F", accn="0000000002-26-000001", filed="2026-04-15")
    data = {"facts": {"ifrs-full": {
        name: {"units": {"EUR": rows}} for name, rows in {
            "Assets": [fact("2025-12-31", 5e10, **form)],
            "Equity": [fact("2025-12-31", 2e10, **form)],
            "Revenue": [fact("2025-12-31", 3e10, "2025-01-01", **form)],
        }.items()
    }}}
    latest, annual = build_reports(data, 2, TODAY)
    assert latest is annual and latest.currency == "EUR" and latest.amount("매출액") == 3e10


class Sec:
    enabled = True

    def __init__(self, data=None, filings=()):
        self.data, self.rows, self.downloads = data, list(filings), 0

    def cik(self, symbol):
        return 1 if symbol == "AAPL" else None

    def company_facts(self, cik):
        self.downloads += 1
        return self.data

    def filings(self, cik, since):
        return self.rows


def agent(data):
    return FinancialAgent(None, today=lambda: TODAY, us_reports=UsReports(Sec(data)))


def test_financial_agent_judges_us_stocks_in_dollars():
    opinion = agent(facts()).assess("AAPL")
    assert opinion.verdict == "POSITIVE"
    assert "달러" in " ".join(opinion.data["facts"]) and "원" not in _money(5e9, "USD")
    assert agent(facts()).assess("SPY") is None  # not a company the SEC has reports of


def test_negative_equity_is_only_critical_without_profit():
    minus = [fact("2025-09-27", -100, **K25), fact("2026-06-27", -100, **Q26)]
    assert not agent(facts(StockholdersEquity=minus)).assess("AAPL").data["critical"]
    losing = agent(facts(StockholdersEquity=minus, OperatingIncomeLoss=[
        fact("2026-06-27", -50, "2025-09-28", **Q26),
    ])).assess("AAPL")
    assert losing.verdict == "NEGATIVE" and losing.data["serious"][0]["kind"] == "capital"


def test_overview_shows_the_annual_report_in_its_currency():
    sec = Sec(facts())
    reports = UsReports(sec)
    service = StockOverviewService(None, None, None, None, None, us_reports=reports)
    reports.load("AAPL", date.today())
    result = service.us_financials("AAPL")
    assert sec.downloads == 1  # the second question the same day uses the first answer
    if result is not None:  # the sample gets too old to show some day
        assert result["currency"] == "USD" and result["accounts"][0]["current"] == 2000


def filing(form, day, items=""):
    return {"form": form, "filingDate": day, "items": items, "accessionNumber": "0000000001-26-000001"}


def test_filing_rules():
    serious, cautions = find_filing_risks([
        filing("8-K", "2026-12-20", "4.01,9.01"),
        filing("NT 10-Q", "2026-12-10"),
        filing("8-K", "2026-11-01", "1.03,8.01"),
        filing("8-K", "2026-09-01", "4.01"),  # an old warning
        filing("8-K", "2026-02-01", "3.01"),  # and an old listing notice
    ], 1, TODAY)
    assert [risk.kind for risk in serious] == ["insolvency"]
    assert len(cautions) == 2
    # A foreign company files 6-K without item numbers: not checked, not safe.
    assert find_filing_risks([filing("6-K", "2026-12-01")], 1, TODAY) is None


def test_news_agent_blocks_buys_on_serious_or_unchecked_filings():
    def danger(*rows):
        return NewsAgent(
            None, None, None, now=lambda: datetime(2026, 12, 24, tzinfo=timezone.utc),
            us_reports=UsReports(Sec(filings=rows)),
        ).buy_danger("AAPL")

    assert danger(filing("8-K", "2026-12-01", "2.02")) is None
    assert "파산" in danger(filing("8-K", "2026-12-01", "1.03"))
    assert "확인할 수 없는" in danger(filing("6-K", "2026-12-01"))


def test_sec_client_names_its_contact_and_reads_older_files():
    seen = []

    def server(request):
        seen.append(request)
        path = request.url.path
        columns = lambda *days: {
            "form": ["8-K"] * len(days), "filingDate": list(days), "items": ["8.01"] * len(days),
            "accessionNumber": ["1"] * len(days),
        }
        if path.endswith("company_tickers.json"):
            return httpx.Response(200, json={"0": {"cik_str": 1067983, "ticker": "BRK-B"}})
        if path.endswith("older.json"):
            return httpx.Response(200, json=columns("2026-05-01", "2025-01-01"))
        if path.startswith("/submissions/"):
            return httpx.Response(200, json={"filings": {
                "recent": columns("2026-12-01"),
                "files": [{"name": "older.json", "filingTo": "2026-05-01"},
                          {"name": "ancient.json", "filingTo": "2020-01-01"}],
            }})
        return httpx.Response(404)

    client = SecClient(
        "me@example.com", httpx.Client(transport=httpx.MockTransport(server)), min_interval=0
    )
    assert client.cik("BRK.B") == 1067983
    assert [row["filingDate"] for row in client.filings(1067983, "2026-01-01")] == [
        "2026-12-01", "2026-05-01",
    ]
    assert client.company_facts(1) is None
    assert all("me@example.com" in request.headers["user-agent"] for request in seen)
    with pytest.raises(SecNotConfigured):
        SecClient("").cik("AAPL")


def test_us_stocks_are_found_by_korean_and_english_names():
    apple = StockInfo("AAPL", "애플", "NASDAQ", None, None, False, "USD", "Apple Inc")

    class Listing:
        def get_stock_list(self):
            return [apple]

    search = StockSearchService(Listing())
    assert search.search("애플") == [apple] and search.search("apple") == [apple]


def test_us_listing_pages_and_class_shares(monkeypatch):
    pages = []

    class Response:
        def __init__(self, page):
            self.page = page

        def raise_for_status(self):
            pass

        def json(self):
            return {"totalCount": 61, "stocks": [{
                "symbolCode": f"S{self.page}", "stockName": "이름", "stockNameEng": "Name",
                "industryCodeType": None,
            }]}

    def get(url, params, **_):
        pages.append(params["page"])
        return Response(params["page"])

    monkeypatch.setattr("app.clients.fdr_client.requests.get", get)
    frame = FdrClient()._get_us_listing("NYSE")
    assert sorted(pages) == [1, 2] and list(frame["Symbol"]) == ["S1", "S2"]

    asked = []
    monkeypatch.setattr(
        "app.clients.fdr_client.fdr.DataReader", lambda symbol, *_: asked.append(symbol)
    )
    for symbol in ("BRK.B", "AAPL", "005930"):
        FdrClient().get_stock_price(symbol, "2026-01-01")
    assert asked == ["BRK-B", "AAPL", "005930"]


def test_us_analysis_is_valid_until_the_morning_after_the_us_close():
    # Friday 10:00 KST -> Saturday 07:00 KST; Saturday 10:00 -> Tuesday 07:00.
    friday = datetime(2026, 12, 18, 1, 0, tzinfo=timezone.utc)
    assert next_valid_until(friday, is_us=True) == datetime(2026, 12, 18, 22, 0, tzinfo=timezone.utc)
    saturday = datetime(2026, 12, 19, 1, 0, tzinfo=timezone.utc)
    assert next_valid_until(saturday, is_us=True) == datetime(2026, 12, 21, 22, 0, tzinfo=timezone.utc)
