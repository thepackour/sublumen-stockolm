"""한국투자증권 (KIS) Open API clients. Only the worker process creates them.

``KisClient`` trades on the paper account. Stage 2 refuses anything but the
paper (모의투자) server, so a wrong setting can never touch real money.
``KisRankingClient`` may use a live key, so it knows no account and no orders.

Reference: github.com/koreainvestment/open-trading-api (examples_llm).
"""
from __future__ import annotations

import re
import threading
import time
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Callable

import httpx

from app.core.logger import logger

# Paper (모의) TR ids. Real-account ids start with T instead of V.
TR_BUY = "VTTC0012U"
TR_SELL = "VTTC0011U"
TR_BALANCE = "VTTC8434R"
TR_DAILY_FILLS = "VTTC0081R"  # orders and fills within the last 3 months
TR_PRICE = "FHKST01010100"
TR_TOP_VIEWED = "HHMCM000100C0"

# Responses that mean the token is no longer accepted: issue a new one once.
_TOKEN_ERRORS = {"EGW00121", "EGW00123"}
# 초당 거래건수 초과 (gateway, and the paper ledger): retry after a pause.
_RATE_LIMITED = {"EGW00201", "EGW00215"}


class KisError(Exception):
    """The broker answered and refused the request."""

    def __init__(self, message: str, code: str | None = None):
        self.code = code
        super().__init__(f"[{code}] {message}" if code else message)


class KisUncertainError(Exception):
    """No usable answer (timeout, network). An order may or may not exist."""


@dataclass
class Holding:
    symbol: str
    name: str
    quantity: int
    average_price: float
    current_price: float
    value: float
    profit_loss: float


@dataclass
class Balance:
    cash: float
    settled_cash: float
    stock_value: float
    total_value: float
    profit_loss: float
    asset_change: float
    holdings: list[Holding]


@dataclass
class OrderResult:
    broker_order_id: str
    message: str


@dataclass
class DailyOrder:
    broker_order_id: str
    symbol: str
    side: str  # BUY / SELL
    quantity: int
    filled_quantity: int
    average_price: float
    remaining_quantity: int
    cancelled: bool


@dataclass
class StoredToken:
    access_token: str
    expires_at: datetime


def parse_account(account_no: str) -> tuple[str, str]:
    """'12345678-01' or '1234567801' -> ('12345678', '01')."""
    digits = re.sub(r"\D", "", account_no or "")
    if len(digits) == 8:
        return digits, "01"
    if len(digits) == 10:
        return digits[:8], digits[8:]
    raise ValueError("KIS_ACCOUNT_NO는 8자리 또는 10자리 계좌번호여야 합니다 (예: 50123456-01).")


def _num(value) -> float:
    try:
        return float(str(value).replace(",", "") or 0)
    except ValueError:
        return 0.0


class _KisSession:
    """Token, pacing and error handling shared by the clients."""

    def __init__(
        self,
        app_key: str,
        app_secret: str,
        base_url: str,
        load_token: Callable[[], StoredToken | None] = lambda: None,
        save_token: Callable[[StoredToken], None] = lambda token: None,
        http_client: httpx.Client | None = None,
        min_interval: float = 1.1,
        sleep: Callable[[float], None] = time.sleep,
    ):
        if not app_key or not app_secret:
            raise ValueError("KIS_APP_KEY와 KIS_APP_SECRET을 설정해 주세요.")
        self.app_key = app_key
        self.app_secret = app_secret
        self.base_url = base_url.rstrip("/")
        self.http = http_client or httpx.Client(timeout=10)
        self._load_token = load_token
        self._save_token = save_token
        self._token: StoredToken | None = None
        self._min_interval = min_interval
        self._sleep = sleep
        self._last_call = 0.0
        self._lock = threading.Lock()

    # ---- auth ---------------------------------------------------------------

    def _access_token(self, force_new: bool = False) -> str:
        now = datetime.now(timezone.utc)
        margin = timedelta(minutes=10)
        if not force_new:
            if self._token is None:
                self._token = self._load_token()
            if self._token is not None and self._token.expires_at - margin > now:
                return self._token.access_token
        response = self.http.post(
            f"{self.base_url}/oauth2/tokenP",
            json={
                "grant_type": "client_credentials",
                "appkey": self.app_key,
                "appsecret": self.app_secret,
            },
        )
        body = _json(response)
        token = body.get("access_token")
        if response.status_code != 200 or not token:
            raise KisError(
                body.get("error_description") or body.get("msg1") or "토큰 발급 실패",
                body.get("error_code") or body.get("msg_cd"),
            )
        expires_in = int(body.get("expires_in") or 86400)
        self._token = StoredToken(token, now + timedelta(seconds=expires_in))
        self._save_token(self._token)
        logger.info("KIS 접근 토큰을 새로 받았습니다.")
        return token

    # ---- transport ------------------------------------------------------------

    def _throttle(self):
        wait = self._min_interval - (time.monotonic() - self._last_call)
        if wait > 0:
            self._sleep(wait)
        self._last_call = time.monotonic()

    def _call(self, method: str, path: str, tr_id: str, params: dict) -> dict:
        with self._lock:
            renewed = False
            for attempt in range(4):
                self._throttle()
                headers = {
                    "content-type": "application/json; charset=utf-8",
                    "authorization": f"Bearer {self._access_token(force_new=renewed)}",
                    "appkey": self.app_key,
                    "appsecret": self.app_secret,
                    "tr_id": tr_id,
                    "custtype": "P",
                }
                url = f"{self.base_url}{path}"
                try:
                    if method == "POST":
                        response = self.http.post(url, headers=headers, json=params)
                    else:
                        response = self.http.get(url, headers=headers, params=params)
                except httpx.HTTPError as exc:
                    raise KisUncertainError(f"KIS 응답 없음: {exc}") from exc
                body = _json(response)
                code = body.get("msg_cd")
                if code in _TOKEN_ERRORS and not renewed:
                    renewed = True
                    continue
                if code in _RATE_LIMITED and attempt < 3:
                    # Refused before processing, so even an order is safe to retry.
                    self._sleep(1.5)
                    continue
                if response.status_code >= 500 and "rt_cd" not in body:
                    raise KisUncertainError(f"KIS 서버 오류 {response.status_code}")
                if body.get("rt_cd") != "0":
                    raise KisError(body.get("msg1") or f"HTTP {response.status_code}", code)
                return body
        raise KisError("여러 번 다시 시도했지만 거절되었습니다.", code)


class KisRankingClient(_KisSession):
    """Market rankings only."""

    def top_viewed(self) -> list[str]:
        """Codes of the 20 stocks looked up most in the broker's program, in order."""
        body = self._call(
            "GET", "/uapi/domestic-stock/v1/ranking/hts-top-view", TR_TOP_VIEWED, {}
        )
        codes = (str(row.get("mksc_shrn_iscd") or "").strip() for row in body.get("output1") or [])
        return [code for code in codes if code]


class KisClient(_KisSession):

    def __init__(self, app_key: str, app_secret: str, account_no: str, base_url: str, **options):
        if "openapivts" not in base_url:
            # Stage 2 runs on the paper account only (decided 2026-12-19).
            raise ValueError("2단계에서는 모의투자 서버(openapivts)만 사용할 수 있습니다.")
        super().__init__(app_key, app_secret, base_url, **options)
        self.cano, self.product_code = parse_account(account_no)

    def balance(self) -> Balance:
        body = self._call("GET", "/uapi/domestic-stock/v1/trading/inquire-balance", TR_BALANCE, {
            "CANO": self.cano,
            "ACNT_PRDT_CD": self.product_code,
            "AFHR_FLPR_YN": "N",
            "OFL_YN": "",
            "INQR_DVSN": "02",
            "UNPR_DVSN": "01",
            "FUND_STTL_ICLD_YN": "N",
            "FNCG_AMT_AUTO_RDPT_YN": "N",
            "PRCS_DVSN": "00",
            "CTX_AREA_FK100": "",
            "CTX_AREA_NK100": "",
        })
        summary = body.get("output2") or [{}]
        summary = summary[0] if isinstance(summary, list) else summary
        holdings = [
            Holding(
                symbol=row.get("pdno", ""),
                name=row.get("prdt_name", ""),
                quantity=int(_num(row.get("hldg_qty"))),
                average_price=_num(row.get("pchs_avg_pric")),
                current_price=_num(row.get("prpr")),
                value=_num(row.get("evlu_amt")),
                profit_loss=_num(row.get("evlu_pfls_amt")),
            )
            for row in body.get("output1") or []
            if int(_num(row.get("hldg_qty"))) > 0
        ]
        return Balance(
            cash=_num(summary.get("dnca_tot_amt")),
            settled_cash=_num(summary.get("prvs_rcdl_excc_amt")),
            stock_value=_num(summary.get("scts_evlu_amt")),
            total_value=_num(summary.get("tot_evlu_amt")),
            profit_loss=_num(summary.get("evlu_pfls_smtl_amt")),
            asset_change=_num(summary.get("asst_icdc_amt")),
            holdings=holdings,
        )

    def current_price(self, symbol: str) -> float:
        body = self._call("GET", "/uapi/domestic-stock/v1/quotations/inquire-price", TR_PRICE, {
            "FID_COND_MRKT_DIV_CODE": "J",
            "FID_INPUT_ISCD": symbol,
        })
        price = _num((body.get("output") or {}).get("stck_prpr"))
        if price <= 0:
            raise KisError(f"{symbol} 현재가를 받지 못했습니다.")
        return price

    def place_market_order(self, symbol: str, side: str, quantity: int) -> OrderResult:
        """Market order on KRX. Not retried: a lost answer raises KisUncertainError."""
        if side not in ("BUY", "SELL") or quantity <= 0:
            raise ValueError("잘못된 주문입니다.")
        body = self._call(
            "POST",
            "/uapi/domestic-stock/v1/trading/order-cash",
            TR_BUY if side == "BUY" else TR_SELL,
            {
                "CANO": self.cano,
                "ACNT_PRDT_CD": self.product_code,
                "PDNO": symbol,
                "ORD_DVSN": "01",  # 시장가
                "ORD_QTY": str(quantity),
                "ORD_UNPR": "0",
                "EXCG_ID_DVSN_CD": "KRX",
                "SLL_TYPE": "01" if side == "SELL" else "",
                "CNDT_PRIC": "",
            },
        )
        output = body.get("output") or {}
        order_id = output.get("ODNO") or output.get("odno")
        if not order_id:
            raise KisUncertainError("주문번호 없이 응답이 왔습니다.")
        return OrderResult(broker_order_id=str(order_id), message=body.get("msg1", ""))

    def daily_orders(self, day: date) -> list[DailyOrder]:
        stamp = day.strftime("%Y%m%d")
        body = self._call("GET", "/uapi/domestic-stock/v1/trading/inquire-daily-ccld", TR_DAILY_FILLS, {
            "CANO": self.cano,
            "ACNT_PRDT_CD": self.product_code,
            "INQR_STRT_DT": stamp,
            "INQR_END_DT": stamp,
            "SLL_BUY_DVSN_CD": "00",
            "INQR_DVSN": "00",
            "PDNO": "",
            "CCLD_DVSN": "00",
            "ORD_GNO_BRNO": "",
            "ODNO": "",
            "INQR_DVSN_3": "00",
            "INQR_DVSN_1": "",
            "CTX_AREA_FK100": "",
            "CTX_AREA_NK100": "",
            "EXCG_ID_DVSN_CD": "KRX",
        })
        orders = []
        for row in body.get("output1") or []:
            orders.append(DailyOrder(
                broker_order_id=str(row.get("odno", "")),
                symbol=row.get("pdno", ""),
                side="SELL" if row.get("sll_buy_dvsn_cd") == "01" else "BUY",
                quantity=int(_num(row.get("ord_qty"))),
                filled_quantity=int(_num(row.get("tot_ccld_qty"))),
                average_price=_num(row.get("avg_prvs")),
                remaining_quantity=int(_num(row.get("rmn_qty"))),
                cancelled=row.get("cncl_yn") == "Y",
            ))
        return orders


def _json(response: httpx.Response) -> dict:
    try:
        data = response.json()
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def same_order_id(a: str, b: str) -> bool:
    """KIS pads order numbers with zeros in some answers ("0000123" vs "123")."""
    return (a or "").lstrip("0") == (b or "").lstrip("0")
