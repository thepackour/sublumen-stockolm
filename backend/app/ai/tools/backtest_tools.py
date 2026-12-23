from __future__ import annotations

from langchain_core.tools import StructuredTool

from app.schemas.backtest import BacktestCreateRequest
from app.services.backtest_service import BacktestService
from app.services.stock_search_service import StockSearchService


class BacktestTool:
    """Tools owned by the future Portfolio or Risk Management Agent."""

    def __init__(
        self,
        service: BacktestService,
        stock_search_service: StockSearchService,
    ):
        self.service = service
        self.stock_search_service = stock_search_service

    def backtest_technical_strategy(
        self,
        stock: str,
        strategy: str = "sma_crossover",
        start_date: str | None = None,
        end_date: str | None = None,
        initial_capital: float = 1_000_000.0,
        parameters: dict[str, float] | None = None,
        max_weight: float = 1.0,
        stop_loss_atr: float | None = None,
    ) -> dict:
        """종목과 기술적 전략의 과거 성과를 검증한다."""
        print("backtest_technical_strategy is used.")

        symbol = self.stock_search_service.find_symbol(stock)
        request = BacktestCreateRequest(
            symbol=symbol,
            strategy=strategy,
            start_date=start_date,
            end_date=end_date,
            initial_capital=initial_capital,
            parameters=parameters or {},
            max_weight=max_weight,
            stop_loss_atr=stop_loss_atr,
        )
        result = self.service.create_backtest(request)
        result.pop("equity_curve", None)
        return result

    def get_tools(self) -> list[StructuredTool]:
        return [
            StructuredTool.from_function(
                func=self.backtest_technical_strategy,
                name="backtest_technical_strategy",
                description=(
                    "기술적 전략의 수익률, 단순보유 대비 성과, 최대 낙폭, 샤프 지수, "
                    "거래 횟수와 승률을 검증한다. max_weight는 한 종목에 쓸 총자산 비중"
                    "(1.0이면 전액, 0.2면 20%), stop_loss_atr는 매수가에서 평균 변동폭(ATR)의 "
                    "몇 배만큼 떨어지면 손절할지이며 비우면 손절하지 않는다."
                ),
            )
        ]
