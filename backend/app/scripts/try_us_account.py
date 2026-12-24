"""Check what the paper account and the data sources can do for US stocks.

It only reads: no order is sent and nothing is stored, except a new broker token
when the old one has expired. The account number is never printed. Run in the
worker container:

    python -m app.scripts.try_us_account
"""
from collections.abc import Callable
from datetime import date, timedelta

from app.clients.fdr_client import FdrClient
from app.clients.kis_client import KisClient
from app.container import build_kis_client

# One stock per exchange: (symbol, code for orders, code for quotes)
SAMPLES = (("AAPL", "NASD", "NAS"), ("KO", "NYSE", "NYS"), ("SPY", "AMEX", "AMS"))


def _first(value) -> dict:
    """KIS answers with an object, a list or an empty list."""
    if isinstance(value, list):
        value = value[0] if value else {}
    return value if isinstance(value, dict) else {}


def _pick(row: dict, *names: str) -> str:
    return ", ".join(f"{name}={row.get(name) or '(빈 값)'}" for name in names)


def broker_checks(kis: KisClient, today: date) -> list[tuple[str, Callable[[], str]]]:
    account = {"CANO": kis.cano, "ACNT_PRDT_CD": kis.product_code}
    trading, quotes = "/uapi/overseas-stock/v1/trading", "/uapi/overseas-price/v1/quotations"

    def price(symbol: str, exchange: str) -> str:
        body = kis._call("GET", f"{quotes}/price", "HHDFS00000300", {
            "AUTH": "", "EXCD": exchange, "SYMB": symbol,
        })
        return _pick(_first(body.get("output")), "last", "base", "tvol", "ordy")

    def daily(symbol: str, exchange: str) -> str:
        body = kis._call("GET", f"{quotes}/dailyprice", "HHDFS76240000", {
            "AUTH": "", "EXCD": exchange, "SYMB": symbol, "GUBN": "0", "BYMD": "", "MODP": "1",
        })
        rows = body.get("output2") or []
        return f"{len(rows)}일치, 최근 {_pick(_first(rows), 'xymd', 'open', 'clos')}"

    def buying_power(symbol: str, exchange: str) -> str:
        body = kis._call("GET", f"{trading}/inquire-psamount", "VTTS3007R", {
            **account, "OVRS_EXCG_CD": exchange, "OVRS_ORD_UNPR": "100", "ITEM_CD": symbol,
        })
        return _pick(
            _first(body.get("output")),
            "tr_crcy_cd", "ord_psbl_frcr_amt", "ovrs_ord_psbl_amt", "max_ord_psbl_qty", "exrt",
        )

    def balance() -> str:
        body = kis._call("GET", f"{trading}/inquire-balance", "VTTS3012R", {
            **account, "OVRS_EXCG_CD": "NASD", "TR_CRCY_CD": "USD",
            "CTX_AREA_FK200": "", "CTX_AREA_NK200": "",
        })
        return f"미국 보유 {len(body.get('output1') or [])}종목"

    def present_balance() -> str:
        body = kis._call("GET", f"{trading}/inquire-present-balance", "VTRP6504R", {
            **account, "WCRC_FRCR_DVSN_CD": "02", "NATN_CD": "840",
            "TR_MKET_CD": "00", "INQR_DVSN_CD": "00",
        })
        return _pick(
            _first(body.get("output2")), "crcy_cd", "frcr_dncl_amt_2", "frst_bltn_exrt"
        ) + " / " + _pick(_first(body.get("output3")), "tot_asst_amt", "wdrw_psbl_tot_amt")

    def orders() -> str:
        # The paper account only accepts "everything" for the filters.
        body = kis._call("GET", f"{trading}/inquire-ccnl", "VTTS3035R", {
            **account, "PDNO": "", "ORD_STRT_DT": f"{today - timedelta(days=7):%Y%m%d}",
            "ORD_END_DT": f"{today:%Y%m%d}", "SLL_BUY_DVSN": "00", "CCLD_NCCS_DVSN": "00",
            "OVRS_EXCG_CD": "", "SORT_SQN": "DS", "ORD_DT": "", "ORD_GNO_BRNO": "", "ODNO": "",
            "CTX_AREA_NK200": "", "CTX_AREA_FK200": "",
        })
        return f"최근 7일 주문 {len(body.get('output') or [])}건"

    checks: list[tuple[str, Callable[[], str]]] = []
    for symbol, order_code, quote_code in SAMPLES:
        checks += [
            (f"현재가 {symbol}", lambda s=symbol, q=quote_code: price(s, q)),
            (f"살 수 있는 금액 {symbol}", lambda s=symbol, o=order_code: buying_power(s, o)),
        ]
    return [
        *checks, ("일봉 AAPL", lambda: daily("AAPL", "NAS")), ("미국 주식 잔고", balance),
        ("달러 예수금과 총자산", present_balance), ("체결 내역", orders),
    ]


def data_checks(fdr: FdrClient, today: date) -> list[tuple[str, Callable[[], str]]]:
    start = (today - timedelta(days=400)).isoformat()

    def prices(symbol: str) -> str:
        close = fdr.get_stock_price(symbol, start)["Close"].dropna()
        return f"{len(close)}일치, 최근 {close.index[-1].date()} {close.iloc[-1]:,.2f}"

    def exchange_rate() -> str:
        close = fdr.get_exchange_rate("USD", "KRW", (today - timedelta(days=10)).isoformat())["Close"]
        close = close.dropna()
        return f"{close.index[-1].date()} {close.iloc[-1]:,.1f}원"

    return [
        *((f"시세 {name}", lambda s=symbol: prices(s)) for symbol, name in (
            ("AAPL", "AAPL"), ("KO", "KO"), ("US500", "S&P 500"),
        )),
        ("달러 환율", exchange_rate),
    ]


def run_checks(checks: list[tuple[str, Callable[[], str]]]) -> int:
    """Print one line per check; one failure never stops the rest."""
    failed = 0
    for name, check in checks:
        try:
            print(f"[성공] {name}: {check()}")
        except Exception as exc:
            failed += 1
            print(f"[실패] {name}: {exc}")
    return failed


def main():
    today = date.today()
    failed = 0
    kis = build_kis_client()
    if kis is None:
        failed += 1
        print("[실패] KIS 키가 없습니다. worker 컨테이너에서 실행해 주세요.")
    else:
        failed += run_checks(broker_checks(kis, today))
    failed += run_checks(data_checks(FdrClient(), today))
    print(f"\n끝났습니다. 실패 {failed}건. 주문은 보내지 않았습니다.")


if __name__ == "__main__":
    main()
