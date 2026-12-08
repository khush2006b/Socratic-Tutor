"""
services/llm.py
The single entry point for every Gemini call in the application.

Resilience policy, applied to all calls:
  - rate limit / quota  → try the next API key, then the fallback model
  - model unavailable   → skip straight to the fallback model
    (retired, overloaded, server error or timeout — other keys won't help)
  - anything else       → raise immediately (retrying would not help)

Note: Gemini 3.x ignores temperature / top_p / top_k, so none are sent.
"""

import logging
import time
from typing import Any, Optional

from ..config import get_settings

logger = logging.getLogger(__name__)

# Index of the key that last worked, so we don't keep retrying an exhausted one.
_key_index = 0

# model → time until which it is skipped, after it proved unavailable.
# Without this every call would wait several seconds for the same failure.
_cooling: dict[str, float] = {}
_COOLDOWN_SECONDS = 120

_RATE_LIMIT_MARKERS = ("429", "resource_exhausted", "resourceexhausted", "quota", "rate limit")
_MODEL_GONE_MARKERS = (
    "404", "not_found", "is not found", "no longer available",
    "503", "unavailable", "504", "deadline_exceeded", "500 internal", "timed out", "timeout",
)


class LLMUnavailableError(RuntimeError):
    """Every configured key and model was rate-limited or unavailable."""


def is_rate_limit(exc: Exception) -> bool:
    text = str(exc).lower()
    return any(m in text for m in _RATE_LIMIT_MARKERS)


def is_model_unavailable(exc: Exception) -> bool:
    text = str(exc).lower()
    return any(m in text for m in _MODEL_GONE_MARKERS)


def model_chain() -> list[str]:
    settings = get_settings()
    chain = [settings.gemini_model, settings.gemini_fallback_model]
    return list(dict.fromkeys(m for m in chain if m))


def _available_models() -> list[str]:
    """The chain without recently failed models — or all of it if every one failed."""
    chain = model_chain()
    now = time.monotonic()
    return [m for m in chain if _cooling.get(m, 0) <= now] or chain


def content_text(content: Any) -> str:
    """Flatten LangChain message content (a string, or a list of blocks) to text."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for block in content:
            if isinstance(block, str):
                parts.append(block)
            elif isinstance(block, dict) and block.get("type") == "text":
                parts.append(block.get("text", ""))
        return "".join(parts)
    return ""


def _build_client(model: str, api_key: str, *, max_tokens: int, json_mode: bool, streaming: bool):
    from langchain_google_genai import ChatGoogleGenerativeAI

    kwargs: dict = {
        "model": model,
        "google_api_key": api_key,
        "max_output_tokens": max_tokens,
        "streaming": streaming,
        # Our own loop handles retries; the built-in backoff would only add latency.
        "max_retries": 0,
        "timeout": 45,
    }
    if json_mode:
        kwargs["response_mime_type"] = "application/json"
    return ChatGoogleGenerativeAI(**kwargs)


async def invoke(
    messages: list,
    *,
    max_tokens: int = 4096,
    json_mode: bool = False,
    streaming: bool = False,
) -> str:
    """
    Call Gemini and return the response text.

    max_tokens includes the model's internal thinking tokens, so keep it
    generous even when the expected answer is short.

    With streaming=True, LangGraph's astream_events picks up the tokens.
    """
    global _key_index

    keys = get_settings().gemini_api_keys
    if not keys:
        raise LLMUnavailableError("No Gemini API key configured. Set GEMINI_API_KEY_1 in backend/.env")

    last_error: Optional[Exception] = None
    for model in _available_models():
        start = _key_index
        for offset in range(len(keys)):
            index = (start + offset) % len(keys)
            client = _build_client(
                model, keys[index],
                max_tokens=max_tokens, json_mode=json_mode, streaming=streaming,
            )
            try:
                response = await client.ainvoke(messages)
                _key_index = index
                return content_text(response.content).strip()
            except Exception as exc:
                last_error = exc
                if is_model_unavailable(exc) or isinstance(exc, TimeoutError):
                    logger.warning("Model %s unavailable: %s", model, str(exc)[:200])
                    _cooling[model] = time.monotonic() + _COOLDOWN_SECONDS
                    break
                if is_rate_limit(exc):
                    logger.warning("Model %s, key_%d rate-limited", model, index + 1)
                    continue
                raise

    raise LLMUnavailableError(f"All Gemini keys and models failed: {last_error}")


async def generate_text(prompt: str, *, max_tokens: int = 4096, json_mode: bool = False) -> str:
    """Single-prompt convenience wrapper for the background and utility calls."""
    from langchain_core.messages import HumanMessage

    return await invoke([HumanMessage(content=prompt)], max_tokens=max_tokens, json_mode=json_mode)
