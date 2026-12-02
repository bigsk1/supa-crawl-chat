import pytest

import llm


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for var in ("LLM_PROVIDER", "CHAT_MODEL", "CONTENT_MODEL", "OPENAI_CONTENT_MODEL",
                "ANTHROPIC_CHAT_MODEL", "ANTHROPIC_CONTENT_MODEL", "EMBEDDING_PROVIDER",
                "EMBEDDING_MODEL", "OPENAI_EMBEDDING_MODEL", "EMBEDDING_DIMENSIONS",
                "ANTHROPIC_REFUSAL_FALLBACK"):
        monkeypatch.delenv(var, raising=False)
    llm._chat_singletons.clear()


def test_resolve_model_openai_uses_configured_models(monkeypatch):
    monkeypatch.setenv("CHAT_MODEL", "gpt-5.4-nano")
    monkeypatch.setenv("OPENAI_CONTENT_MODEL", "gpt-4o-mini")

    assert llm.resolve_model("chat") == "gpt-5.4-nano"
    assert llm.resolve_model("content") == "gpt-4o-mini"
    assert llm.resolve_model("chat", "gpt-x") == "gpt-x"


def test_resolve_model_anthropic_ignores_non_claude_models(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "anthropic")
    monkeypatch.setenv("CHAT_MODEL", "gpt-5.4-nano")

    assert llm.resolve_model("chat") == "claude-opus-5-5"
    assert llm.resolve_model("chat", "claude-sonnet-5-5") == "claude-sonnet-5-5"
    monkeypatch.setenv("ANTHROPIC_CONTENT_MODEL", "claude-haiku-5-5")
    assert llm.resolve_model("content") == "claude-haiku-5-5"


def test_openai_reasoning_models_get_completion_token_kwarg():
    assert llm.openai_token_kwargs("gpt-5-mini", 100) == {"max_completion_tokens": 100}
    assert llm.openai_token_kwargs("gpt-4o", 100) == {"max_tokens": 100}
    assert llm.openai_temperature("o3", 0.2) == 1.0
    assert llm.openai_temperature("gpt-4o", 0.2) == 0.2
    assert llm.openai_temperature("gpt-4o", None) is None


@pytest.mark.parametrize(
    "text",
    ['{"title": "T", "summary": "S"}', 'Here you go:\n```json\n{"title": "T", "summary": "S"}\n```',
     'Sure! {"title": "T", "summary": "S"} Hope that helps.'],
)
def test_extract_json_object_tolerates_wrapping(text):
    assert llm.extract_json_object(text) == {"title": "T", "summary": "S"}


def _anthropic(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    return llm.AnthropicChatLLM()


def test_anthropic_merges_system_messages_and_drops_sampling(monkeypatch):
    client = _anthropic(monkeypatch)
    messages = [
        {"role": "system", "content": "Profile prompt"},
        {"role": "user", "content": "earlier"},
        {"role": "assistant", "content": "reply"},
        {"role": "system", "content": "RAG hint"},
        {"role": "user", "content": "question"},
    ]

    params = client._params(messages, "claude-opus-5-5", 1000, json_mode=False)

    assert params["system"] == "Profile prompt\n\nRAG hint"
    assert [m["role"] for m in params["messages"]] == ["user", "assistant", "user"]
    assert "temperature" not in params
    assert params["max_tokens"] >= llm.AnthropicChatLLM.MIN_MAX_TOKENS
    assert params["output_config"] == {"effort": "medium"}
    assert params["fallbacks"] == "default"
    assert params["betas"] == ["server-side-fallback-2026-07-01"]


def test_anthropic_small_calls_use_low_effort_and_json_instruction(monkeypatch):
    client = _anthropic(monkeypatch)

    params = client._params([{"role": "user", "content": "x"}], "claude-opus-5-5", 100, json_mode=True)

    assert params["output_config"] == {"effort": "low"}
    assert "JSON object" in params["system"]


def test_anthropic_conversation_must_start_with_user(monkeypatch):
    client = _anthropic(monkeypatch)

    params = client._params([{"role": "assistant", "content": "hello"}], "claude-opus-5-5", 500, False)

    assert params["messages"][0]["role"] == "user"


def test_anthropic_effort_and_fallbacks_are_model_gated(monkeypatch):
    client = _anthropic(monkeypatch)

    params = client._params([{"role": "user", "content": "x"}], "claude-haiku-4-5", 500, False)

    assert "output_config" not in params
    assert "fallbacks" not in params and "betas" not in params


def test_anthropic_fallbacks_can_be_disabled(monkeypatch):
    client = _anthropic(monkeypatch)
    monkeypatch.setenv("ANTHROPIC_REFUSAL_FALLBACK", "false")

    params = client._params([{"role": "user", "content": "x"}], "claude-opus-5-5", 500, False)

    assert "fallbacks" not in params


def test_anthropic_requires_key(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("ANTHROPIC_AUTH_TOKEN", raising=False)

    with pytest.raises(llm.LLMError):
        llm.AnthropicChatLLM()


def test_unknown_provider_is_an_error(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "nope")

    with pytest.raises(llm.LLMError):
        llm.get_chat_llm()


def test_embedding_settings(monkeypatch):
    assert llm.embedding_model() == "text-embedding-3-small"
    assert llm.embedding_request_kwargs("text-embedding-3-small") == {"dimensions": 1536}
    assert llm.embedding_request_kwargs("nomic-embed-text") == {}
    monkeypatch.setenv("EMBEDDING_PROVIDER", "ollama")
    assert llm.embedding_model() == "nomic-embed-text"
