"""US companies in the shape the 재무 and 뉴스 agents already read.

``UsReports.load`` turns the SEC's numbers into the same ``Report`` that DART
reports become, so both markets are judged by the same rules.
``UsReports.filing_risks`` finds serious events in the filings by fixed rules.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta

from app.clients.sec_client import SecClient, filing_url
from app.services.financial_agent import Report

ANNUAL_FORMS = ("10-K", "20-F", "40-F")
INTERIM_FORMS = ("10-Q",)
YEAR = timedelta(days=365)
SLACK = timedelta(days=15)  # companies with 52-week years move by some days
# Older than this, the company no longer reports (delisted, or a foreign filer
# whose numbers are not in this data).
MAX_REPORT_AGE = timedelta(days=550)

# DART account -> the names US (us-gaap) and foreign (ifrs-full) filers use,
# best first. A year and the one before always come from the same name.
INCOME = {
    "매출액": (
        "Revenues", "RevenueFromContractWithCustomerExcludingAssessedTax",
        "RevenueFromContractWithCustomerIncludingAssessedTax", "SalesRevenueNet", "Revenue",
    ),
    "영업이익": ("OperatingIncomeLoss", "ProfitLossFromOperatingActivities"),
    "당기순이익": ("NetIncomeLoss", "ProfitLoss"),
}
BALANCE = {
    "자산총계": ("Assets",),
    "부채총계": ("Liabilities",),
    "자본총계": (
        "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest",
        "StockholdersEquity", "Equity",
    ),
    "유동자산": ("AssetsCurrent", "CurrentAssets"),
    "유동부채": ("LiabilitiesCurrent", "CurrentLiabilities"),
}
COLUMNS = ("thstrm_amount", "frmtrm_amount", "bfefrmtrm_amount")


@dataclass(frozen=True)
class _Value:
    start: date | None  # None: a balance on one day
    end: date
    amount: float
    form: str
    accession: str
    filed: str


def _near(a: date, b: date) -> bool:
    return abs(a - b) <= SLACK


class _Facts:
    """The numbers of one company in one currency."""

    def __init__(self, data: dict, currency: str):
        self.values: dict[str, list[_Value]] = {}
        for taxonomy in ("us-gaap", "ifrs-full"):
            for name, fact in (data.get("facts", {}).get(taxonomy) or {}).items():
                rows = (fact.get("units") or {}).get(currency)
                if rows:
                    # A later filing may correct an earlier one: newest first.
                    self.values.setdefault(name, []).extend(sorted((
                        _Value(
                            date.fromisoformat(row["start"]) if row.get("start") else None,
                            date.fromisoformat(row["end"]), float(row["val"]),
                            row["form"].removesuffix("/A"), row["accn"], row["filed"],
                        ) for row in rows
                    ), key=lambda value: value.filed, reverse=True))

    def balance(self, name: str, end: date) -> float | None:
        return next((
            v.amount for v in self.values.get(name, []) if v.start is None and v.end == end
        ), None)

    def income(self, name: str, start: date, end: date) -> float | None:
        return next((
            v.amount for v in self.values.get(name, [])
            if v.start is not None and _near(v.start, start) and _near(v.end, end)
        ), None)

    def balance_days(self, forms: tuple[str, ...]) -> dict[date, _Value]:
        """Last day of each period that a report of these kinds was about."""
        # One report shows several days; the newest one is its own.
        newest: dict[str, _Value] = {}
        for value in self.values.get("Assets", []):
            if value.form in forms and value.start is None:
                known = newest.get(value.accession)
                if known is None or value.end > known.end:
                    newest[value.accession] = value
        days: dict[date, _Value] = {}
        for value in sorted(newest.values(), key=lambda v: v.filed):
            days[value.end] = value
        return days


def _currency(data: dict) -> str | None:
    """The currency of the newest balance; dollars when there are several."""
    newest: dict[str, str] = {}
    for taxonomy in ("us-gaap", "ifrs-full"):
        units = ((data.get("facts", {}).get(taxonomy) or {}).get("Assets") or {}).get("units") or {}
        for unit, rows in units.items():
            if rows:
                newest[unit] = max(newest.get(unit, ""), max(row["end"] for row in rows))
    return max(newest, key=lambda unit: (newest[unit], unit == "USD"), default=None)


def _balances(facts: _Facts, ends: list[date]) -> dict[str, dict]:
    accounts = {}
    for account, names in BALANCE.items():
        for name in names:
            if facts.balance(name, ends[0]) is not None:
                accounts[account] = {
                    column: facts.balance(name, end) for column, end in zip(COLUMNS, ends)
                }
                break
    if "부채총계" not in accounts and {"자산총계", "자본총계"} <= accounts.keys():
        # Many companies leave out the total of their debts.
        assets, equity = accounts["자산총계"], accounts["자본총계"]
        accounts["부채총계"] = {
            column: assets[column] - equity[column]
            if assets[column] is not None and equity[column] is not None else None
            for column in assets
        }
    return accounts


def _incomes(facts: _Facts, start: date, end: date) -> dict[str, dict]:
    accounts = {}
    for account, names in INCOME.items():
        for name in names:
            if facts.income(name, start, end) is not None:
                accounts[account] = {
                    column: facts.income(name, start - YEAR * ago, end - YEAR * ago)
                    for ago, column in enumerate(COLUMNS)
                }
                break
    return accounts


def _basis(value: _Value, kind: str) -> str:
    name = "연간 보고서" if kind == "annual" else "분기 보고서"
    return f"{value.end.year}년 {value.end.month}월까지의 {name}"


def build_reports(data: dict, cik: int, today: date) -> tuple[Report, Report | None] | None:
    """(newest report, newest annual report), or None without recent numbers."""
    currency = _currency(data)
    if currency is None:
        return None
    facts = _Facts(data, currency)
    annuals, interims = facts.balance_days(ANNUAL_FORMS), facts.balance_days(INTERIM_FORMS)
    year_ends = sorted(annuals, reverse=True)

    def report(value: _Value, kind: str, start: date, ends: list[date]) -> Report | None:
        accounts = {**_balances(facts, ends), **_incomes(facts, start, value.end)}
        if "자본총계" not in accounts and "영업이익" not in accounts:
            return None
        return Report(
            value.end.year, kind, None, accounts, currency=currency,
            basis_text=_basis(value, kind), link=filing_url(cik, value.accession),
        )

    annual = None
    if year_ends:
        end = year_ends[0]
        annual = report(annuals[end], "annual", end - YEAR + timedelta(days=1), [end, *year_ends[1:3]])
    latest = annual
    interim_ends = [end for end in interims if not year_ends or end > year_ends[0]]
    if interim_ends:
        end = max(interim_ends)
        # Cumulative from the start of the year, like DART's 누적.
        starts = [
            value.start for names in INCOME.values() for name in names
            for value in facts.values.get(name, [])
            if value.start is not None and value.end == end and end - value.start < timedelta(days=300)
        ]
        latest = report(
            interims[end], "interim", min(starts, default=end), [end, *year_ends[:1]]
        ) or annual
        newest_end = end
    elif year_ends:
        newest_end = year_ends[0]
    else:
        return None
    if latest is None or today - newest_end > MAX_REPORT_AGE:
        return None
    return latest, annual


# ---- filings: fixed rules -------------------------------------------------

@dataclass(frozen=True)
class FilingRisk:
    kind: str
    text: str
    title: str
    date: str  # YYYY-MM-DD
    url: str


RISK_DAYS = 365
# 8-K item -> (kind, text, days it counts). The SEC gives every kind of event a
# number, but none for its end, so each one simply runs out.
SERIOUS_ITEMS = {
    "1.03": ("insolvency", "파산이나 회생 절차에 들어갔다는 공시가 있어요", 365),
    "3.01": ("delisting", "상장 기준에 못 미치거나 상장을 옮긴다는 공시가 있어요", 180),
    "4.02": ("audit", "지난 재무제표를 믿으면 안 된다는 공시가 있어요", 180),
    "2.04": ("default", "빚을 앞당겨 갚아야 하는 일이 생겼다는 공시가 있어요", 180),
}
CAUTION_ITEMS = {
    "4.01": "회계감사를 맡은 곳이 바뀌었어요",
    "2.06": "가진 자산의 가치가 크게 줄었다고 알렸어요",
    "1.05": "중요한 해킹 사고가 있었다고 알렸어요",
}
CAUTION_DAYS = 30


def find_filing_risks(
        filings: list[dict], cik: int, today: date
) -> tuple[list[FilingRisk], list[FilingRisk]] | None:
    """(serious, cautions); None when the filings cannot tell.

    Foreign companies file 6-K, which has no item numbers.
    """
    if not any(row["form"].startswith("8-K") for row in filings):
        return None
    serious: dict[str, FilingRisk] = {}
    cautions: dict[str, FilingRisk] = {}
    for row in filings:  # newest first
        age = (today - date.fromisoformat(row["filingDate"])).days

        def risk(kind: str, text: str, title: str) -> FilingRisk:
            return FilingRisk(
                kind, text, title, row["filingDate"], filing_url(cik, row["accessionNumber"])
            )

        if row["form"].startswith("8-K"):
            for item in (row["items"] or "").split(","):
                item = item.strip()
                if item in SERIOUS_ITEMS:
                    kind, text, days = SERIOUS_ITEMS[item]
                    if age <= days:
                        serious.setdefault(item, risk(kind, text, f"8-K {item}"))
                elif item in CAUTION_ITEMS and age <= CAUTION_DAYS:
                    cautions.setdefault(item, risk("caution", CAUTION_ITEMS[item], f"8-K {item}"))
        elif row["form"] in ("NT 10-K", "NT 10-Q") and age <= CAUTION_DAYS:
            cautions.setdefault("NT", risk(
                "caution", "정기 보고서를 제때 내지 못한다고 알렸어요", row["form"]
            ))
    return list(serious.values()), list(cautions.values())


class UsReports:

    def __init__(self, sec_client: SecClient):
        self.sec = sec_client
        # The download is several MB, and the stock page and the agent both ask.
        self._loaded: dict[str, tuple[date, tuple[Report, Report | None] | None]] = {}

    def load(self, symbol: str, today: date) -> tuple[Report, Report | None] | None:
        """None without an SEC contact, for ETFs, and without recent reports."""
        if not self.sec.enabled:
            return None
        day, reports = self._loaded.get(symbol, (None, None))
        if day != today:
            cik = self.sec.cik(symbol)
            data = self.sec.company_facts(cik) if cik is not None else None
            reports = build_reports(data, cik, today) if data else None
            self._loaded[symbol] = (today, reports)
        return reports

    def filing_risks(self, symbol: str, today: date) -> tuple[list[FilingRisk], list[FilingRisk]] | None:
        if not self.sec.enabled:
            return None
        cik = self.sec.cik(symbol)
        if cik is None:
            return None
        since = (today - timedelta(days=RISK_DAYS)).isoformat()
        return find_filing_risks(self.sec.filings(cik, since), cik, today)
