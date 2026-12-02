"""Provider-neutral LLM access for chat, content enhancement and embeddings.

Chat / completion providers (``LLM_PROVIDER``):
  openai      OpenAI (default). Key: OPENAI_API_KEY
  anthropic   Claude via the native Anthropic SDK. Key: ANTHROPIC_API_KEY
  ollama      Local Ollama (OpenAI-compatible endpoint). OLLAMA_BASE_URL (default http://localhost:11434/v1)
  openrouter  OpenRouter. Key: OPENROUTER_API_KEY
  openai_compatible  Any OpenAI-compatible server (LM Studio, vLLM, LiteLLM...).
              LLM_BASE_URL + LLM_API_KEY

Models: CHAT_MODEL (chat, analysis) and CONTENT_MODEL / OPENAI_CONTENT_MODEL (titles, summaries).
For anthropic, a non-Claude CHAT_MODEL / CONTENT_MODEL falls back to ANTHROPIC_CHAT_MODEL /
ANTHROPIC_CONTENT_MODEL (default claude-opus-5-5) so switching providers doesn't need every
model variable rewritten.

Embedding providers (``EMBEDDING_PROVIDER``): openai (default), ollama, openai_compatible.
Anthropic has no embeddings endpoint, so LLM_PROVIDER=anthropic still embeds with one of these.
EMBEDDING_MODEL (or legacy OPENAI_EMBEDDING_MODEL) and EMBEDDING_DIMENSIONS must match the
vector column created by the migrations (default 1536).
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from typing import Any, AsyncIterator, Dict, Iterator, List, Optional

ANTHROPIC_DEFAULT_MODEL = "claude-opus-5-5"
OPENAI_DEFAULT_CHAT_MODEL = "gpt-5-mini"
OPENAI_DEFAULT_CONTENT_MODEL = "gpt-5-mini"

# Models that accept the server-side refusal fallback parameter (Claude API).
_ANTHROPIC_FALLBACK_MODELS = (
    "claude-opus-5-5",
    "claude-opus-5",
    "claude-sonnet-5-5",
    "claude-fable-5-2",
    "claude-fable-5-1",
)
_ANTHROPIC_FALLBACK_BETA = "server-side-fallback-2026-07-01"
# Effort is accepted on Claude 4.6+ generations except Haiku 4.5.
_EFFORT_MODEL_RE = re.compile(r"^claude-(fable|mythos|opus-5|sonnet-5|haiku-5|opus-4-[6-9]|sonnet-4-6)")


def _supports_effort(model: str) -> bool:
    return bool(_EFFORT_MODEL_RE.match(model or ""))

Message = Dict[str, Any]


class LLMError(RuntimeError):
    """Provider call failed or was declined."""


def llm_provider() -> str:
    return (os.getenv("LLM_PROVIDER") or "openai").strip().lower()


def _env(*names: str, default: Optional[str] = None) -> Optional[str]:
    for name in names:
        value = os.getenv(name)
        if value and value.strip():
            return value.strip()
    return default


def resolve_model(role: str = "chat", requested: Optional[str] = None) -> str:
    """Model id for ``role`` ('chat' or 'content') under the active provider."""
    provider = llm_provider()
    if role == "content":
        configured = requested or _env("CONTENT_MODEL", "OPENAI_CONTENT_MODEL")
        anthropic_default = _env("ANTHROPIC_CONTENT_MODEL", default=ANTHROPIC_DEFAULT_MODEL)
        openai_default = OPENAI_DEFAULT_CONTENT_MODEL
    else:
        configured = requested or _env("CHAT_MODEL")
        anthropic_default = _env("ANTHROPIC_CHAT_MODEL", default=ANTHROPIC_DEFAULT_MODEL)
        openai_default = OPENAI_DEFAULT_CHAT_MODEL

    if provider == "anthropic":
        if configured and configured.lower().startswith("claude"):
            return configured
        return anthropic_default
    if configured:
        return configured
    if provider == "ollama":
        return _env("OLLAMA_MODEL", default="llama3.2")
    return openai_default


# --------------------------------------------------------------------------------------
# OpenAI-compatible model quirks
# --------------------------------------------------------------------------------------

def _is_reasoning_openai_model(model: str) -> bool:
    return model.lower().startswith(("gpt-5", "o1", "o3", "o4"))


def openai_temperature(model: Optional[str], desired: Optional[float]) -> Optional[float]:
    """gpt-5* / o-series only accept the default temperature."""
    if desired is None:
        return None
    if _is_reasoning_openai_model(model or ""):
        return 1.0
    return desired


def openai_token_kwargs(model: Optional[str], limit: int) -> Dict[str, int]:
    """Newer OpenAI models take ``max_completion_tokens`` instead of ``max_tokens``."""
    if os.getenv("OPENAI_PREFER_MAX_COMPLETION_TOKENS", "").lower() in ("1", "true", "yes"):
        return {"max_completion_tokens": limit}
    if _is_reasoning_openai_model(model or ""):
        return {"max_completion_tokens": limit}
    return {"max_tokens": limit}


def extract_json_object(text: str) -> Dict[str, Any]:
    """Parse a JSON object from model output, tolerating code fences or surrounding prose."""
    text = (text or "").strip()
    fenced = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.S)
    if fenced:
        text = fenced.group(1)
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        start, end = text.find("{"), text.rfind("}")
        if start != -1 and end > start:
            return json.loads(text[start : end + 1])
        raise


# --------------------------------------------------------------------------------------
# Chat clients
# --------------------------------------------------------------------------------------

@dataclass
class _OpenAICompatConfig:
    api_key: str
    base_url: Optional[str]


def _openai_compat_config(provider: str) -> _OpenAICompatConfig:
    if provider == "openai":
        key = _env("OPENAI_API_KEY")
        if not key:
            raise LLMError("OPENAI_API_KEY is not set (LLM_PROVIDER=openai).")
        return _OpenAICompatConfig(key, _env("OPENAI_BASE_URL"))
    if provider == "ollama":
        return _OpenAICompatConfig(
            _env("OLLAMA_API_KEY", default="ollama"),
            _env("OLLAMA_BASE_URL", default="http://localhost:11434/v1"),
        )
    if provider == "openrouter":
        key = _env("OPENROUTER_API_KEY")
        if not key:
            raise LLMError("OPENROUTER_API_KEY is not set (LLM_PROVIDER=openrouter).")
        return _OpenAICompatConfig(key, _env("OPENROUTER_BASE_URL", default="https://openrouter.ai/api/v1"))
    if provider == "openai_compatible":
        base = _env("LLM_BASE_URL")
        if not base:
            raise LLMError("LLM_BASE_URL is not set (LLM_PROVIDER=openai_compatible).")
        return _OpenAICompatConfig(_env("LLM_API_KEY", default="not-needed"), base)
    raise LLMError(f"Unknown LLM_PROVIDER '{provider}'.")


class ChatLLM:
    """Text-in, text-out chat completions with optional streaming.

    ``messages`` use the OpenAI shape ([{"role": "system"|"user"|"assistant", "content": str}]),
    which every caller in this codebase already builds; the Anthropic backend converts it.
    """

    provider: str

    def complete(
        self,
        messages: List[Message],
        *,
        model: Optional[str] = None,
        max_tokens: int = 1000,
        temperature: Optional[float] = None,
        json_mode: bool = False,
        timeout: Optional[float] = None,
    ) -> str:
        raise NotImplementedError

    def stream(
        self,
        messages: List[Message],
        *,
        model: Optional[str] = None,
        max_tokens: int = 1000,
        temperature: Optional[float] = None,
    ) -> Iterator[str]:
        raise NotImplementedError

    async def acomplete(
        self,
        messages: List[Message],
        *,
        model: Optional[str] = None,
        max_tokens: int = 1000,
        temperature: Optional[float] = None,
        json_mode: bool = False,
    ) -> str:
        raise NotImplementedError


class OpenAICompatChatLLM(ChatLLM):
    def __init__(self, provider: str):
        from openai import OpenAI

        self.provider = provider
        self._cfg = _openai_compat_config(provider)
        self._client = OpenAI(api_key=self._cfg.api_key, base_url=self._cfg.base_url)

    def _kwargs(self, model: str, max_tokens: int, temperature: Optional[float], json_mode: bool) -> Dict[str, Any]:
        kwargs: Dict[str, Any] = dict(openai_token_kwargs(model, max_tokens))
        temp = openai_temperature(model, temperature)
        if temp is not None:
            kwargs["temperature"] = temp
        if json_mode:
            kwargs["response_format"] = {"type": "json_object"}
        return kwargs

    def complete(self, messages, *, model=None, max_tokens=1000, temperature=None, json_mode=False, timeout=None):
        model = model or resolve_model("chat")
        kwargs = self._kwargs(model, max_tokens, temperature, json_mode)
        if timeout is not None:
            kwargs["timeout"] = timeout
        response = self._client.chat.completions.create(model=model, messages=messages, **kwargs)
        return (response.choices[0].message.content or "").strip()

    def stream(self, messages, *, model=None, max_tokens=1000, temperature=None):
        model = model or resolve_model("chat")
        kwargs = self._kwargs(model, max_tokens, temperature, False)
        stream = self._client.chat.completions.create(model=model, messages=messages, stream=True, **kwargs)
        try:
            for chunk in stream:
                if not chunk.choices:
                    continue
                delta = chunk.choices[0].delta
                if delta and delta.content:
                    yield delta.content
        finally:
            stream.close()  # also when the consumer stops early (client disconnected)

    async def acomplete(self, messages, *, model=None, max_tokens=1000, temperature=None, json_mode=False):
        from openai import AsyncOpenAI

        model = model or resolve_model("chat")
        kwargs = self._kwargs(model, max_tokens, temperature, json_mode)
        # Per-call client so its transport closes inside the caller's event loop.
        async with AsyncOpenAI(api_key=self._cfg.api_key, base_url=self._cfg.base_url) as client:
            response = await client.chat.completions.create(model=model, messages=messages, **kwargs)
        return (response.choices[0].message.content or "").strip()


class AnthropicChatLLM(ChatLLM):
    """Claude through the native Anthropic SDK.

    - System messages (anywhere in the list) are merged into the top-level ``system`` prompt.
    - No ``temperature``: API version 2026-10-21 rejects sampling parameters.
    - Current Claude models always think adaptively and thinking counts toward ``max_tokens``,
      so small caps are raised to a floor; short utility calls run at low effort.
    - Server-side refusal fallbacks are enabled for models that support them
      (disable with ANTHROPIC_REFUSAL_FALLBACK=false).
    """

    MIN_MAX_TOKENS = 4096

    def __init__(self):
        import anthropic

        if not (_env("ANTHROPIC_API_KEY") or _env("ANTHROPIC_AUTH_TOKEN")):
            raise LLMError("ANTHROPIC_API_KEY is not set (LLM_PROVIDER=anthropic).")
        self.provider = "anthropic"
        self._anthropic = anthropic
        self._client = anthropic.Anthropic()

    @staticmethod
    def _split(messages: List[Message]) -> tuple[str, List[Message]]:
        system_parts: List[str] = []
        convo: List[Message] = []
        for m in messages:
            role = m.get("role")
            content = m.get("content") or ""
            if role == "system":
                if content:
                    system_parts.append(str(content))
            elif role in ("user", "assistant"):
                convo.append({"role": role, "content": str(content)})
        if not convo or convo[0]["role"] != "user":
            convo.insert(0, {"role": "user", "content": "(conversation start)"})
        return "\n\n".join(system_parts), convo

    def _params(self, messages: List[Message], model: Optional[str], max_tokens: int, json_mode: bool) -> Dict[str, Any]:
        model = model or resolve_model("chat")
        system, convo = self._split(messages)
        if json_mode:
            system = (system + "\n\n" if system else "") + (
                "Respond with a single JSON object only — no prose, no code fences."
            )
        params: Dict[str, Any] = {
            "model": model,
            "max_tokens": max(int(max_tokens), self.MIN_MAX_TOKENS),
            "messages": convo,
        }
        if _supports_effort(model):
            params["output_config"] = {"effort": "low" if max_tokens <= 500 else "medium"}
        if system:
            params["system"] = system
        if self._use_fallbacks(model):
            params["betas"] = [_ANTHROPIC_FALLBACK_BETA]
            params["fallbacks"] = "default"
        return params

    @staticmethod
    def _use_fallbacks(model: str) -> bool:
        if os.getenv("ANTHROPIC_REFUSAL_FALLBACK", "true").lower() in ("0", "false", "no"):
            return False
        return model in _ANTHROPIC_FALLBACK_MODELS

    @staticmethod
    def _text(message: Any) -> str:
        if getattr(message, "stop_reason", None) == "refusal":
            raise LLMError("The model declined this request.")
        return "".join(b.text for b in message.content if getattr(b, "type", None) == "text").strip()

    def _messages_api(self, params: Dict[str, Any], client: Any = None):
        client = client or self._client
        return client.beta.messages if "betas" in params else client.messages

    def complete(self, messages, *, model=None, max_tokens=1000, temperature=None, json_mode=False, timeout=None):
        params = self._params(messages, model, max_tokens, json_mode)
        api = self._messages_api(params)
        if timeout is not None:
            api = self._messages_api(params, self._client.with_options(timeout=timeout))
        return self._text(api.create(**params))

    def stream(self, messages, *, model=None, max_tokens=1000, temperature=None):
        params = self._params(messages, model, max_tokens, False)
        with self._messages_api(params).stream(**params) as stream:
            for text in stream.text_stream:
                yield text
            final = stream.get_final_message()
        if final.stop_reason == "refusal":
            yield "\n\n_The model declined to answer this request._"

    async def acomplete(self, messages, *, model=None, max_tokens=1000, temperature=None, json_mode=False):
        params = self._params(messages, model, max_tokens, json_mode)
        async with self._anthropic.AsyncAnthropic() as client:
            api = client.beta.messages if "betas" in params else client.messages
            message = await api.create(**params)
        return self._text(message)


_chat_singletons: Dict[str, ChatLLM] = {}


def get_chat_llm(provider: Optional[str] = None) -> ChatLLM:
    """Shared chat client for the active (or given) provider."""
    provider = (provider or llm_provider()).lower()
    if provider not in _chat_singletons:
        if provider == "anthropic":
            _chat_singletons[provider] = AnthropicChatLLM()
        else:
            _chat_singletons[provider] = OpenAICompatChatLLM(provider)
    return _chat_singletons[provider]


# --------------------------------------------------------------------------------------
# Embeddings
# --------------------------------------------------------------------------------------

def embedding_provider() -> str:
    return (os.getenv("EMBEDDING_PROVIDER") or "openai").strip().lower()


def embedding_model() -> str:
    default = "nomic-embed-text" if embedding_provider() == "ollama" else "text-embedding-3-small"
    return _env("EMBEDDING_MODEL", "OPENAI_EMBEDDING_MODEL", default=default)


def embedding_dimensions() -> int:
    return int(os.getenv("EMBEDDING_DIMENSIONS", "1536"))


def get_embedding_client():
    """OpenAI SDK client pointed at the configured embedding provider."""
    from openai import OpenAI

    provider = embedding_provider()
    if provider == "openai":
        key = _env("EMBEDDING_API_KEY", "OPENAI_API_KEY")
        if not key:
            raise LLMError("OPENAI_API_KEY is not set (needed for EMBEDDING_PROVIDER=openai).")
        return OpenAI(api_key=key, base_url=_env("EMBEDDING_BASE_URL", "OPENAI_BASE_URL"))
    if provider == "ollama":
        return OpenAI(
            api_key=_env("EMBEDDING_API_KEY", default="ollama"),
            base_url=_env("EMBEDDING_BASE_URL", "OLLAMA_BASE_URL", default="http://localhost:11434/v1"),
        )
    if provider == "openai_compatible":
        base = _env("EMBEDDING_BASE_URL")
        if not base:
            raise LLMError("EMBEDDING_BASE_URL is not set (EMBEDDING_PROVIDER=openai_compatible).")
        return OpenAI(api_key=_env("EMBEDDING_API_KEY", default="not-needed"), base_url=base)
    raise LLMError(f"Unknown EMBEDDING_PROVIDER '{provider}'.")


def embedding_request_kwargs(model: str) -> Dict[str, Any]:
    """text-embedding-3-* can shorten output to the column size; other models can't."""
    if model.startswith("text-embedding-3"):
        return {"dimensions": embedding_dimensions()}
    return {}


def llm_status() -> Dict[str, Any]:
    """Non-secret summary of the configured providers (for /api/health and the UI)."""
    return {
        "llm_provider": llm_provider(),
        "chat_model": resolve_model("chat"),
        "content_model": resolve_model("content"),
        "embedding_provider": embedding_provider(),
        "embedding_model": embedding_model(),
        "embedding_dimensions": embedding_dimensions(),
    }
