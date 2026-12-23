"""OpenAI embeddings: starts without a key, keeps chunk order, fills gaps later."""
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from app.clients.openai_embedding import DIMENSIONS, MODEL, EmbeddingClient
from app.schedulers import embedding_scheduler
from app.schemas import News
from app.schemas.news_embedding import NewsEmbedding
from app.services.news_embedding_service import NewsEmbeddingService


class FakeOpenAI:
    def __init__(self):
        self.calls = []
        self.embeddings = SimpleNamespace(create=self.create)

    def create(self, **kwargs):
        self.calls.append(kwargs)
        items = [
            SimpleNamespace(index=i, embedding=[float(i)] * DIMENSIONS)
            for i in range(len(kwargs["input"]))
        ]
        return SimpleNamespace(data=items[::-1])


def news(number=1):
    return News(
        id=number, title="제목", content="본문", url=f"https://example.com/{number}",
        published_at=datetime.now(timezone.utc),
    )


def test_vectors_fit_the_column_and_keep_chunk_order():
    api = FakeOpenAI()
    vectors = EmbeddingClient(api_key="k", client=api).embed_chunks(["가", "나", "다"])
    assert [vector[0] for vector in vectors] == [0.0, 1.0, 2.0]
    assert api.calls == [{"model": MODEL, "input": ["가", "나", "다"], "dimensions": DIMENSIONS}]
    assert NewsEmbedding.__table__.c.embedding.type.dim == DIMENSIONS


def test_without_a_key_news_is_kept_but_not_embedded():
    client = EmbeddingClient(api_key="")
    assert not client.configured
    assert NewsEmbeddingService(client).embed_news(news()) == []


class FakeRepository:
    def __init__(self, count):
        self.rows, self.saved = [news(i) for i in range(count)], []

    def find_news_without_embedding(self, limit):
        return self.rows[:limit]

    def save_all(self, embeddings):
        self.saved.extend(embeddings)


@pytest.fixture
def container(monkeypatch):
    def build(count, embed):
        fake = SimpleNamespace(
            embedding_client=SimpleNamespace(configured=True),
            news_embedding_repository=FakeRepository(count),
            news_embedding_service=SimpleNamespace(embed_news=embed),
        )
        monkeypatch.setattr(embedding_scheduler, "container", fake)
        return fake.news_embedding_repository
    return build


def test_one_failed_article_does_not_stop_the_rest(container):
    def embed(item):
        if item.id == 1:
            raise RuntimeError("boom")
        return [item.id]

    repository = container(4, embed)
    embedding_scheduler.embed_missing_news_job()
    assert repository.saved == [0, 2, 3]


def test_outage_stops_early(container):
    calls = []

    def embed(item):
        calls.append(item.id)
        raise RuntimeError("bad key")

    container(50, embed)
    embedding_scheduler.embed_missing_news_job()
    assert len(calls) == 3
