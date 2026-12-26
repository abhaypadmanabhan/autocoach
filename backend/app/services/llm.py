"""Private, reserved OpenRouter calls; optional direct Moonshot for local evals."""

import json
import logging
import time
import math
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Optional

from openai import OpenAI, APIStatusError
from langfuse import get_client

from app.config import get_settings, Settings

logger = logging.getLogger(__name__)

settings = get_settings()

# Kimi API configuration
KIMI_BASE_URL = "https://api.moonshot.ai/v1"
KIMI_MODEL = "kimi-k2.6"

# OpenRouter (OpenAI-compatible). Used as the primary LLM whenever
# OPENROUTER_API_KEY is set; the model id comes from OPENROUTER_MODEL.
OPENROUTER_BASE_URL = "https://openrouter.ai/api/v1"


class LLMText(str):
    """LLM response text that also carries `model`/`usage_details` for
    Langfuse generation tagging (#72). Still a plain `str` (via `__new__`)
    so existing callers that only care about the text — e.g. concepts.py's
    `call_kimi(...).strip()` — are unaffected."""

    model: Optional[str]
    usage_details: Optional[dict]

    def __new__(
        cls,
        text: str,
        *,
        model: Optional[str] = None,
        usage_details: Optional[dict] = None,
    ) -> "LLMText":
        obj = super().__new__(cls, text)
        obj.model = model
        obj.usage_details = usage_details
        return obj


def _usage_details(usage) -> Optional[dict]:
    """Map an OpenAI-SDK `CompletionUsage` to Langfuse's generic usage_details
    shape. Returns None when the API response carries no usage block."""
    if usage is None:
        return None
    return {
        "input": usage.prompt_tokens,
        "output": usage.completion_tokens,
        "total": usage.total_tokens,
    }


def tag_current_generation(response: str) -> None:
    """Attach `model` + `usage_details` from an `LLMText` onto the current
    Langfuse generation span (#72). No-op for plain strings — covers the
    empty-response failure path and test doubles that stub call_kimi/call_openai
    with bare strings."""
    model = getattr(response, "model", None)
    if model is None:
        return
    try:
        get_client().update_current_generation(
            model=model, usage_details=getattr(response, "usage_details", None)
        )
    except Exception as e:
        # Observability must never break a successful LLM call — fail open.
        logger.warning("Langfuse generation tagging failed (%s)", type(e).__name__)


def mark_current_observation_error(status_message: str | Exception) -> None:
    """Flag the current Langfuse observation as failed (#73).

    Both LLM callers swallow their exception and return `""` so the request
    path stays up — which also made every failure invisible in the Langfuse
    UI. `update_current_span` writes the generic observation attributes, so
    it applies to generation spans too. Fails open like the tagging helper."""
    try:
        # Doors supplies this helper when the lanes are integrated. Until then
        # the hosted path still emits only an exception class, never text.
        try:
            from app.observability.langfuse import safe_status_message
        except ImportError:
            safe = type(status_message).__name__ if _hosted() else str(status_message)
        else:
            safe = safe_status_message(status_message)
        get_client().update_current_span(level="ERROR", status_message=safe[:500])
    except Exception as e:
        # Observability must never break the request path — fail open.
        logger.warning("Langfuse error tagging failed (%s)", type(e).__name__)


class SpendCapReached(RuntimeError):
    """The spend ledger total has reached `llm_spend_cap_usd`.

    Unlike every other failure, `call_kimi` and `call_openai` raise this
    instead of returning "". Never catch it to try another provider: re-raise
    it above any `except Exception`, so the request ends with a 503
    (`app/main.py`) or the background question is marked failed."""


class CallAllowanceReached(SpendCapReached):
    """This attempt reached its hard request count, independent of money."""


def _ledger_path() -> str:
    return getattr(settings, "llm_spend_ledger_path", "") or ""


def spend_total(path: Optional[str] = None) -> float:
    """Sum of `cost_usd` over the spend ledger; 0.0 when there is none."""
    path = path or _ledger_path()
    if not path:
        return 0.0
    total = 0.0
    try:
        with open(path, encoding="utf-8") as fh:
            for line in fh:
                if line.strip():
                    total += float(json.loads(line).get("cost_usd") or 0.0)
    except FileNotFoundError:
        return 0.0
    return total


def _check_spend_cap() -> None:
    cap = float(getattr(settings, "llm_spend_cap_usd", 0.0) or 0.0)
    if not _ledger_path() or cap <= 0:
        return
    total = spend_total()
    if total >= cap:
        raise SpendCapReached(f"LLM spend ${total:.4f} has reached the ${cap:.2f} cap")


def _report_spend_cap(label: str, error: SpendCapReached) -> None:
    logger.error("Model API call refused (%s)", type(error).__name__)
    mark_current_observation_error(error)


def _record_spend(label: str, model: str, usage, price: Optional[tuple]) -> None:
    """Append one call to the spend ledger. `price` is (prompt, completion) in
    USD per million tokens; the charged cost the API reports wins when higher.
    Never raises: bookkeeping must not break a successful call."""
    path = _ledger_path()
    if not path or usage is None:
        return
    try:
        prompt = int(getattr(usage, "prompt_tokens", 0) or 0)
        completion = int(getattr(usage, "completion_tokens", 0) or 0)
        estimate = (prompt * price[0] + completion * price[1]) / 1e6 if price else 0.0
        reported = getattr(usage, "cost", None)
        reported = float(reported) if isinstance(reported, (int, float)) else None
        entry = {
            "ts": time.time(),
            "backend": label,
            "model": model,
            "prompt_tokens": prompt,
            "completion_tokens": completion,
            "cost_usd": max(estimate, reported or 0.0),
            "reported_cost_usd": reported,
            "priced": price is not None,
        }
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry) + "\n")
    except Exception as e:
        logger.warning("Spend ledger write failed (%s)", type(e).__name__)


def _primary_llm() -> dict:
    """Pick the primary LLM backend: OpenRouter when its key is set, else Kimi direct.

    `extra_body` is provider-specific: Moonshot takes `thinking`, OpenRouter takes
    a unified `reasoning` switch. Both suppress reasoning output for fast replies.
    OpenRouter also gets provider rules that hold for every model, including a
    per-call override: a price ceiling (`max_price`, USD per million tokens),
    zero data retention (`zdr`) and no data collection (`data_collection`). It
    will not route to an endpoint outside them. `zdr` still admits OpenRouter's
    "Safety Retention" hosts unless the account's privacy setting is "ZDR only"
    (https://openrouter.ai/docs/guides/features/zdr)."""
    if settings.openrouter_api_key:
        price = (
            settings.openrouter_max_price_prompt,
            settings.openrouter_max_price_completion,
        )
        return {
            "label": "OpenRouter",
            "api_key": settings.openrouter_api_key,
            "base_url": OPENROUTER_BASE_URL,
            "model": settings.openrouter_model,
            "extra_body": {
                "reasoning": {"enabled": False},
                "provider": {
                    "max_price": {"prompt": price[0], "completion": price[1]},
                    "zdr": True,
                    "data_collection": "deny",
                },
            },
            "price": price,
            "tunable": True,
        }
    return {
        "label": "Kimi",
        "api_key": settings.kimi_api_key,
        "base_url": KIMI_BASE_URL,
        "model": KIMI_MODEL,
        "extra_body": {"thinking": {"type": "disabled"}},
        "price": None,
        "tunable": False,
    }


# Limits count physical requests, including embeddings and fallback requests.
# A new context is entered per persisted generation attempt or grading attempt.
_calls_left: ContextVar[int | None] = ContextVar("model_calls_left", default=None)
_request_debit: ContextVar[object] = ContextVar("model_request_debit", default=None)


@contextmanager
def persistent_call_budget(debit):
    token = _request_debit.set(debit)
    try:
        yield
    finally:
        _request_debit.reset(token)


@contextmanager
def model_call_budget(max_calls: int):
    token = _calls_left.set(max_calls)
    try:
        yield
    finally:
        _calls_left.reset(token)


def _hosted() -> bool:
    return settings.is_hosted if isinstance(settings, Settings) else Settings.is_hosted.fget(settings)


def require_reservation():
    # Lazy import: spend imports SpendCapReached from this module.
    from app.core import spend
    item = spend.current()
    if item is None and _hosted():
        raise spend.SpendStopped("A reservation is required before a model call")
    return item


def before_model_call(maximum: float):
    from app.core import spend
    item = require_reservation()
    remaining = _calls_left.get()
    if remaining is not None:
        if remaining <= 0:
            raise CallAllowanceReached("This attempt has used its model call allowance")
        _calls_left.set(remaining - 1)
    _check_spend_cap()
    debit = _request_debit.get()
    if debit is not None:
        debit()
    if item is not None:
        item.draw(maximum)
    return item


def provider_rule(*, embedding: bool = False) -> dict:
    price = {"prompt": getattr(settings, "openrouter_max_price_embedding", 0.02)} if embedding else {"prompt": settings.openrouter_max_price_prompt, "completion": settings.openrouter_max_price_completion}
    return {"max_price": price,
            "zdr": True, "data_collection": "deny"}


def token_bound(text: str) -> int:
    """Conservative bound for English, punctuation, digits and UTF-8 input."""
    letters_spaces = sum(c.isascii() and (c.isalpha() or c == " ") for c in text)
    other_ascii = sum(c.isascii() and not (c.isalpha() or c == " ") for c in text)
    unicode_bytes = sum(len(c.encode("utf-8")) for c in text if not c.isascii())
    return math.ceil(letters_spaces / 3) + other_ascii + unicode_bytes


def request_timeout(*, quiz: bool | None = None) -> float:
    from app.core import spend
    if quiz is None:
        item = spend.current()
        quiz = item is not None and item.feature == "quiz"
    if quiz:
        return min(float(getattr(settings, "quiz_request_timeout_seconds", 20.0)),
                   max(5, int(getattr(settings, "generation_stale_ttl_seconds", 30))) - 1)
    return float(getattr(settings, "model_request_timeout_seconds", 180.0))


def chat_ceiling(tokens: int, max_tokens: int) -> float:
    return (tokens * settings.openrouter_max_price_prompt
            + max_tokens * settings.openrouter_max_price_completion) / 1_000_000


def settle_call(item, actual: float, maximum: float) -> None:
    if actual > maximum:
        import sentry_sdk
        sentry_sdk.capture_event({"message": "Model call cost exceeded its ceiling", "level": "error",
            "extra": {"actual_usd": actual, "draw_usd": maximum}})
    if item is not None:
        item.settle(actual)


def actual_cost(usage, maximum: float, *, embedding: bool = False) -> float:
    if usage is None:
        return maximum  # A paid response without usage cannot release a draw.
    reported = getattr(usage, "cost", None)
    if isinstance(reported, (int, float)) and math.isfinite(reported) and reported >= 0:
        return float(reported)
    if embedding:
        tokens = getattr(usage, "prompt_tokens", None)
        return tokens * getattr(settings, "openrouter_max_price_embedding", 0.02) / 1_000_000 if isinstance(tokens, int) else maximum
    prompt = getattr(usage, "prompt_tokens", None)
    completion = getattr(usage, "completion_tokens", None)
    if not isinstance(prompt, int) or not isinstance(completion, int):
        return maximum
    return (prompt * settings.openrouter_max_price_prompt + completion * settings.openrouter_max_price_completion) / 1_000_000


def _chat(system_prompt: str, user_prompt: str, *, fallback: bool = False,
          model: str | None = None, temperature: float | None = None,
          response_format: dict | None = None, max_tokens: int | None = None) -> str:
    from app.core import spend
    item = require_reservation()  # Refuse before even constructing an HTTP client.
    quiz = item is not None and item.feature == "quiz"
    default_tokens = int(getattr(settings, "quiz_model_max_tokens", 2048))
    max_tokens = max_tokens or default_tokens
    if quiz:
        max_tokens = min(max_tokens, default_tokens)
    tokens = token_bound(system_prompt + user_prompt) + 16
    bound = int(getattr(settings, "quiz_prompt_max_tokens", 50_000)) if quiz else 1_210_000
    if tokens > bound:
        raise spend.SpendStopped("The model prompt exceeds its reserved bound")
    cfg = _primary_llm()
    if fallback:
        # Historical public name retained for callers; this is OpenRouter too.
        cfg = {**cfg, "label": "OpenRouter", "base_url": OPENROUTER_BASE_URL,
               "api_key": settings.openrouter_api_key,
               "extra_body": {"reasoning": {"enabled": False}, "provider": provider_rule()},
               "tunable": True,
               "price": (settings.openrouter_max_price_prompt, settings.openrouter_max_price_completion)}
        model = getattr(settings, "openrouter_fallback_model", "openai/gpt-4o-mini")
    if _hosted() and (cfg["base_url"] != OPENROUTER_BASE_URL or not cfg["api_key"]):
        raise spend.SpendStopped("OpenRouter is required in production and staging")
    chosen = (model if cfg["tunable"] else None) or cfg["model"]
    maximum = chat_ceiling(tokens, max_tokens)
    charged = maximum  # Unknown request outcome remains charged conservatively.
    drawn = None
    try:
        _check_spend_cap()
        client = OpenAI(api_key=cfg["api_key"], base_url=cfg["base_url"], max_retries=0, timeout=request_timeout())
        optional = {}
        if temperature is not None and cfg["tunable"]:
            optional["temperature"] = temperature
        if response_format is not None:
            optional["response_format"] = response_format
        drawn = before_model_call(maximum)
        response = client.chat.completions.create(
            model=chosen, messages=[{"role": "system", "content": system_prompt},
                                    {"role": "user", "content": user_prompt}],
            max_tokens=max_tokens, extra_body=cfg["extra_body"], **optional)
        charged = actual_cost(response.usage, maximum)
        content = response.choices[0].message.content
        _record_spend(cfg["label"], response.model or chosen, response.usage, cfg["price"])
        if response.model and not response.model.startswith(chosen):
            logger.warning("Model response identifier differs from requested identifier")
        return LLMText(content or "", model=response.model or chosen, usage_details=_usage_details(response.usage))
    except SpendCapReached as error:
        _report_spend_cap(cfg["label"], error)
        raise
    except APIStatusError as error:
        if 400 <= error.status_code < 500 and error.status_code != 408:  # a timeout may have been billed
            charged = 0
        mark_current_observation_error(error)
        return ""
    except Exception as error:
        logger.error("Model API call failed (%s)", type(error).__name__)
        mark_current_observation_error(error)
        return ""
    finally:
        if drawn is not None:
            settle_call(drawn, charged, maximum)


def call_kimi(system_prompt: str, user_prompt: str, *, model: Optional[str] = None,
              temperature: Optional[float] = None, response_format: Optional[dict] = None,
              max_tokens: int | None = None) -> str:
    """Primary model; direct Moonshot is limited to local development/evals."""
    return _chat(system_prompt, user_prompt, model=model, temperature=temperature,
                 response_format=response_format, max_tokens=max_tokens)


def call_openai(system_prompt: str, user_prompt: str, model: str | None = None,
                temperature: float = 0.7) -> str:
    """Historical name for the second OpenRouter model. No direct OpenAI path."""
    return _chat(system_prompt, user_prompt, fallback=True, temperature=temperature)
