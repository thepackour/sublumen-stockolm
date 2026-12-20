"""Stock overview for the app's analysis tab: chart, key financials and news.

Plain data only, no LLM. The deep analysis reuses the same data as its input.
"""
from __future__ import annotations

import html
import re
from datetime import date, datetime, timedelta

from app.core.logger import logger

# DART account names shown in the app, in display order.
KEY_ACCOUNTS = ("매출액", "영업이익", "당기순이익", "자산총계", "부채총계", "자본총계")

_TAG = re.compile(r"<[^>]+>")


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
    ):
        self.stock_search_service = stock_search_service
        self.fdr_client = fdr_client
        self.financial_statement_service = financial_statement_service
        self.news_repository = news_repository
        self.news_client = news_client
        self.chart_days = chart_days

    def overview(self, symbol: str) -> dict:
        stock = self.stock_search_service.find_by_symbol(symbol)
        return {
            "symbol": stock.symbol,
            "name": stock.name,
            "market": stock.market,
            "is_domestic": stock.is_domestic,
            "currency": stock.currency,
            **self.prices(stock.symbol),
            "financials": self.financials(stock.symbol) if stock.is_domestic else None,
            "news": self.news(stock.symbol, stock.name),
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

    @staticmethod
    def _parse_accounts(items: list[dict]) -> dict | None:
        # Consolidated statements when the company files them, else separate.
        divisions = {item.get("fs_div") for item in items}
        division = "CFS" if "CFS" in divisions else "OFS"
        found: dict[str, dict] = {}
        for item in items:
            name = (item.get("account_nm") or "").strip()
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
