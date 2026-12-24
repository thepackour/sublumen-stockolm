"""Stock overview for the app's analysis tab: chart, key financials and news.

Plain data only, no LLM. The deep analysis reuses the same data as its input.
"""
from __future__ import annotations

import html
import re
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from datetime import date, datetime, timedelta

import pandas as pd

from app.core.error_code import ErrorCode
from app.core.exceptions import ProjectException
from app.core.logger import logger
from app.technical_analysis.indicators import (
    bollinger_bands,
    relative_strength_index,
    simple_moving_average,
)

# DART account names shown in the app, in display order.
KEY_ACCOUNTS = ("매출액", "영업이익", "당기순이익", "자산총계", "부채총계", "자본총계")

_TAG = re.compile(r"<[^>]+>")

# interval -> (pandas resample rule or None, calendar days of history to load, candles returned)
INTERVALS = {
    "day": (None, 400, 120),
    "week": ("W-FRI", 365 * 4, 104),
    "month": ("ME", 365 * 12, 72),
}
MA_WINDOWS = (5, 20, 60)


def _num(value) -> float | None:
    return None if pd.isna(value) else round(float(value), 4)


def _amount(value) -> float | None:
    if value is None:
        return None
    text = str(value).replace(",", "").strip()
    if not text or text == "-":
        return None
    try:
        return float(text)
    except ValueError:
        return None


def _clean(text: str | None) -> str:
    return html.unescape(_TAG.sub("", text or "")).strip()


class StockOverviewService:

    def __init__(
            self,
            stock_search_service,
            fdr_client,
            financial_statement_service,
            news_repository,
            news_client,
            chart_days: int = 180,
            part_timeout: float = 12.0,
            us_reports=None,
    ):
        self.us_reports = us_reports
        self.stock_search_service = stock_search_service
        self.fdr_client = fdr_client
        self.financial_statement_service = financial_statement_service
        self.news_repository = news_repository
        self.news_client = news_client
        self.chart_days = chart_days
        self.part_timeout = part_timeout
        self._pool = ThreadPoolExecutor(max_workers=6, thread_name_prefix="overview")

    def overview(self, symbol: str) -> dict:
        """Prices, financials and news, loaded side by side.

        A part that takes longer than ``part_timeout`` seconds is left empty
        (it keeps running in the background, so the next request is faster)
        instead of holding up the whole page.
        """
        stock = self.stock_search_service.find_by_symbol(symbol)
        jobs = {
            "prices": self._pool.submit(self.prices, stock.symbol),
            "financials": self._pool.submit(
                self.financials if stock.is_domestic else self.us_financials, stock.symbol
            ),
            "news": self._pool.submit(self.news, stock.symbol, stock.name),
        }
        fallback = {"prices": {"latest": None, "chart": []}, "financials": None, "news": []}
        results = {}
        for name, job in jobs.items():
            try:
                results[name] = job.result(timeout=self.part_timeout)
            except FutureTimeout:
                logger.warning("overview %s for %s took over %ss", name, stock.symbol, self.part_timeout)
                results[name] = fallback[name]
            except Exception:
                logger.exception("overview %s for %s failed", name, stock.symbol)
                results[name] = fallback[name]
        return {
            "symbol": stock.symbol,
            "name": stock.name,
            "market": stock.market,
            "is_domestic": stock.is_domestic,
            "currency": stock.currency,
            **results["prices"],
            "financials": results["financials"],
            "news": results["news"],
        }

    # ---- chart -----------------------------------------------------------

    def prices(self, symbol: str) -> dict:
        start = (datetime.now() - timedelta(days=self.chart_days)).strftime("%Y-%m-%d")
        try:
            frame = self.fdr_client.get_stock_price(symbol, start)
        except Exception:
            logger.warning("chart prices not loaded: %s", symbol, exc_info=True)
            return {"latest": None, "chart": []}
        frame = frame.dropna(subset=["Close"]) if "Close" in frame else frame.iloc[0:0]
        chart = [
            {"date": index.date().isoformat(), "close": float(row["Close"])}
            for index, row in frame.iterrows()
        ]
        latest = None
        if chart:
            close = chart[-1]["close"]
            previous = chart[-2]["close"] if len(chart) >= 2 else None
            change = ((close - previous) / previous * 100) if previous else 0.0
            closes = [point["close"] for point in chart]
            latest = {
                "date": chart[-1]["date"],
                "close": close,
                "change": round(change, 2),
                "period_change": round((close - closes[0]) / closes[0] * 100, 2) if closes[0] else None,
                "period_high": max(closes),
                "period_low": min(closes),
            }
        return {"latest": latest, "chart": chart}

    def candles(self, symbol: str, interval: str = "day") -> dict:
        """OHLCV candles with indicators for the app's chart.

        Indicators are computed on the whole loaded history, then the last
        candles are returned, so the first visible values are not blank.
        """
        if interval not in INTERVALS:
            raise ProjectException(ErrorCode.STOCK400_1)
        rule, history_days, count = INTERVALS[interval]
        start = (datetime.now() - timedelta(days=history_days)).strftime("%Y-%m-%d")
        try:
            frame = self.fdr_client.get_stock_price(symbol, start)
        except Exception as exc:
            raise ProjectException(ErrorCode.STOCK404_1) from exc
        if frame is None or frame.empty or "Close" not in frame:
            raise ProjectException(ErrorCode.STOCK404_1)

        frame = frame.dropna(subset=["Close"]).copy()
        for column in ("Open", "High", "Low"):
            if column not in frame:
                frame[column] = frame["Close"]
            # Trading-halt days come with 0 or blank prices; draw them flat.
            frame[column] = frame[column].where(frame[column] > 0, frame["Close"])
        if "Volume" not in frame:
            frame["Volume"] = 0
        frame = frame[["Open", "High", "Low", "Close", "Volume"]]
        if rule:
            frame = frame.resample(rule).agg(
                {"Open": "first", "High": "max", "Low": "min", "Close": "last", "Volume": "sum"}
            ).dropna(subset=["Close"])

        close = frame["Close"]
        for window in MA_WINDOWS:
            frame[f"ma{window}"] = simple_moving_average(close, window)
        _, frame["bb_upper"], frame["bb_lower"] = bollinger_bands(close)
        frame["rsi"] = relative_strength_index(close)

        rows = []
        for index, row in frame.tail(count).iterrows():
            rows.append({
                "date": index.date().isoformat(),
                "open": _num(row["Open"]),
                "high": _num(row["High"]),
                "low": _num(row["Low"]),
                "close": _num(row["Close"]),
                "volume": int(row["Volume"]) if not pd.isna(row["Volume"]) else 0,
                **{f"ma{w}": _num(row[f"ma{w}"]) for w in MA_WINDOWS},
                "bb_upper": _num(row["bb_upper"]),
                "bb_lower": _num(row["bb_lower"]),
                "rsi": _num(row["rsi"]),
            })
        return {"symbol": symbol, "interval": interval, "candles": rows}

    # ---- financials ------------------------------------------------------

    def financials(self, symbol: str) -> dict | None:
        """Key accounts from the latest annual report in OpenDART."""
        this_year = date.today().year
        for year in (this_year - 1, this_year - 2):
            try:
                report = self.financial_statement_service.get_key_financial_accounts(
                    symbol, year, "annual"
                )
            except Exception:
                logger.info("no DART report for %s %d", symbol, year, exc_info=True)
                continue
            parsed = self._parse_accounts(report.get("items") or [])
            if parsed:
                return {"business_year": year, **parsed}
        return None

    def us_financials(self, symbol: str) -> dict | None:
        """Key accounts from the latest annual report at the SEC."""
        reports = self.us_reports.load(symbol, date.today()) if self.us_reports else None
        annual = reports[1] if reports else None
        if annual is None:
            return None
        accounts = [
            {
                "name": name,
                "current": annual.amount(name), "previous": annual.amount(name, "frmtrm_amount"),
            }
            for name in KEY_ACCOUNTS if annual.amount(name) is not None
        ]
        debt, equity = annual.amount("부채총계"), annual.amount("자본총계")
        return {
            "business_year": annual.year,
            "statement": "연결",
            "currency": annual.currency,
            "basis": annual.basis,
            "accounts": accounts,
            # Without equity of its own the ratio means nothing.
            "debt_ratio": round(debt / equity * 100, 1)
            if debt is not None and equity is not None and equity > 0 else None,
        }

    @staticmethod
    def _parse_accounts(items: list[dict]) -> dict | None:
        # Consolidated statements when the company files them, else separate.
        divisions = {item.get("fs_div") for item in items}
        division = "CFS" if "CFS" in divisions else "OFS"
        found: dict[str, dict] = {}
        for item in items:
            # DART also writes "당기순이익(손실)".
            name = (item.get("account_nm") or "").split("(")[0].strip()
            if item.get("fs_div", division) != division or name not in KEY_ACCOUNTS or name in found:
                continue
            found[name] = {
                "name": name,
                "current": _amount(item.get("thstrm_amount")),
                "previous": _amount(item.get("frmtrm_amount")),
            }
        if not found:
            return None
        accounts = [found[name] for name in KEY_ACCOUNTS if name in found]
        debt = found.get("부채총계", {}).get("current")
        equity = found.get("자본총계", {}).get("current")
        return {
            "statement": "연결" if division == "CFS" else "별도",
            "accounts": accounts,
            "debt_ratio": round(debt / equity * 100, 1) if debt is not None and equity else None,
        }

    # ---- news ------------------------------------------------------------

    def news(self, symbol: str, name: str, limit: int = 6) -> list[dict]:
        items: list[dict] = []
        try:
            for news in self.news_repository.find_latest_by_stock_ticker(symbol, 1, limit):
                items.append({
                    "title": _clean(news.title),
                    "summary": _clean(news.summary)[:200] or None,
                    "url": news.url,
                    "published_at": news.published_at.isoformat() if news.published_at else None,
                })
        except Exception:
            logger.warning("stored news not loaded: %s", symbol, exc_info=True)
        if items:
            return items
        try:
            for news in self.news_client.get_news_by_keyword(name, limit):
                items.append({
                    "title": _clean(news.get("title")),
                    "summary": _clean(news.get("description"))[:200] or None,
                    "url": news.get("originallink") or news.get("link"),
                    "published_at": news.get("pubDate"),
                })
        except Exception:
            logger.warning("live news not loaded: %s", name, exc_info=True)
        return items
