"""Gemini access, adapted from the source-checker project (evaluate_ai.py).

Uses the `openai` package pointed at Gemini's OpenAI-compatible endpoint.
- Every answer is cached in data/llm_cache.json, so re-running the demo is
  instant and doesn't use up the free daily quota.
- A simple throttle keeps us under the free tier's per-minute limit.
- OFFLINE mode (LLM_MODE=offline in .env, or no key): callers fall back to
  simple rule-based versions so the pipeline can still be shown and tested.
"""

import hashlib
import json
import os
import threading
import time

from dotenv import load_dotenv
from openai import APIError, OpenAI, RateLimitError

from agent.config import DATA_DIR, ROOT

load_dotenv(ROOT / ".env")

MODEL = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite")  # free tier: 15/min, 500/day
BASE_URL = "https://generativelanguage.googleapis.com/v1beta/openai/"
MIN_SECONDS_BETWEEN_CALLS = 4.5  # 60/4.5 = 13 calls per minute, under the limit of 15
CACHE_FILE = DATA_DIR / "llm_cache.json"

_lock = threading.Lock()
_last_call = 0.0


# Raised when Gemini can't be reached or returns something unusable.
class LLMError(RuntimeError):
    pass


# True when LLM_MODE=offline or there is no API key: the agent then uses rule-based fallbacks.
def offline() -> bool:
    key = os.getenv("GEMINI_API_KEY", "")
    return os.getenv("LLM_MODE", "").lower() == "offline" or not key or key == "paste-your-key-here"


# Create the OpenAI-compatible client pointed at Gemini's endpoint.
def _client() -> OpenAI:
    return OpenAI(api_key=os.getenv("GEMINI_API_KEY"), base_url=BASE_URL)


# Cache: identical requests reuse the saved answer (saves quota, makes runs repeatable).
def _load_cache() -> dict:
    try:
        return json.loads(CACHE_FILE.read_text())
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


# Write the cache back to data/llm_cache.json.
def _save_cache(cache: dict) -> None:
    CACHE_FILE.write_text(json.dumps(cache, indent=1, ensure_ascii=False))


# Wait between calls to stay under the free-tier rate limit (~15 requests/minute).
def _throttle() -> None:
    global _last_call
    with _lock:
        wait = MIN_SECONDS_BETWEEN_CALLS - (time.time() - _last_call)
        if wait > 0:
            time.sleep(wait)
        _last_call = time.time()


def _call(**kwargs):
    """One API call with throttling and a couple of retries for rate limits."""
    for attempt in range(3):
        _throttle()
        try:
            return _client().chat.completions.create(model=MODEL, **kwargs)
        except RateLimitError:
            if attempt == 2:
                raise LLMError("Free Gemini limit reached. Wait a minute, or try after the daily reset "
                               "(about 4 pm Taiwan time).")
            time.sleep(20 * (attempt + 1))
        except APIError as e:
            if attempt == 2:
                raise LLMError(f"Gemini API error: {e}") from e
            time.sleep(5)


# Hash of the request, used as the cache key.
def _key(*parts) -> str:
    return hashlib.sha256(json.dumps([MODEL, *parts], ensure_ascii=False, default=str).encode()).hexdigest()[:20]


def chat_json(system: str, user: str, temperature: float = 0.2, use_cache: bool = True) -> dict:
    """Ask for a JSON object. Returns the parsed dict."""
    key = _key("json", system, user, temperature)
    cache = _load_cache()
    if use_cache and key in cache:
        return cache[key]
    resp = _call(response_format={"type": "json_object"}, temperature=temperature,
                 messages=[{"role": "system", "content": system}, {"role": "user", "content": user}])
    text = resp.choices[0].message.content or "{}"
    text = text.strip().removeprefix("```json").removeprefix("```").removesuffix("```").strip()
    try:
        data = json.loads(text)
    except json.JSONDecodeError as e:
        raise LLMError("The model returned something that was not valid JSON.") from e
    cache[key] = data
    _save_cache(cache)
    return data


def chat_tools(messages: list[dict], tools: list[dict], temperature: float = 0.4) -> dict:
    """One step of a tool-calling conversation. Returns
    {"content": str|None, "tool_calls": [{"id", "name", "arguments": dict}], "raw": assistant message}"""
    key = _key("tools-v2", messages, tools, temperature)
    cache = _load_cache()
    if key in cache:
        return cache[key]
    resp = _call(messages=messages, tools=tools, tool_choice="auto", temperature=temperature)
    msg = resp.choices[0].message
    calls = []
    for i, tc in enumerate(msg.tool_calls or []):
        try:
            args = json.loads(tc.function.arguments or "{}")
        except json.JSONDecodeError:
            args = {}
        calls.append({"id": tc.id or f"call_{i}", "name": tc.function.name, "arguments": args})
    # "raw" is sent back unchanged next turn: Gemini requires its thought_signature to be returned.
    raw = msg.model_dump(exclude_none=True)
    raw.pop("audio", None)
    out = {"content": msg.content, "tool_calls": calls, "raw": raw}
    cache[key] = out
    _save_cache(cache)
    return out
