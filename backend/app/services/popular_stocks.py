"""Popular stocks: picked every trading day and analysed with the user's own.

Two rankings are used: the trading value (거래대금) of the day, and the 20 stocks
people looked up most in 한국투자증권's program. Stocks in both come first.
"""
from __future__ import annotations

import re
from datetime import date, timedelta
from typing import Callable

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.clients.krx_client import KrxClient, ListedStock
from app.core.logger import logger
from app.schemas.trading import PopularStock

SOURCE_LABEL = {"amount": "거래대금 상위", "views": "조회 상위"}
MAX_PICKS = 10  # a day
AMOUNT_RANKS = 30  # how far down the trading value ranking a stock counts
KEEP_DAYS = 5  # a picked stock stays analysed for this many picking days
MAX_ACTIVE = 20  # popular stocks analysed at a time, newest picks first
# Old picks are dropped even when no new ones could be made.
MAX_AGE = timedelta(days=14)
# 관리종목 and 투자주의환기종목 are marked by the exchange as being in trouble.
EXCLUDED_DEPARTMENT = re.compile("관리종목|투자주의환기|SPAC")
SPAC_NAME = re.compile(r"스팩(\d+호)?$")


def is_eligible(stock: ListedStock) -> bool:
    """An ordinary share that can be traded. ETFs are not in the listing at all."""
    return (
        stock.symbol.endswith("0")  # preferred shares end in another character
        and stock.market != "KONEX"
        and stock.open > 0  # 0: no trading today, e.g. halted
        and not EXCLUDED_DEPARTMENT.search(stock.department)
        and not SPAC_NAME.search(stock.name)
    )


def choose(stocks: list[ListedStock], views: list[str]) -> list[tuple[ListedStock, list[str]]]:
    """Up to MAX_PICKS stocks with the rankings they were in, most popular first."""
    eligible = {stock.symbol: stock for stock in stocks if is_eligible(stock)}
    ranks = {
        "amount": sorted(eligible, key=lambda s: -eligible[s].amount)[:AMOUNT_RANKS],
        "views": [symbol for symbol in dict.fromkeys(views) if symbol in eligible],
    }
    found: dict[str, dict[str, int]] = {}
    for source, symbols in ranks.items():
        for rank, symbol in enumerate(symbols):
            found.setdefault(symbol, {})[source] = rank
    # In both rankings first, then by the better rank, so the two take turns.
    ordered = sorted(found, key=lambda s: (-len(found[s]), min(found[s].values()), s))
    return [(eligible[symbol], list(found[symbol])) for symbol in ordered[:MAX_PICKS]]


def active(db: Session, today: date) -> list[PopularStock]:
    """The popular stocks to analyse now, newest picks first, each stock once."""
    days = db.scalars(
        select(PopularStock.pick_date).distinct()
        .where(PopularStock.pick_date <= today, PopularStock.pick_date >= today - MAX_AGE)
        .order_by(PopularStock.pick_date.desc()).limit(KEEP_DAYS)
    ).all()
    newest: dict[str, PopularStock] = {}
    for row in db.scalars(
        select(PopularStock).where(PopularStock.pick_date.in_(days))
        .order_by(PopularStock.pick_date.desc(), PopularStock.rank)
    ):
        newest.setdefault(row.symbol, row)
    return list(newest.values())[:MAX_ACTIVE]


def latest_picks(db: Session) -> list[PopularStock]:
    """The picks of the last picking day, in order."""
    last = select(PopularStock.pick_date).order_by(PopularStock.pick_date.desc()).limit(1)
    return list(db.scalars(
        select(PopularStock).where(PopularStock.pick_date == last.scalar_subquery())
        .order_by(PopularStock.rank)
    ))


def to_dict(row: PopularStock) -> dict:
    return {
        "symbol": row.symbol,
        "name": row.name,
        "rank": row.rank,
        "sources": [SOURCE_LABEL[source] for source in row.sources],
        "pick_date": row.pick_date,
        "basis_date": row.basis_date,
    }


class PopularStockService:

    def __init__(self, krx_client: KrxClient, ranking_client_factory: Callable[[], object | None]):
        self.krx = krx_client
        self.ranking_client_factory = ranking_client_factory

    def _views(self) -> list[str]:
        """The most looked up stocks, or [] when the broker does not tell."""
        try:
            client = self.ranking_client_factory()
            return client.top_viewed() if client is not None else []
        except Exception as exc:
            logger.warning("조회 상위 종목을 읽지 못해 거래대금만으로 고릅니다: %s", exc)
            return []

    def run(self, db: Session, today: date) -> list[PopularStock]:
        """Pick once a day; a second run returns the same picks."""
        query = select(PopularStock).where(PopularStock.pick_date == today).order_by(PopularStock.rank)
        rows = list(db.scalars(query))
        if rows:
            return rows
        basis_date, stocks = self.krx.listed_stocks(today)
        rows = [
            PopularStock(
                pick_date=today, basis_date=basis_date, symbol=stock.symbol, name=stock.name,
                rank=rank, sources=sources,
            )
            for rank, (stock, sources) in enumerate(choose(stocks, self._views()), start=1)
        ]
        db.add_all(rows)
        db.commit()
        logger.info(
            "인기 종목 (%s 기준): %s", basis_date,
            ", ".join(f"{row.name}({'+'.join(row.sources)})" for row in rows),
        )
        return rows
