"""Financial agent: is the company healthy, judging by its DART or SEC reports?

Fixed rules read the numbers and give a first verdict. An LLM then explains
what the numbers mean together and may move the verdict by one step, but never
away from "주의" when a rule found a critical problem. Written for a beginner.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Callable

from sqlalchemy.orm import Session

from app.core.error_code import ErrorCode
from app.core.exceptions import ProjectException
from app.schemas.trading import AgentReport
from app.services import agent_reports
from app.services.agent_interpreter import Fact, interpret
from app.services.agent_reports import KRX_SYMBOL, MAX_REASONS, US_SYMBOL, Opinion

AGENT = "financial"
VIEWER_URL = "https://dart.fss.or.kr/dsaf001/main.do?rcpNo={}"

# report type -> (month and day the period ends, name)
PERIODS = {
    "annual": ((12, 31), "사업보고서"),
    "q3": ((9, 30), "3분기 보고서"),
    "half": ((6, 30), "반기 보고서"),
    "q1": ((3, 31), "1분기 보고서"),
}

# Rule thresholds (percent, or percentage points for changes in debt ratio).
DEBT_JUMP_POINTS = 50
DEBT_JUMP_MIN_RATIO = 100
HIGH_DEBT_RATIO = 200
LOW_DEBT_RATIO = 100
LOW_CURRENT_RATIO = 100
PROFIT_DROP = -30
PROFIT_RISE = 10
REVENUE_DROP = -10
REVENUE_RISE = 5


ROLE = """너는 회사의 재무제표만 보는 재무 분석 전문가다. 주가나 뉴스는 다른 담당이 본다.
아래는 한 회사가 감독기관에 낸 보고서에서 뽑은 숫자와 특징이다.
- 이익이 한 번 좋아지거나 나빠진 것인지, 여러 해 이어진 흐름인지 구분한다.
- 매출과 이익이 다르게 움직이면 그 뜻을 설명한다.
- 이익이 늘어도 빚이 빠르게 늘었다면 함께 본다.
"""


@dataclass(frozen=True)
class Report:
    year: int
    kind: str
    receipt_no: str | None
    accounts: dict[str, dict]  # account name -> DART row
    currency: str = "KRW"
    # Set for reports that are not from DART.
    basis_text: str | None = None
    link: str | None = None

    @property
    def basis(self) -> str:
        return self.basis_text or f"{self.year}년 {PERIODS[self.kind][1]}"

    @property
    def url(self) -> str | None:
        if self.link:
            return self.link
        return VIEWER_URL.format(self.receipt_no) if self.receipt_no else None

    def amount(self, name: str, column: str = "thstrm_amount") -> float | None:
        return _amount(self.accounts.get(name, {}).get(column))

    def income(self, name: str) -> tuple[float | None, float | None]:
        """(this period, same period a year before), cumulative when reported."""
        now, before = self.amount(name, "thstrm_add_amount"), self.amount(name, "frmtrm_add_amount")
        if now is not None and before is not None:
            return now, before
        return self.amount(name), self.amount(name, "frmtrm_amount")


@dataclass(frozen=True)
class Finding:
    points: int
    text: str
    critical: bool = False
    kind: str | None = None  # set when the hub must not buy (자본잠식)


def _amount(value) -> float | None:
    text = str(value if value is not None else "").replace(",", "").strip()
    try:
        return float(text)
    except ValueError:
        return None


CURRENCY_LABEL = {"KRW": "원", "USD": "달러", "EUR": "유로", "JPY": "엔", "CNY": "위안"}


def _money(value: float, currency: str = "KRW") -> str:
    unit = CURRENCY_LABEL.get(currency, currency)
    sign, value = ("-" if value < 0 else ""), abs(value)
    if value >= 1e12:
        return f"{sign}{value / 1e12:,.1f}조 {unit}"
    if currency != "KRW" and value < 1e10:
        # 1억 dollars is a lot: keep the decimals.
        return f"{sign}{value / 1e8:,.2f}억 {unit}"
    return f"{sign}{value / 1e8:,.0f}억 {unit}"


def _growth(now: float | None, before: float | None) -> float | None:
    """Percent change; None when the earlier value is zero or a loss."""
    if now is None or before is None or before <= 0:
        return None
    return (now - before) / before * 100


def _ratio(part: float | None, whole: float | None) -> float | None:
    return part / whole * 100 if part is not None and whole is not None and whole > 0 else None


def report_periods(today: date) -> list[tuple[int, str]]:
    """Ended periods of this and last year, newest first, back to one annual report."""
    periods = [
        (year, kind)
        for year in (today.year, today.year - 1, today.year - 2)
        for kind in PERIODS
        if date(year, *PERIODS[kind][0]) < today
    ]
    # An annual report is out by the end of March at the latest, so two of them
    # are enough to reach one that exists.
    annuals = [period for period in periods if period[1] == "annual"][:2]
    return periods[: periods.index(annuals[-1]) + 1]


def parse_report(year: int, kind: str, items: list[dict]) -> Report | None:
    # Consolidated statements when the company files them, else separate.
    division = "CFS" if any(item.get("fs_div") == "CFS" for item in items) else "OFS"
    accounts: dict[str, dict] = {}
    receipt_no = None
    for item in items:
        if item.get("fs_div", division) != division:
            continue
        # DART also writes "영업이익(손실)".
        name = (item.get("account_nm") or "").split("(")[0].strip()
        accounts.setdefault(name, item)
        receipt_no = receipt_no or item.get("rcept_no")
    report = Report(year, kind, receipt_no, accounts)
    if report.amount("자본총계") is None and report.amount("영업이익") is None:
        return None
    return report


def find_problems_and_strengths(latest: Report, annual: Report | None) -> tuple[list[Finding], dict]:
    findings: list[Finding] = []
    equity, capital = latest.amount("자본총계"), latest.amount("자본금")
    debt = latest.amount("부채총계")
    revenue, revenue_before = latest.income("매출액")
    profit, profit_before = latest.income("영업이익")

    # Losses: full years first, then the current period.
    yearly = [
        annual.amount("영업이익", column) if annual else None
        for column in ("thstrm_amount", "frmtrm_amount", "bfefrmtrm_amount")
    ]
    loss_years = 0
    for value in yearly:
        if value is None or value >= 0:
            break
        loss_years += 1
    recovered = latest.kind != "annual" and profit is not None and profit > 0
    if loss_years >= 2 and not recovered:
        findings.append(Finding(-3, f"본업에서 {loss_years}년 연속 적자예요", critical=True))
    elif profit is not None and profit < 0:
        if profit_before is not None and profit_before >= 0:
            findings.append(Finding(-2, f"본업이 흑자에서 적자({_money(profit, latest.currency)})로 돌아섰어요"))
        else:
            findings.append(Finding(-2, f"본업에서 적자({_money(profit, latest.currency)})가 나고 있어요"))
    elif profit is not None and profit_before is not None and profit_before < 0:
        findings.append(Finding(1, f"본업이 적자에서 흑자({_money(profit, latest.currency)})로 돌아섰어요"))
    else:
        growth = _growth(profit, profit_before)
        if growth is not None and growth <= PROFIT_DROP:
            findings.append(Finding(-2, f"본업 이익이 1년 전보다 {-growth:.0f}% 줄었어요"))
        elif growth is not None and growth >= PROFIT_RISE:
            findings.append(Finding(2, f"본업 이익이 1년 전보다 {growth:.0f}% 늘었어요"))

    growth = _growth(revenue, revenue_before)
    if growth is not None and growth <= REVENUE_DROP:
        findings.append(Finding(-1, f"매출이 1년 전보다 {-growth:.0f}% 줄었어요"))
    elif growth is not None and growth >= REVENUE_RISE:
        findings.append(Finding(1, f"매출이 1년 전보다 {growth:.0f}% 늘었어요"))

    if equity is not None and equity <= 0 and latest.currency != "KRW" and profit is not None and profit > 0:
        # Buying back their own shares does this to many healthy US companies.
        findings.append(Finding(
            -1, "빚이 가진 재산보다 많아요. 돈을 벌면서 자기 회사 주식을 많이 사들인 회사도 이렇게 될 수 있어요"
        ))
    elif equity is not None and equity <= 0:
        findings.append(Finding(-4, "빚이 가진 재산보다 많아요 (완전 자본잠식)", critical=True, kind="capital"))
    elif equity is not None and capital and equity < capital:
        findings.append(Finding(-3, "쌓인 적자로 처음 모은 자본금까지 줄었어요 (자본잠식)", critical=True, kind="capital"))

    current_assets, current_debt = latest.amount("유동자산"), latest.amount("유동부채")
    debt_ratio = _ratio(debt, equity)
    debt_ratio_before = _ratio(
        latest.amount("부채총계", "frmtrm_amount"), latest.amount("자본총계", "frmtrm_amount")
    )
    current_ratio = _ratio(current_assets, current_debt)
    # Banks and insurers do not report current assets, and deposits count as
    # their debt, so debt ratios say nothing about them.
    is_financial_company = current_assets is None and current_debt is None
    if debt_ratio is not None and not is_financial_company:
        jump = debt_ratio - debt_ratio_before if debt_ratio_before is not None else 0
        if jump >= DEBT_JUMP_POINTS and debt_ratio >= DEBT_JUMP_MIN_RATIO:
            findings.append(Finding(
                -3,
                f"자기 돈 대비 빚이 {debt_ratio_before:.0f}%에서 {debt_ratio:.0f}%로 급히 늘었어요",
                critical=True,
            ))
        elif debt_ratio >= HIGH_DEBT_RATIO:
            findings.append(Finding(-2, f"빚이 자기 돈의 {debt_ratio:.0f}%로 많은 편이에요"))
        elif debt_ratio < LOW_DEBT_RATIO:
            findings.append(Finding(1, f"빚이 자기 돈의 {debt_ratio:.0f}%로 부담이 적어요"))
    if current_ratio is not None and current_ratio < LOW_CURRENT_RATIO:
        findings.append(Finding(-1, "1년 안에 갚을 빚이 1년 안에 쓸 수 있는 돈보다 많아요"))

    data = {
        "revenue": revenue, "revenue_before": revenue_before,
        "operating_profit": profit, "operating_profit_before": profit_before,
        "yearly_operating_profit": yearly,
        "debt_ratio": None if debt_ratio is None else round(debt_ratio, 1),
        "debt_ratio_before": None if debt_ratio_before is None else round(debt_ratio_before, 1),
        "current_ratio": None if current_ratio is None else round(current_ratio, 1),
        "financial_company": is_financial_company,
        "critical": any(finding.critical for finding in findings),
        "serious": [
            {"kind": finding.kind, "text": finding.text, "url": latest.url}
            for finding in findings if finding.kind
        ],
    }
    return findings, data


def list_facts(latest: Report, annual: Report | None) -> list[Fact]:
    """What the rules found, then the plain numbers behind it."""
    findings, data = find_problems_and_strengths(latest, annual)
    facts = [Fact(finding.text, finding.points, latest.url) for finding in findings]
    for name, key in (("매출", "revenue"), ("본업 이익(영업이익)", "operating_profit")):
        now, before = data[key], data[f"{key}_before"]
        if now is not None:
            compared = f", 1년 전 같은 기간에는 {_money(before, latest.currency)}" if before is not None else ""
            facts.append(Fact(f"{name}이 {_money(now, latest.currency)}{compared}이에요", url=latest.url))
    yearly = [
        f"{annual.year - ago}년 {_money(value, annual.currency)}"
        for ago, value in enumerate(data["yearly_operating_profit"]) if value is not None
    ]
    if len(yearly) > 1:
        facts.append(Fact(f"최근 {len(yearly)}년의 본업 이익은 {', '.join(reversed(yearly))}이에요", url=annual.url))
    if data["financial_company"]:
        facts.append(Fact("은행이나 보험 같은 금융회사로 보여서 빚의 비율은 따지지 않았어요"))
    elif data["debt_ratio"] is not None:
        before = data["debt_ratio_before"]
        compared = f"이고, 전에는 {before:.0f}%였어요" if before is not None else "예요"
        facts.append(Fact(
            f"빚이 자기 돈의 {data['debt_ratio']:.0f}%{compared}", url=latest.url
        ))
    if data["current_ratio"] is not None:
        facts.append(Fact(
            f"1년 안에 쓸 수 있는 돈이 1년 안에 갚을 빚의 {data['current_ratio']:.0f}%예요",
            url=latest.url,
        ))
    return facts


def judge(latest: Report, annual: Report | None) -> Opinion:
    findings, data = find_problems_and_strengths(latest, annual)
    score = sum(finding.points for finding in findings)
    if any(finding.critical for finding in findings) or score <= -2:
        verdict = "NEGATIVE"
        lead = "회사 체력에 조심할 점이 있어요."
    elif score >= 2 and not any(finding.points <= -2 for finding in findings):
        verdict = "POSITIVE"
        lead = "회사 체력이 좋은 편이에요."
    else:
        verdict = "NEUTRAL"
        lead = "회사 체력은 크게 좋지도 나쁘지도 않아요."

    # Strongest first; those that support the verdict before the others.
    direction = {"NEGATIVE": -1, "POSITIVE": 1, "NEUTRAL": 0}[verdict]
    findings.sort(key=lambda f: (f.points * direction <= 0, -abs(f.points)))
    shown = findings[:MAX_REASONS]
    known = sum(
        data[key] is not None for key in ("operating_profit", "debt_ratio", "current_ratio", "revenue")
    )
    # A rough strength of the rule score, not a probability. Less with gaps in the data.
    confidence = min(0.9, 0.5 + 0.1 * abs(score)) * (0.6 + 0.1 * known)
    parts = [lead]
    if shown:
        parts.append(". ".join(finding.text for finding in shown) + ".")
    parts.append(_footer(latest))
    return Opinion(
        verdict=verdict,
        confidence=round(confidence, 2),
        explanation=" ".join(parts),
        basis=latest.basis,
        reasons=[{"text": finding.text, "url": latest.url} for finding in shown],
        data=data,
    )


def _footer(latest: Report) -> str:
    return f"{latest.basis} 기준이고, 참고용 의견이에요."


class FinancialAgent:

    def __init__(
            self, financial_statement_service, today=None,
            llm_factory: Callable[[], object] | None = None, us_reports=None,
    ):
        self.llm_factory = llm_factory
        self.us_reports = us_reports
        self.statements = financial_statement_service
        self.today = today or date.today

    def _load(self, symbol: str, year: int, kind: str) -> Report | None:
        result = self.statements.get_key_financial_accounts(symbol, year, kind)
        return parse_report(year, kind, result.get("items") or [])

    def assess(self, symbol: str, previous: AgentReport | None = None) -> Opinion | None:
        """Judge the newest filed report. None when there is none (e.g. an ETF)."""
        if US_SYMBOL.match(symbol):
            reports = self.us_reports.load(symbol, self.today()) if self.us_reports else None
        elif KRX_SYMBOL.match(symbol):
            reports = self._dart_reports(symbol)
        else:
            reports = None
        if reports is None:
            return None
        latest, annual = reports
        opinion, facts = judge(latest, annual), list_facts(latest, annual)
        opinion.data["facts"] = [fact.text for fact in facts]
        if self.llm_factory is None:
            return opinion
        return interpret(
            self.llm_factory, ROLE, facts, opinion, _footer(latest),
            previous, locked=opinion.data["critical"],
        )

    def _dart_reports(self, symbol: str) -> tuple[Report, Report | None] | None:
        latest = annual = None
        try:
            for year, kind in report_periods(self.today()):
                if latest is not None and kind != "annual":
                    continue
                report = self._load(symbol, year, kind)
                if report is None:
                    continue
                latest = latest or report
                if kind == "annual":
                    annual = report
                    break
        except ProjectException as exc:
            if exc.code == ErrorCode.FS404_1.code:  # not a company DART knows
                return None
            raise
        return None if latest is None else (latest, annual)

    def run(self, db: Session) -> str:
        """Check every watched stock and return a short public result."""
        return agent_reports.run_watched(db, AGENT, self.assess)
