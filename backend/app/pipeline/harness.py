"""Single AI harness mediating all LLM calls with dual-key fallback, schema validation, secret redaction, prompt hashing, and rule fallback."""

from collections import Counter
from collections.abc import Callable, Iterator
from contextvars import ContextVar
from dataclasses import dataclass, field
import hashlib
import json
import re
from typing import Any, TypeVar
from urllib.parse import unquote, urlparse

import httpx
from pydantic import BaseModel, ValidationError
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models import PromptHashLog

TModel = TypeVar("TModel", bound=BaseModel)

_SECRET_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"sk-[A-Za-z0-9_\-]{6,}"),
    re.compile(r"gsk_[A-Za-z0-9_\-]{6,}"),
    re.compile(r"AIza[0-9A-Za-z_\-]{8,}"),
    re.compile(r"(?i)Bearer\s+[A-Za-z0-9._\-]{8,}"),
)
_NUMBER_TOKEN_RE = re.compile(r"\d+(?:[.,:/-]\d+)*")
_active_api_key: ContextVar[str] = ContextVar("_active_api_key", default="")


@dataclass
class HarnessBudget:
    """Tracks per-request LLM step cap and which key labels ('primary'/'secondary') were used."""

    max_calls: int
    calls_used: int = 0
    key_labels_used: list[str] = field(default_factory=list)

    def try_consume(self) -> bool:
        if self.calls_used >= self.max_calls:
            return False
        self.calls_used += 1
        return True


def _database_password_variants() -> list[str]:
    settings = get_settings()
    parsed = urlparse(settings.database_url)
    variants: list[str] = []
    if parsed.password:
        variants.append(parsed.password)
        decoded = unquote(parsed.password)
        if decoded and decoded != parsed.password:
            variants.append(decoded)
    return [v for v in variants if len(v) >= 4]


def redact_secrets(text: str) -> str:
    """Replace API keys, bearer tokens, active LLM keys, and DB password with [REDACTED]."""
    settings = get_settings()
    redacted = text
    for pattern in _SECRET_PATTERNS:
        redacted = pattern.sub("[REDACTED]", redacted)
    for secret_val in (
        *_database_password_variants(),
        settings.primary_llm_api_key,
        settings.secondary_llm_api_key,
    ):
        if secret_val and len(secret_val) >= 4:
            redacted = redacted.replace(secret_val, "[REDACTED]")
    return redacted


def _redact_obj(value: Any) -> Any:
    if isinstance(value, str):
        return redact_secrets(value)
    if isinstance(value, list):
        return [_redact_obj(item) for item in value]
    if isinstance(value, dict):
        return {k: _redact_obj(v) for k, v in value.items()}
    return value


def resolve_model_name() -> str:
    settings = get_settings()
    if settings.llm_model.strip():
        return settings.llm_model.strip()
    if settings.llm_provider.strip().lower() == "gemini":
        return "gemini-2.5-flash"
    return "openai/gpt-oss-20b"


def _log_prompt_hash(db: Session, model_name: str, full_prompt: str) -> None:
    prompt_sha256 = hashlib.sha256(full_prompt.encode("utf-8")).hexdigest()
    db.add(PromptHashLog(model_name=model_name, prompt_sha256=prompt_sha256))
    db.flush()


def _call_provider_api(prompt: str, model_name: str) -> str:
    settings = get_settings()
    provider = settings.llm_provider.strip().lower()
    api_key = _active_api_key.get() or settings.primary_llm_api_key

    if provider == "gemini":
        url = (
            f"https://generativelanguage.googleapis.com/v1beta/models/"
            f"{model_name}:generateContent?key={api_key}"
        )
        payload = {
            "contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": {"responseMimeType": "application/json", "temperature": 0.1},
        }
        with httpx.Client(timeout=20.0) as client:
            resp = client.post(url, json=payload)
            resp.raise_for_status()
            data = resp.json()
        return data["candidates"][0]["content"]["parts"][0]["text"]

    # Default: Groq OpenAI-compatible chat completions
    url = "https://api.groq.com/openai/v1/chat/completions"
    headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
    payload = {
        "model": model_name,
        "messages": [
            {"role": "system", "content": "Return strict JSON matching the requested schema only."},
            {"role": "user", "content": prompt},
        ],
        "response_format": {"type": "json_object"},
        "temperature": 0.1,
    }
    with httpx.Client(timeout=20.0) as client:
        resp = client.post(url, headers=headers, json=payload)
        resp.raise_for_status()
        data = resp.json()
    return data["choices"][0]["message"]["content"]


def call_provider_with_fallback(prompt: str, model_name: str) -> tuple[str, str]:
    """Call provider with PRIMARY key, falling back to SECONDARY only on HTTP 429 or 5xx."""
    settings = get_settings()
    primary_key = settings.primary_llm_api_key
    secondary_key = settings.secondary_llm_api_key

    tok = _active_api_key.set(primary_key)
    try:
        return _call_provider_api(prompt, model_name), "primary"
    except httpx.HTTPStatusError as exc:
        status_code = exc.response.status_code if exc.response is not None else 0
        if secondary_key and (status_code == 429 or 500 <= status_code < 600):
            _active_api_key.reset(tok)
            tok = _active_api_key.set(secondary_key)
            return _call_provider_api(prompt, model_name), "secondary"
        raise
    finally:
        _active_api_key.reset(tok)


def _stream_provider_api(system_prompt: str, user_prompt: str, model_name: str) -> Iterator[str]:
    settings = get_settings()
    provider = settings.llm_provider.strip().lower()
    api_key = _active_api_key.get() or settings.primary_llm_api_key

    if provider == "gemini":
        url = (
            f"https://generativelanguage.googleapis.com/v1beta/models/"
            f"{model_name}:generateContent?key={api_key}"
        )
        payload = {
            "contents": [{"parts": [{"text": f"{system_prompt}\n\n{user_prompt}"}]}],
            "generationConfig": {"temperature": 0.2},
        }
        with httpx.Client(timeout=20.0) as client:
            resp = client.post(url, json=payload)
            resp.raise_for_status()
            data = resp.json()
        text = data["candidates"][0]["content"]["parts"][0]["text"]
        if text:
            yield text
        return

    url = "https://api.groq.com/openai/v1/chat/completions"
    headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
    payload = {
        "model": model_name,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
        "temperature": 0.2,
        "stream": True,
    }
    with httpx.Client(timeout=25.0) as client:
        with client.stream("POST", url, headers=headers, json=payload) as resp:
            resp.raise_for_status()
            for raw_line in resp.iter_lines():
                if not raw_line:
                    continue
                line = raw_line.strip()
                if not line.startswith("data:"):
                    continue
                payload_str = line[5:].strip()
                if payload_str == "[DONE]":
                    break
                try:
                    chunk = json.loads(payload_str)
                    delta = chunk["choices"][0]["delta"].get("content")
                    if delta:
                        yield delta
                except (json.JSONDecodeError, KeyError, IndexError, TypeError):
                    continue


def stream_provider_with_fallback(
    *,
    db: Session,
    system_prompt: str,
    user_prompt: str,
    budget: HarnessBudget,
) -> tuple[Iterator[str], str]:
    """Stream text deltas from provider via PRIMARY key (SECONDARY fallback on 429/5xx) and log prompt hash."""
    settings = get_settings()
    model_name = resolve_model_name()
    full_prompt = f"{system_prompt}\n\n{user_prompt}"
    _log_prompt_hash(db, model_name, full_prompt)

    if not budget.try_consume() or not settings.primary_llm_api_key:
        return iter(()), "rule"

    def _iter() -> Iterator[str]:
        primary_key = settings.primary_llm_api_key
        secondary_key = settings.secondary_llm_api_key
        tok = _active_api_key.set(primary_key)
        emitted_any = False
        try:
            for piece in _stream_provider_api(system_prompt, user_prompt, model_name):
                emitted_any = True
                yield redact_secrets(piece)
            budget.key_labels_used.append("primary")
        except httpx.HTTPStatusError as exc:
            status_code = exc.response.status_code if exc.response is not None else 0
            if (not emitted_any) and secondary_key and (status_code == 429 or 500 <= status_code < 600):
                _active_api_key.reset(tok)
                tok = _active_api_key.set(secondary_key)
                for piece in _stream_provider_api(system_prompt, user_prompt, model_name):
                    yield redact_secrets(piece)
                budget.key_labels_used.append("secondary")
            else:
                raise
        finally:
            _active_api_key.reset(tok)

    return _iter(), "llm"


def _extract_json_dict(raw_text: str) -> dict[str, Any]:
    cleaned = raw_text.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned)
        cleaned = re.sub(r"\s*```$", "", cleaned)
    return json.loads(cleaned)


def run_harness_task(
    *,
    db: Session,
    task_name: str,
    prompt_input: str,
    schema_model: type[TModel],
    rule_fallback: Callable[[], dict[str, Any]],
    budget: HarnessBudget | None = None,
) -> tuple[TModel, str]:
    """Execute an LLM task with schema validation, 1 retry, secret redaction, and rule fallback."""
    settings = get_settings()
    if not settings.primary_llm_api_key:
        fallback_data = _redact_obj(rule_fallback())
        return schema_model.model_validate(fallback_data), "rule"

    model_name = resolve_model_name()
    schema_json = json.dumps(schema_model.model_json_schema())
    base_prompt = (
        f"Task: {task_name}\n"
        f"Output JSON Schema: {schema_json}\n"
        f"Input:\n{prompt_input}"
    )

    last_error = ""
    for attempt in range(2):
        if budget is not None and not budget.try_consume():
            break

        prompt = base_prompt if attempt == 0 else f"{base_prompt}\nPrevious validation error: {last_error}"
        _log_prompt_hash(db, model_name, prompt)
        try:
            raw_output, key_label = call_provider_with_fallback(prompt, model_name)
            if budget is not None:
                budget.key_labels_used.append(key_label)
            parsed = _extract_json_dict(raw_output)
            redacted = _redact_obj(parsed)
            validated = schema_model.model_validate(redacted)
            return validated, "llm"
        except (httpx.HTTPError, json.JSONDecodeError, ValidationError, KeyError, IndexError, TypeError) as exc:
            last_error = str(exc)

    fallback_data = _redact_obj(rule_fallback())
    return schema_model.model_validate(fallback_data), "rule"


class TranslationOutput(BaseModel):
    translated_text: str


def _extract_numeric_tokens(text: str) -> Counter[str]:
    """Extract normalized numbers, dates, and amount tokens for translation integrity checks."""
    return Counter(_NUMBER_TOKEN_RE.findall(text))


def translate_query_to_english(
    *,
    db: Session,
    query: str,
    detected_language: str,
    budget: HarnessBudget,
) -> tuple[str, list[str]]:
    """Translate a non-English query to English while keeping codes, dates, and numbers intact."""
    if detected_language == "en":
        return query, []

    settings = get_settings()
    if not settings.primary_llm_api_key:
        return query, ["translation_unavailable"]

    result, source = run_harness_task(
        db=db,
        task_name="translate_query_to_english",
        prompt_input=(
            f"Source language: {detected_language}\n"
            "Translate the query to English. Keep all subject codes, dates, numbers, and acronyms unchanged.\n"
            f"Query: {query}"
        ),
        schema_model=TranslationOutput,
        rule_fallback=lambda: {"translated_text": query},
        budget=budget,
    )
    if source != "llm" or not result.translated_text.strip():
        return query, ["translation_unavailable"]
    return redact_secrets(result.translated_text.strip()), []


def translate_answer_from_english(
    *,
    db: Session,
    english_answer: str,
    target_language: str,
    budget: HarnessBudget,
) -> tuple[str, str, list[str]]:
    """Translate English answer back to target_language and enforce numeric/date token integrity."""
    if target_language == "en":
        return english_answer, "en", []

    settings = get_settings()
    if not settings.primary_llm_api_key:
        return english_answer, "en", ["translation_unavailable"]

    result, source = run_harness_task(
        db=db,
        task_name="translate_answer_from_english",
        prompt_input=(
            f"Target language: {target_language}\n"
            "Translate the answer cleanly while keeping EVERY number, date, fee amount, and code unchanged.\n"
            f"Answer: {english_answer}"
        ),
        schema_model=TranslationOutput,
        rule_fallback=lambda: {"translated_text": english_answer},
        budget=budget,
    )
    if source != "llm" or not result.translated_text.strip():
        return english_answer, "en", ["translation_unavailable"]

    translated = redact_secrets(result.translated_text.strip())
    if _extract_numeric_tokens(english_answer) != _extract_numeric_tokens(translated):
        return english_answer, "en", ["translation_integrity_failed"]

    return translated, target_language, []
