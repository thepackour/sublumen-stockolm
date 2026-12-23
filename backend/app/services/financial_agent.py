"""Financial agent: is the company healthy, judging by its DART reports?

The verdict comes from fixed rules, not an LLM: the inputs are numbers, the
same report always gives the same answer, and the rules can later be checked
against past reports. The explanation is written for a beginner.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.error_code import ErrorCode
from app.core.exceptions import ProjectException
from app.core.logger import logger
from app.schemas.trading import Position, StrategyConfig
from app.services import agent_reports
from app.services.agent_reports import MAX_REASONS, Opinion

AGENT = "financial"
KRX_SYMBOL = re.compile(r"^\d[0-9A-Z]{5}$")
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


@dataclass(frozen=True)
class Report:
    year: int
    kind: str
    receipt_no: str | None
    accounts: dict[str, dict]  # account name -> DART row

    @property
    def basis(self) -> str:
        return f"{self.year}년 {PERIODS[self.kind][1]}"

    @property
    def url(self) -> str | None:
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


def _amount(value) -> float | None:
    text = str(value if value is not None else "").replace(",", "").strip()
    try:
        return float(text)
    except ValueError:
        return None


def _won(value: float) -> str:
    sign, value = ("-" if value < 0 else ""), abs(value)
    if value >= 1e12:
        return f"{sign}{value / 1e12:,.1f}조 원"
    return f"{sign}{value / 1e8:,.0f}억 원"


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
            findings.append(Finding(-2, f"본업이 흑자에서 적자({_won(profit)})로 돌아섰어요"))
        else:
            findings.append(Finding(-2, f"본업에서 적자({_won(profit)})가 나고 있어요"))
    elif profit is not None and profit_before is not None and profit_before < 0:
        findings.append(Finding(1, f"본업이 적자에서 흑자({_won(profit)})로 돌아섰어요"))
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

    if equity is not None and equity <= 0:
        findings.append(Finding(-4, "빚이 가진 재산보다 많아요 (완전 자본잠식)", critical=True))
    elif equity is not None and capital and equity < capital:
        findings.append(Finding(-3, "쌓인 적자로 처음 모은 자본금까지 줄었어요 (자본잠식)", critical=True))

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
    }
    return findings, data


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
    parts.append(f"{latest.basis} 기준이고, 참고용 의견이에요.")
    return Opinion(
        verdict=verdict,
        confidence=round(confidence, 2),
        explanation=" ".join(parts),
        basis=latest.basis,
        reasons=[{"text": finding.text, "url": latest.url} for finding in shown],
        data=data,
    )


class FinancialAgent:

    def __init__(self, financial_statement_service, today=None):
        self.statements = financial_statement_service
        self.today = today or date.today

    def _load(self, symbol: str, year: int, kind: str) -> Report | None:
        result = self.statements.get_key_financial_accounts(symbol, year, kind)
        return parse_report(year, kind, result.get("items") or [])

    def assess(self, symbol: str) -> Opinion | None:
        """Judge the newest filed report. None when DART has none (ETF, US stock)."""
        if not KRX_SYMBOL.match(symbol):
            return None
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
        return judge(latest, annual) if latest else None

    @staticmethod
    def watched_symbols(db: Session) -> list[str]:
        """Stocks in an enabled strategy, plus those held in the account."""
        symbols = {
            symbol.strip().upper()
            for config in db.scalars(select(StrategyConfig).where(
                StrategyConfig.enabled.is_(True), StrategyConfig.deleted_at.is_(None)
            ))
            for symbol in config.symbols
        }
        symbols.update(db.scalars(select(Position.symbol).where(Position.quantity > 0)))
        return sorted(symbols)

    def run(self, db: Session) -> str:
        """Check every watched stock and return a short public result."""
        checked = caution = missing = failed = 0
        last_error: Exception | None = None
        for symbol in self.watched_symbols(db):
            try:
                opinion = self.assess(symbol)
            except Exception as exc:
                logger.exception("재무 점검 실패: %s", symbol)
                failed, last_error = failed + 1, exc
                continue
            if opinion is None:
                missing += 1
                continue
            agent_reports.save(db, AGENT, symbol, opinion)
            checked += 1
            caution += opinion.verdict == "NEGATIVE"
        if last_error is not None and not checked:
            raise last_error  # e.g. a wrong DART key: show the run as failed
        parts = [f"{checked}종목 점검"]
        if caution:
            parts.append(f"주의 {caution}")
        if missing:
            parts.append(f"자료 없음 {missing}")
        if failed:
            parts.append(f"실패 {failed}")
        return " · ".join(parts)
