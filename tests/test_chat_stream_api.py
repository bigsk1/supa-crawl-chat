"""SSE contract of POST /api/chat/stream, with the ChatBot stubbed out (no DB, no LLM)."""

import json

import pytest
from fastapi.testclient import TestClient

from chat import _sources_from_results


class FakeBot:
    model = "fake-model"

    def __init__(self, **kwargs):
        self.conversation_history = []
        self.token_sink = None
        self.last_sources = []

    def load_conversation_history(self):
        pass

    def should_skip_crawl_rag_for_message(self, message):
        return False

    def search_for_context(self, message):
        return []

    def add_system_message(self, *a, **k):
        pass

    @property
    def crawler(self):
        raise RuntimeError("no db in tests")

    def get_response(self, query, use_crawl_context=True):
        self.last_sources = [{"n": 1, "url": "https://docs.example/a", "title": "A", "score": 0.8}]
        parts = ["Hello", ", ", "world"]
        for p in parts:
            if self.token_sink:
                self.token_sink(p)
        return "".join(parts)


@pytest.fixture
def client(monkeypatch):
    from api import main  # runs load_dotenv(); pin auth off afterwards

    monkeypatch.setenv("SUPA_API_AUTH", "false")
    from api.routers import chat as chat_router

    monkeypatch.setattr(chat_router, "get_chat_bot", lambda **kw: FakeBot(**kw))
    return TestClient(main.app)


def _events(body: str):
    out = []
    for frame in body.strip().split("\n\n"):
        lines = frame.split("\n")
        event = lines[0].removeprefix("event: ")
        data = json.loads(lines[1].removeprefix("data: "))
        out.append((event, data))
    return out


def test_stream_emits_status_tokens_then_done(client):
    with client.stream("POST", "/api/chat/stream?context_mode=indexed",
                       json={"message": "what is A?", "session_id": "s1"}) as resp:
        assert resp.status_code == 200
        assert resp.headers["content-type"].startswith("text/event-stream")
        events = _events(resp.read().decode())

    names = [e for e, _ in events]
    assert names[:2] == ["status", "status"]
    assert names[2:5] == ["token", "token", "token"]
    assert names[-1] == "done"
    done = events[-1][1]
    assert done["response"] == "Hello, world"
    assert done["session_id"] == "s1"
    assert done["sources"][0]["url"] == "https://docs.example/a"


def test_stream_releases_its_concurrency_slot(client):
    from api.routers import chat as chat_router

    before = chat_router._STREAM_SLOTS._value
    with client.stream("POST", "/api/chat/stream", json={"message": "hi"}) as resp:
        resp.read()
    assert chat_router._STREAM_SLOTS._value == before


def test_stream_returns_429_when_all_slots_busy(client, monkeypatch):
    import threading

    from api.routers import chat as chat_router

    monkeypatch.setattr(chat_router, "_STREAM_SLOTS", threading.BoundedSemaphore(1))
    chat_router._STREAM_SLOTS.acquire()  # simulate one stream already running

    resp = client.post("/api/chat/stream", json={"message": "hi"})

    assert resp.status_code == 429
    assert resp.headers.get("retry-after") == "5"


def test_stream_rejects_bad_context_mode_before_streaming(client):
    resp = client.post("/api/chat/stream?context_mode=bogus", json={"message": "hi"})

    assert resp.status_code == 400


def test_non_streaming_endpoint_returns_sources(client):
    resp = client.post("/api/chat?context_mode=indexed", json={"message": "what is A?"})

    assert resp.status_code == 200
    body = resp.json()
    assert body["response"] == "Hello, world"
    assert body["sources"][0]["n"] == 1


def test_sources_are_deduplicated_per_page():
    results = [
        {"url": "https://x/a#chunk-1", "title": "A part", "parent_title": "A", "parent_id": 7, "similarity": 0.9},
        {"url": "https://x/a#chunk-2", "title": "A part 2", "parent_title": "A", "parent_id": 7, "similarity": 0.8},
        {"url": "https://x/b", "title": "B", "id": 8, "similarity": 0.5, "summary": "about b"},
    ]

    sources = _sources_from_results(results)

    assert [(s["n"], s["url"], s["title"], s["page_id"]) for s in sources] == [
        (1, "https://x/a", "A", 7),
        (2, "https://x/b", "B", 8),
    ]
    assert sources[1]["snippet"] == "about b"
