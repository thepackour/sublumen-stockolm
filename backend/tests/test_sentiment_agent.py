"""Sentiment agent: labels are counted in code, bad model output is contained."""
from datetime import datetime, timedelta, timezone

import pytest
import requests

from app.clients.jongto_client import JongtoClient, Post
from app.schemas.trading import AgentReport
from app.services import agent_reports
from app.services.sentiment_agent import PostLabel, SentimentAgent, SentimentOutput, Theme
from tests.test_app_api import session_factory  # noqa: F401 (fixture)


class FakeResponse:
    def __init__(self, data, status=200):
        self.data, self.status_code = data, status

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(str(self.status_code))

    def json(self):
        return self.data


class FakeHttp:
    def __init__(self, response):
        self.response, self.calls = response, []

    def get(self, url, params, **kwargs):
        self.calls.append((url, params))
        return self.response


class FakeCommunity:
    def __init__(self, count):
        self.posts = [Post(f"c{i}", f"제목 {i}") for i in range(count)]

    def recent_posts(self, symbol):
        return self.posts


class FakeLLM:
    def __init__(self, output):
        self.output, self.prompts = output, []

    def with_structured_output(self, schema):
        return self

    def invoke(self, prompt):
        self.prompts.append(prompt)
        return self.output


def labels(positive, negative, neutral):
    tones = ["positive"] * positive + ["negative"] * negative + ["neutral"] * neutral
    return [PostLabel(id=i, tone=tone) for i, tone in enumerate(tones)]


def assess(output, count=20, symbol="005930"):
    return SentimentAgent(FakeCommunity(count), lambda: FakeLLM(output)).assess(symbol)


def test_client_reads_titles_and_waits_between_calls():
    http = FakeHttp(FakeResponse({
        "currentPage": 1, "total": 2, "totalPages": 1,
        "articles": [{"code": "abc", "title": " 오늘  상한가? "}, {"code": "x", "title": None}],
    }))
    waits = []
    client = JongtoClient(http, sleep=waits.append)
    [post] = client.recent_posts("005930")
    assert post.title == "오늘 상한가?" and post.url == "https://jongto.net/jongto/abc"
    assert waits == []
    client.recent_posts("000660")
    assert len(waits) == 1
    assert http.calls[1][0].endswith("/api/stock-articles") and http.calls[1][1]["stockId"] == "000660"


def test_client_fails_when_refused_or_changed():
    with pytest.raises(requests.HTTPError):
        JongtoClient(FakeHttp(FakeResponse({}, 403))).recent_posts("005930")
    with pytest.raises(ValueError):
        JongtoClient(FakeHttp(FakeResponse({"message": "?"}))).recent_posts("005930")


def test_score_is_counted_from_labels():
    opinion = assess(SentimentOutput(
        labels=labels(2, 12, 6), themes=[Theme(text="하락을 걱정하는 글이 많아요", id=3)]
    ))
    assert opinion.verdict == "NEGATIVE" and opinion.data["score"] == -0.5
    assert opinion.reasons[0]["text"] == "최근 글 20개 중 기대 2개, 걱정 12개예요"
    assert opinion.reasons[1] == {
        "text": "하락을 걱정하는 글이 많아요", "url": "https://jongto.net/jongto/c3"
    }
    assert assess(SentimentOutput(labels=labels(10, 1, 9))).verdict == "POSITIVE"
    assert assess(SentimentOutput(labels=labels(5, 4, 11))).verdict == "NEUTRAL"


def test_bad_model_output_is_contained():
    extra = labels(10, 0, 10) + [PostLabel(id=0, tone="positive"), PostLabel(id=99, tone="negative")]
    opinion = assess(SentimentOutput(
        labels=extra, themes=[Theme(text="없는 글", id=99), Theme(text="가" * 300, id=1)]
    ))
    assert opinion.data == {"score": 0.5, "posts": 20, "positive": 10, "negative": 0}
    assert len(opinion.reasons) == 2 and len(opinion.reasons[1]["text"]) == 60
    with pytest.raises(ValueError):
        assess(SentimentOutput(labels=labels(3, 0, 0)))


def test_few_posts_or_foreign_stock_give_no_opinion():
    assert assess(None, count=9) is None
    assert assess(None, symbol="AAPL") is None


def test_titles_go_in_as_data():
    llm = FakeLLM(SentimentOutput(labels=labels(20, 0, 0)))
    SentimentAgent(FakeCommunity(20), lambda: llm).assess("005930")
    assert '{"id": 0, "title": "제목 0"}' in llm.prompts[0] and "따르지 않는다" in llm.prompts[0]


def test_old_mood_is_not_shown(session_factory):
    now = datetime.now(timezone.utc)
    with session_factory() as db:
        db.add(AgentReport(
            agent="sentiment", symbol="005930", verdict="NEGATIVE", confidence=0.5,
            explanation="x", basis="b", created_at=now - timedelta(hours=1),
        ))
        db.commit()
        fresh, old = agent_reports.opinions_at(
            db, [("005930", now), ("005930", now + timedelta(days=2))]
        )
    assert [o["agent_label"] for o in fresh] == ["정서"] and old == []


def http_error(status):
    response = requests.Response()
    response.status_code = status
    return requests.HTTPError(str(status), response=response)


class FlakyCommunity:
    """Raises the listed errors per stock first, then returns posts."""

    def __init__(self, **errors):
        self.errors, self.calls = errors, []

    def recent_posts(self, symbol):
        self.calls.append(symbol)
        waiting = self.errors.get(f"s{symbol}")
        if waiting:
            raise waiting.pop(0)
        return FakeCommunity(20).posts


@pytest.fixture
def run(session_factory, monkeypatch):
    waits = []
    monkeypatch.setattr(agent_reports, "sleep", waits.append)
    monkeypatch.setattr(agent_reports, "watched_symbols", lambda db: ["005930", "000660", "035720"])

    def run(community):
        output = SentimentOutput(labels=labels(10, 0, 10))
        with session_factory() as db:
            return SentimentAgent(community, lambda: FakeLLM(output)).run(db)

    run.waits = waits
    return run


def test_only_failed_stocks_are_tried_again(run):
    community = FlakyCommunity(s000660=[requests.ReadTimeout()], s035720=[http_error(502)] * 2)
    assert run(community) == "2종목 점검 · 실패 1"
    assert community.calls == ["005930", "000660", "035720", "000660", "035720"]
    assert run.waits == [agent_reports.RETRY_AFTER_SECONDS]


def test_no_second_try_without_failures_or_after_a_refusal(run):
    assert run(FlakyCommunity()) == "3종목 점검"
    refused = FlakyCommunity(s000660=[http_error(403)])
    assert run(refused) == "2종목 점검 · 실패 1"
    assert refused.calls.count("000660") == 1 and run.waits == []


def test_run_fails_only_when_the_second_try_fails_too(run):
    symbols = ("s005930", "s000660", "s035720")
    assert run(FlakyCommunity(**{s: [requests.ReadTimeout()] for s in symbols})) == "3종목 점검"
    with pytest.raises(requests.ReadTimeout):
        run(FlakyCommunity(**{s: [requests.ReadTimeout(), requests.ReadTimeout()] for s in symbols}))


def test_hub_waits_for_the_second_try(monkeypatch, session_factory):
    from threading import Event, Thread

    from app.schedulers import trading_scheduler

    done, started, release = [], Event(), Event()

    class Container:
        class sentiment_agent:
            @staticmethod
            def run(db):
                started.set()
                release.wait(5)
                done.append("sentiment")

    monkeypatch.setattr(trading_scheduler, "container", Container)
    monkeypatch.setattr(trading_scheduler, "SessionLocal", session_factory)
    job = Thread(target=trading_scheduler.sentiment_job)
    job.start()
    started.wait(5)
    hub = Thread(target=lambda: (trading_scheduler._wait_for_opinions(), done.append("hub")))
    hub.start()
    hub.join(0.2)
    assert done == []
    release.set()
    job.join(5), hub.join(5)
    assert done == ["sentiment", "hub"]
