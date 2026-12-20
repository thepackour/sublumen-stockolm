from fastapi import APIRouter, Query, Depends
from app.core.security import get_current_user

from app.container import container
from app.services.stock_query_service import StockQueryService

# Used by the Expo app only: login required.
router = APIRouter(
    prefix="/api/v1/stocks",
    tags=["Stock"],
    dependencies=[Depends(get_current_user)],
)

def get_stock_query_service():
    return container.stock_query_service

@router.get("")
def search_stock(
    query: str | None = Query(default=None),
    limit: int = 10,
    service: StockQueryService = Depends(get_stock_query_service),
):
    return service.search_stock(query, limit)


@router.get("/{symbol}/price")
def get_stock_price(
        symbol: str,
        service: StockQueryService = Depends(get_stock_query_service),
):
    return service.get_stock_price_for_agent(symbol)


@router.get("/{symbol}/overview")
def get_stock_overview(symbol: str):
    """Chart, key financials and news for the app's stock page (no LLM)."""
    return container.stock_overview_service.overview(symbol)


@router.get("/{symbol}/candles")
def get_stock_candles(symbol: str, interval: str = Query(default="day", pattern="^(day|week|month)$")):
    """Daily, weekly or monthly candles with moving averages, Bollinger bands and RSI."""
    return container.stock_overview_service.candles(symbol, interval)


@router.get("/{symbol}/history")
@router.get("/{symbol}/prices", include_in_schema=False)
def get_stock_prices(
        symbol: str,
        start_date: str | None = Query(default=None),
        end_date: str | None = Query(default=None),
        service: StockQueryService = Depends(get_stock_query_service),
):
    return service.get_stock_history(symbol, start_date, end_date)


@router.get("/{symbol}")
def get_stock(
        symbol: str,
        service: StockQueryService = Depends(get_stock_query_service),
):
    return service.get_stock(symbol)
