"""The OpenAI model behind every AI feature: what is really sent, and what comes back."""
import json
import os

os.environ.setdefault("OPENAI_API_KEY", "test-key")

import httpx
import openai
import pytest
from langchain_core.messages import AIMessage

from app import container
from app.ai import agent
from app.api.v1 import chat
from app.core.config import settings
from app.services.agent_interpreter import Interpretation
from app.services.explainer_agent import Explanation
from app.services.news_agent import NewsOutput
from app.services.sentiment_agent import SentimentOutput
from app.services.stock_analysis_service import AnalysisOutput
from app.services.strategy_maker import Candidates


@pytest.fixture
def sent(monkeypatch):
    """Requests that would go to OpenAI, each answered with an error."""
    requests = []

    def refuse(request):
        requests.append((request.url.path, json.loads(request.content)))
        return httpx.Response(400, json={"error": {"message": "test"}})

    monkeypatch.setattr(settings, "OPENAI_API_KEY", "test-key")
    monkeypatch.setattr(settings, "LLM_MODEL", "gpt-6-luna")
    real = openai.OpenAI.__init__
    monkeypatch.setattr(openai.OpenAI, "__init__", lambda self, **kwargs: real(
        self, **{**kwargs, "http_client": httpx.Client(transport=httpx.MockTransport(refuse))}
    ))
    return requests


def loose_objects(schema):
    """Objects OpenAI's strict output would refuse."""
    if isinstance(schema, list):
        return [found for item in schema for found in loose_objects(item)]
    if not isinstance(schema, dict):
        return []
    loose = schema.get("type") == "object" and (
        schema.get("additionalProperties") is not False
        or set(schema["required"]) != set(schema["properties"])
    )
    return [schema] * loose + [f for value in schema.values() for f in loose_objects(value)]


@pytest.mark.parametrize(
    "output", [Interpretation, SentimentOutput, NewsOutput, Explanation, AnalysisOutput, Candidates]
)
def test_answers_are_asked_in_a_form_openai_accepts(sent, output):
    with pytest.raises(openai.BadRequestError):
        container.build_llm().with_structured_output(output).invoke("질문")
    _, body = sent[0]
    assert body["model"] == "gpt-6-luna" and body["reasoning_effort"] == "low"
    assert "temperature" not in body  # refused while the model thinks
    answer_format = body["response_format"]["json_schema"]
    assert answer_format["strict"] is True
    assert loose_objects(answer_format["schema"]) == []


def test_chat_tools_use_the_api_that_allows_thinking_with_tools(sent):
    with pytest.raises(openai.BadRequestError):
        container.build_llm().bind_tools(agent.tools).invoke("질문")
    path, body = sent[0]
    assert path.endswith("/responses")
    # Their optional arguments do not fit the strict form.
    assert not any(tool.get("strict") for tool in body["tools"])


@pytest.mark.anyio
async def test_chat_answer_skips_the_reasoning_part(monkeypatch):
    message = AIMessage([
        {"type": "reasoning", "id": "rs_1", "summary": []}, {"type": "text", "text": "답이에요."},
    ])

    class FakeAgent:
        def invoke(self, _):
            return {"messages": [message]}

    monkeypatch.setattr(chat, "get_agent", FakeAgent)
    assert await chat.chat(chat.ChatRequest(question="질문")) == {"answer": "답이에요."}


@pytest.fixture
def anyio_backend():
    return "asyncio"
