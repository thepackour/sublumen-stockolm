"""Popular stocks: who is picked, and that agents and hub look at them too."""
import threading
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select

from app import container as container_module
from app.api.v1 import auth, hub
from app.clients.kis_client import KisClient, KisError, KisRankingClient
from app.clients.krx_client import KrxClient, ListedStock
from app.core.config import settings
from app.core.database import get_db
from app.core.handlers import register_exception_handlers
from app.schedulers import trading_scheduler
from app.schemas.corp_info import CorpInfo
from app.schemas.trading import (
    AgentRun,
    HubDecision,
    PopularStock,
    RiskLimit,
    StockAnalysis,
    StrategyConfig,
)
from app.schemas.user import User
from app.services import agent_reports, popular_stocks
from app.services.agent_reports import Opinion
from app.services.hub_agent import HubAgent
from app.services.popular_stocks import PopularStockService, choose
from tests.test_hub_agent import ScriptedLLM, answer, now, report, seed  # noqa: F401
from tests.test_orders import (  # noqa: F401 (fixtures)
    PAPER_URL, SIGNAL_DAY, KisServer, broker, clock, login, push, service, session_factory,
)


def stock(symbol, amount=1.0, name=None, market="KOSPI", department="", open=100.0):
    return ListedStock(symbol, name or f"회사{symbol}", market, department, open, amount)


def pick(symbol, day, rank=1, name=None):
    return PopularStock(
        pick_date=day, basis_date=day, symbol=symbol, name=name or f"회사{symbol}",
        rank=rank, sources=["amount"],
    )


# ---- choosing ------------------------------------------------------------------

def test_stocks_in_both_rankings_come_first_and_the_lists_take_turns():
    stocks = [stock(f"000{n}0", amount=100 - n) for n in range(10, 60)]
    views = ["000200", "000550", "000560", "999990"]  # the last one is not listed
    picks = [(item.symbol, sources) for item, sources in choose(stocks, views)]
    assert len(picks) == 10 and picks[:6] == [
        ("000200", ["amount", "views"]),
        ("000100", ["amount"]), ("000110", ["amount"]), ("000550", ["views"]),
        ("000120", ["amount"]), ("000560", ["views"]),
    ]


@pytest.mark.parametrize("bad", [
    stock("005935", 99, "삼성전자우"),
    stock("00680K", 99, "미래에셋증권2우B"),
    stock("123450", 99, department="관리종목(소속부없음)"),
    stock("123450", 99, department="투자주의환기종목(소속부없음)"),
    stock("123450", 99, "한국제15호스팩"),
    stock("123450", 99, market="KONEX"),
    stock("123450", 99, open=0),
])
def test_unsuitable_stocks_are_left_out(bad):
    picks = choose([bad, stock("0126Z0", 1)], [bad.symbol])
    assert [item.symbol for item, _ in picks] == ["0126Z0"]


# ---- sources -------------------------------------------------------------------

COPY = (
    "\ufeff,Code,Name,Market,Dept,Open,Amount\n"
    "0,005930,삼성전자,KOSPI,,70000,2545932979950\n"
    '1,123450,"가,나",KOSDAQ,관리종목(소속부없음),10,5\n'
)


class Web:
    """KRX answers or not; GitHub has a copy of one day."""

    def __init__(self, krx=None, copy_day="2026-12-17"):
        self.krx, self.copy_day = krx, copy_day

    def get(self, url, **options):
        assert options["timeout"]
        if "krx.co.kr" in url:
            if self.krx is None:
                raise ConnectionError("blocked")
            return self._response({"result": {"output": [{"max_work_dt": "20261218"}]}})
        if self.copy_day in url:
            return SimpleNamespace(
                status_code=200, content=COPY.encode(), raise_for_status=lambda: None
            )
        return SimpleNamespace(status_code=404)

    def post(self, url, data, **options):
        assert data["trdDd"] == "20261218" and options["timeout"]
        return self._response({"OutBlock_1": self.krx})

    @staticmethod
    def _response(body):
        return SimpleNamespace(json=lambda: body, raise_for_status=lambda: None)


def krx_row(amount):
    return {"ISU_SRT_CD": "005930", "ISU_ABBRV": "삼성전자", "MKT_NM": "KOSPI",
            "SECT_TP_NM": "", "TDD_OPNPRC": "70,000", "ACC_TRDVAL": amount}


def test_todays_values_come_from_krx():
    day, [samsung] = KrxClient(Web([krx_row("2,545,932")])).listed_stocks(SIGNAL_DAY)
    assert day == SIGNAL_DAY and samsung == stock("005930", 2545932.0, "삼성전자", open=70000.0)


@pytest.mark.parametrize("krx", [None, [krx_row("-")], []])
def test_the_last_copy_is_used_when_krx_has_nothing(krx):
    day, stocks = KrxClient(Web(krx)).listed_stocks(SIGNAL_DAY)
    assert day == date(2026, 12, 17)
    assert [(s.name, s.department) for s in stocks] == [("삼성전자", ""), ("가,나", "관리종목(소속부없음)")]


def test_no_source_at_all_is_an_error():
    with pytest.raises(RuntimeError):
        KrxClient(Web(copy_day="2026-01-01")).listed_stocks(SIGNAL_DAY)


def ranking_client(body, url="https://openapi.koreainvestment.com:9443"):
    server = KisServer()

    def answer_(request):
        if request.url.path.endswith("/hts-top-view"):
            assert request.headers["tr_id"] == "HHMCM000100C0"
            return httpx.Response(200, json=body)
        return server(request)

    return KisRankingClient(
        "key", "secret", url, http_client=httpx.Client(transport=httpx.MockTransport(answer_)),
        min_interval=0, sleep=lambda seconds: None,
    )


def test_top_viewed_reads_codes_and_reports_a_refusal():
    body = {"rt_cd": "0", "output1": [
        {"mrkt_div_cls_code": "J", "mksc_shrn_iscd": "005930"}, {"mksc_shrn_iscd": ""},
    ]}
    assert ranking_client(body).top_viewed() == ["005930"]
    with pytest.raises(KisError):
        ranking_client({"rt_cd": "1", "msg1": "모의투자 미지원"}).top_viewed()


def test_a_live_key_can_only_read_rankings(monkeypatch):
    monkeypatch.setattr(settings, "KIS_APP_KEY", "")
    assert container_module.build_kis_ranking_client() is None
    monkeypatch.setattr(settings, "KIS_APP_KEY", "paper")
    monkeypatch.setattr(settings, "KIS_APP_SECRET", "s")
    assert container_module.build_kis_ranking_client().base_url == PAPER_URL
    monkeypatch.setattr(settings, "KIS_RANKING_APP_KEY", "live")
    monkeypatch.setattr(settings, "KIS_RANKING_APP_SECRET", "s")
    client = container_module.build_kis_ranking_client()
    assert (client.app_key, client.base_url) == ("live", settings.KIS_LIVE_URL)
    public = {name for name in dir(client) if callable(getattr(client, name)) and name[0] != "_"}
    assert public == {"top_viewed"} and not isinstance(client, KisClient)


# ---- the daily pick --------------------------------------------------------------

def broken():
    raise KisError("모의투자 미지원")


@pytest.mark.parametrize("factory, sources", [
    (lambda: SimpleNamespace(top_viewed=lambda: ["000660"]), ["amount", "views"]),
    (lambda: None, ["amount"]),
    (broken, ["amount"]),
])
def test_picks_are_made_once_a_day_with_or_without_the_broker(session_factory, factory, sources):
    krx = SimpleNamespace(
        listed_stocks=lambda day: (date(2026, 12, 17), [stock("000660", 9, "SK하이닉스")])
    )
    picker = PopularStockService(krx, factory)
    with session_factory() as db:
        [row] = picker.run(db, SIGNAL_DAY)
        assert (row.name, row.rank, row.sources) == ("SK하이닉스", 1, sources)
        assert (row.pick_date, row.basis_date) == (SIGNAL_DAY, date(2026, 12, 17))
        assert [again.id for again in picker.run(db, SIGNAL_DAY)] == [row.id]


def test_picks_stay_for_five_picking_days(session_factory):
    days = [date(2026, 12, d) for d in (11, 14, 15, 16, 17, 18)]
    with session_factory() as db:
        for number, day in enumerate(days):
            db.add_all([pick(f"00{number}000", day), pick("000660", day, rank=2)])
        db.commit()
        symbols = [row.symbol for row in popular_stocks.active(db, SIGNAL_DAY)]
        assert symbols == ["005000", "000660", "004000", "003000", "002000", "001000"]
        assert popular_stocks.active(db, SIGNAL_DAY + timedelta(days=30)) == []
        assert [r.symbol for r in popular_stocks.latest_picks(db)] == ["005000", "000660"]

        db.add_all([pick(f"1{n:02}000", SIGNAL_DAY, rank=n + 3) for n in range(30)])
        db.commit()
        assert len(popular_stocks.active(db, SIGNAL_DAY)) == popular_stocks.MAX_ACTIVE


# ---- agents and hub ----------------------------------------------------------------

def test_agents_check_own_analysed_and_popular_stocks(session_factory):
    today = datetime.now(agent_reports.KST).date()
    seen, main = [], threading.get_ident()

    def assess(symbol, previous):
        assert threading.get_ident() != main
        seen.append((symbol, previous and previous.explanation))
        if symbol == "035720":
            raise RuntimeError("down")
        return Opinion("NEUTRAL", 0.5, "새 설명", "기준")

    with session_factory() as db:
        user_id = db.scalar(select(User.id))
        for symbol in ("AAPL", "035720"):
            db.add(StockAnalysis(user_id=user_id, symbol=symbol, name=symbol, status="DONE"))
        db.add(pick("000660", today))
        db.add(report("news", checked_at=datetime.now(timezone.utc)))
        db.commit()
        assert agent_reports.watched_symbols(db) == ["005930", "035720", "000660"]
        assert agent_reports.run_watched(db, "news", assess) == "2종목 점검 · 실패 1"
    assert sorted(seen) == [("000660", None), ("005930", "news 설명이에요."), ("035720", None)]


def test_hub_decides_on_popular_stocks_and_marks_them(session_factory, now):
    with session_factory() as db:
        seed(db)
        for agent in ("technical", "news", "financial"):
            db.add(report(agent, symbol="000660"))
        db.add_all([pick("000660", SIGNAL_DAY), pick("005930", SIGNAL_DAY, rank=2)])
        db.commit()
        rows = HubAgent(lambda: ScriptedLLM(answer())).run(db, SIGNAL_DAY)
        assert [(r.symbol, r.action, r.data["popular"]) for r in rows] == [
            ("000660", "BUY", True), ("005930", "BUY", False),  # also an own stock
        ]


@pytest.mark.parametrize("mode, orders, pushes", [("APPROVAL", 2, 4), ("SIGNAL_ONLY", 0, 2)])
def test_many_popular_buys_do_not_flood_the_phone(
        session_factory, service, push, mode, orders, pushes):
    with session_factory() as db:
        db.scalar(select(RiskLimit)).automation_mode = mode
        db.add(pick("000010", SIGNAL_DAY, name="인기회사"))
        rows = [
            HubDecision(
                user_id=db.scalar(select(User.id)), symbol=f"0000{n}0", decision_date=SIGNAL_DAY,
                action="BUY", source="AI", confidence=0.9 - n / 100, summary="좋아요.",
                close_price=70_000.0, data={"popular": True}, model="m", prompt_version="1",
            )
            for n in range(1, 8)
        ]
        db.add_all(rows)
        db.commit()
        assert len(service.handle_hub_decisions(db, rows)) == orders
        assert len(push.sent) == pushes and "인기회사(000010)" in push.sent[0]["title"]
        assert all(row.note for row in rows[2:])


# ---- jobs and API --------------------------------------------------------------------

def test_popular_job_picks_and_collects_their_news(session_factory, monkeypatch):
    collected = []
    monkeypatch.setattr(trading_scheduler, "SessionLocal", session_factory)
    monkeypatch.setattr(trading_scheduler, "container", SimpleNamespace(
        popular_stock_service=SimpleNamespace(run=lambda db, day: [pick("000660", day)]),
        news_collect_service=SimpleNamespace(
            collect_news_for_symbols=lambda symbols: collected.append(symbols) or {"news_count": 3}
        ),
    ))
    monkeypatch.setattr(trading_scheduler, "market_today", lambda: date(2026, 12, 25))
    trading_scheduler.popular_job()  # a holiday
    assert collected == []
    monkeypatch.setattr(trading_scheduler, "market_today", lambda: SIGNAL_DAY)
    trading_scheduler.popular_job()
    assert collected == [["000660"]]
    with session_factory() as db:
        assert db.scalar(select(AgentRun)).detail == "인기 종목 1개 · 새 기사 3건"


def test_the_hub_waits_for_agents_but_not_forever(monkeypatch):
    lock = trading_scheduler._busy["technical"]
    lock.acquire()
    timer = threading.Timer(0.2, lock.release)
    timer.start()
    trading_scheduler._wait_for_opinions()
    assert timer.finished.is_set() and not lock.locked()
    monkeypatch.setattr(trading_scheduler, "HUB_WAIT_SECONDS", 0.05)
    with lock:
        trading_scheduler._wait_for_opinions()


def test_api_gives_names_and_the_last_picks(session_factory):
    app = FastAPI()
    register_exception_handlers(app)
    app.include_router(auth.router)
    app.include_router(hub.router)

    def override_db():
        with session_factory() as db:
            yield db

    app.dependency_overrides[get_db] = override_db
    client = TestClient(app)
    with session_factory() as db:
        user_id = db.scalar(select(User.id))
        db.add(CorpInfo(
            corp_code="1", corp_name="삼성전자", stock_code="005930", modify_date=SIGNAL_DAY
        ))
        db.add(pick("000660", SIGNAL_DAY, name="SK하이닉스"))
        for symbol in ("005930", "000660", "999990"):
            db.add(HubDecision(
                user_id=user_id, symbol=symbol, decision_date=SIGNAL_DAY, action="HOLD",
                source="AI", summary="x", data={"popular": symbol == "000660"},
                model="m", prompt_version="1",
            ))
        db.commit()
    assert client.get("/api/v1/hub/popular").status_code == 401
    headers = login(client)
    [item] = client.get("/api/v1/hub/popular", headers=headers).json()
    assert (item["name"], item["sources"], item["basis_date"]) == (
        "SK하이닉스", ["거래대금 상위"], SIGNAL_DAY.isoformat()
    )
    decisions = client.get("/api/v1/hub/decisions", headers=headers).json()
    assert [(d["name"], d["popular"]) for d in decisions] == [
        ("삼성전자", False), ("SK하이닉스", True), (None, False)
    ]
