"""Structured per-request server logging for the chat path and the Vở ghi passage-ask path.

Why this exists: `log_chat_query` only runs AFTER the SSE stream finishes, so a request that hung,
errored, or had its connection dropped left no trace anywhere - the exact failures worth
investigating were the ones that produced no evidence. This module emits TWO log lines per
request, one when it starts and one when it ends (successfully or not), so a missing end line is
itself the signal that something broke.

Deliberately log-only: no DB write, no schema change, no migration. Render's log stream is the
consumer.

NEVER logs question or answer text, and never the Vở ghi selected passage - only its length. The
user is identified by a truncated SHA-256 of their id, so rows can be correlated within the logs
without carrying an identifier back to a person.

Timings are collected through a ContextVar rather than threaded through every signature.
`asyncio.to_thread` propagates the current context, and the ContextVar holds one mutable
RequestTelemetry object, so stages timed inside a worker thread (Qdrant calls, the sync Gemini
re-rank) mutate the same object the request handler will later emit. One consequence worth
knowing: under `-w 2` each Gunicorn/Uvicorn worker is its own process, so
`seconds_since_process_start` and `first_request_after_boot` are per-worker, not per-service - a
service that just woke up produces one first_request_after_boot=true line per worker that gets
traffic, not exactly one overall.
"""
from __future__ import annotations

import contextvars
import hashlib
import json
import threading
import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any, Iterator

from app.core.logging import get_logger

logger = get_logger(__name__)

# Monotonic, so it is immune to wall-clock adjustments; set when this module is first imported,
# which for the API process is during app startup.
_PROCESS_START = time.monotonic()
_requests_seen = 0

START_EVENT = "chat_request_start"
END_EVENT = "chat_request_end"


def _hash_user(user_id: str) -> str:
    """Truncated SHA-256. Enough to group a user's requests together in the logs, not enough to
    recover the id - and stable across requests and across workers, unlike a per-request salt."""
    return hashlib.sha256(user_id.encode()).hexdigest()[:12]


@dataclass
class RequestTelemetry:
    request_id: str
    user_hash: str
    seconds_since_process_start: float
    first_request_after_boot: bool
    started_monotonic: float
    # Which surface the request came from: "chat" (POST /api/chat/query) or "notes"
    # (POST /api/notes/ask). Same value as the chat_query_logs.source column the turn is stored with.
    source: str = "chat"
    # Vở ghi only: length in characters of the selected passage - the passage itself is never
    # logged anywhere. None (omitted) on chat requests.
    passage_chars: int | None = None
    # Vở ghi only: how many "Dieu N" in the passage were masked as unverified before the prompt.
    passage_masked_dieu: int | None = None
    # Stage name -> seconds. Several stages can repeat (one retrieval per sub-question on the
    # multi-part path), so repeats accumulate and a count is kept alongside.
    stage_seconds: dict[str, float] = field(default_factory=dict)
    stage_counts: dict[str, int] = field(default_factory=dict)
    # "stream" | "buffer" | "buffer_multipart" | "buffer_anonymization" | "short_circuit:<intent>"
    path: str | None = None
    # The model that actually produced the answer, which is not always the one first attempted.
    answering_model: str | None = None
    fallback_reasons: list[str] = field(default_factory=list)
    time_to_first_token: float | None = None
    is_fallback_answer: bool | None = None
    guard_tripped: str | None = None
    # Rule 9 summary (rag_service._rule9_guard): kinds found on the first and final check, how many
    # Điều were supplemented, whether the answer was regenerated, and the outcome ("clean",
    # "rescued", "fallback"). Counts and codes only. None when no rule 9 check ran on this request.
    rule9: dict[str, Any] | None = None
    # True when the conversation's earlier turns could not be read and the answer was generated
    # without them. None (omitted from the log line) in the normal case.
    context_unavailable: bool | None = None
    # Whether log_chat_query stored the turn. Only meaningful when there was an answer to store;
    # False means the student will not find this turn in their history after a reload.
    history_saved: bool | None = None
    # Raw user id kept in memory ONLY for persisting llm_usage_events; never written to stdout logs
    # (stdout always emits user_hash).
    user_id: str | None = None
    # Optional mock-trial session id (set on /api/trials and /api/trials/{id}/turn) for grouping
    # token cost per session in llm_usage_events.
    trial_session_id: str | None = None
    # Raw token and call counts accumulated across every Gemini call in this request (including
    # retries, Rule 9 regenerations, HyDE, re-rank, and guard-rejected trial attempts).
    llm_calls: int = 0
    embed_calls: int = 0
    embed_chars: int = 0
    prompt_tokens: int = 0
    output_tokens: int = 0
    thinking_tokens: int = 0
    cached_tokens: int = 0
    by_model: dict[str, dict[str, int]] = field(default_factory=dict)
    # Guards concurrent mutations from worker threads (e.g. HyDE + embed_query + multi-part
    # retrieval running in parallel via asyncio.to_thread).
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False, compare=False)

    def elapsed(self) -> float:
        return time.monotonic() - self.started_monotonic


_current: contextvars.ContextVar[RequestTelemetry | None] = contextvars.ContextVar(
    "request_telemetry", default=None
)


def current() -> RequestTelemetry | None:
    return _current.get()


def start_request(
    user_id: str,
    source: str = "chat",
    passage_chars: int | None = None,
    trial_session_id: str | None = None,
) -> RequestTelemetry:
    """Emits the START line and binds the telemetry object to the current context.

    Called as early in the handler as possible - after auth and rate limiting (a rejected request
    is not a chat request), before any I/O - so that a request which later hangs or is cut off
    still leaves this line behind."""
    global _requests_seen
    _requests_seen += 1
    telemetry = RequestTelemetry(
        request_id=uuid.uuid4().hex[:16],
        user_hash=_hash_user(user_id),
        seconds_since_process_start=round(time.monotonic() - _PROCESS_START, 2),
        first_request_after_boot=_requests_seen == 1,
        started_monotonic=time.monotonic(),
        source=source,
        passage_chars=passage_chars,
        user_id=user_id,
        trial_session_id=str(trial_session_id) if trial_session_id else None,
    )
    _current.set(telemetry)
    start_payload: dict[str, Any] = {
        "request_id": telemetry.request_id,
        "user": telemetry.user_hash,
        "source": telemetry.source,
        "passage_chars": telemetry.passage_chars,
        "seconds_since_process_start": telemetry.seconds_since_process_start,
        "first_request_after_boot": telemetry.first_request_after_boot,
    }
    logger.info("%s %s", START_EVENT, json.dumps(
        {k: v for k, v in start_payload.items() if v is not None}, ensure_ascii=False))
    return telemetry


@contextmanager
def stage(name: str) -> Iterator[None]:
    """Times a named stage into the request's telemetry. A no-op when nothing is bound (the
    evaluation scripts call into rag_service directly, with no request around them), so
    instrumentation never depends on being inside a request."""
    telemetry = _current.get()
    if telemetry is None:
        yield
        return
    started = time.monotonic()
    try:
        yield
    finally:
        taken = time.monotonic() - started
        with telemetry._lock:
            telemetry.stage_seconds[name] = round(telemetry.stage_seconds.get(name, 0.0) + taken, 3)
            telemetry.stage_counts[name] = telemetry.stage_counts.get(name, 0) + 1


def set_path(path: str) -> None:
    """The route actually taken. Callers derive this from the SAME expression that decides
    buffering (rag_service's buffer_for_rule9_risk), never from chat_query_logs'
    used_academic_reference column - that column is zeroed on fallback answers and so disagrees
    with the real path (see requirements.md, 2026-10-12)."""
    if (telemetry := _current.get()) is not None:
        telemetry.path = path


def set_answering_model(model: str) -> None:
    if (telemetry := _current.get()) is not None and telemetry.answering_model is None:
        telemetry.answering_model = model


def add_fallback_reason(reason: str) -> None:
    if (telemetry := _current.get()) is not None:
        telemetry.fallback_reasons.append(reason)


def mark_first_token() -> None:
    if (telemetry := _current.get()) is not None and telemetry.time_to_first_token is None:
        telemetry.time_to_first_token = round(telemetry.elapsed(), 3)


def set_answer_flags(is_fallback: bool | None = None, guard_tripped: str | None = None) -> None:
    if (telemetry := _current.get()) is None:
        return
    if is_fallback is not None:
        telemetry.is_fallback_answer = is_fallback
    if guard_tripped is not None:
        telemetry.guard_tripped = guard_tripped


def set_rule9(summary: dict[str, Any]) -> None:
    if (telemetry := _current.get()) is not None:
        telemetry.rule9 = summary


def mark_context_unavailable() -> None:
    if (telemetry := _current.get()) is not None:
        telemetry.context_unavailable = True


def set_passage_masked_dieu(count: int) -> None:
    if (telemetry := _current.get()) is not None:
        telemetry.passage_masked_dieu = count


def set_history_saved(saved: bool) -> None:
    if (telemetry := _current.get()) is not None:
        telemetry.history_saved = saved


def set_trial_session_id(session_id: str | None) -> None:
    if (telemetry := _current.get()) is not None:
        with telemetry._lock:
            telemetry.trial_session_id = str(session_id) if session_id else None


def record_llm_usage(
    model: str,
    *,
    prompt_tokens: int = 0,
    output_tokens: int = 0,
    thinking_tokens: int = 0,
    cached_tokens: int = 0,
) -> None:
    """Accumulates one Gemini generateContent/streamGenerateContent call into the current request.

    Values are raw counts from Gemini's usageMetadata (never summed or inferred into one another).
    Thread-safe: callers inside asyncio.to_thread worker threads share one RequestTelemetry object.
    """
    telemetry = _current.get()
    if telemetry is None:
        return
    p_tok = int(prompt_tokens or 0)
    o_tok = int(output_tokens or 0)
    t_tok = int(thinking_tokens or 0)
    c_tok = int(cached_tokens or 0)
    model_key = model or "unknown"
    with telemetry._lock:
        telemetry.llm_calls += 1
        telemetry.prompt_tokens += p_tok
        telemetry.output_tokens += o_tok
        telemetry.thinking_tokens += t_tok
        telemetry.cached_tokens += c_tok
        bucket = telemetry.by_model.get(model_key)
        if bucket is None:
            bucket = {
                "calls": 0,
                "prompt_tokens": 0,
                "output_tokens": 0,
                "thinking_tokens": 0,
                "cached_tokens": 0,
            }
            telemetry.by_model[model_key] = bucket
        bucket["calls"] += 1
        bucket["prompt_tokens"] += p_tok
        bucket["output_tokens"] += o_tok
        bucket["thinking_tokens"] += t_tok
        bucket["cached_tokens"] += c_tok


def record_embed_usage(input_chars: int) -> None:
    """Accumulates one Gemini embedContent call (which returns no usageMetadata)."""
    telemetry = _current.get()
    if telemetry is None:
        return
    chars = max(0, int(input_chars or 0))
    with telemetry._lock:
        telemetry.embed_calls += 1
        telemetry.embed_chars += chars


def tokens_snapshot(telemetry: RequestTelemetry | None) -> dict[str, Any] | None:
    """Thread-safe snapshot of accumulated LLM/embedding usage, or None when no call occurred."""
    if telemetry is None:
        return None
    with telemetry._lock:
        if telemetry.llm_calls == 0 and telemetry.embed_calls == 0:
            return None
        return {
            "llm_calls": telemetry.llm_calls,
            "embed_calls": telemetry.embed_calls,
            "embed_chars": telemetry.embed_chars,
            "prompt_tokens": telemetry.prompt_tokens,
            "output_tokens": telemetry.output_tokens,
            "thinking_tokens": telemetry.thinking_tokens,
            "cached_tokens": telemetry.cached_tokens,
            "by_model": {m: dict(stats) for m, stats in telemetry.by_model.items()},
        }


def finish_request(outcome: str, error: BaseException | None = None) -> None:
    """Emits the END line. `outcome` is "ok", "cancelled" (the client went away), or "error".

    Only the exception TYPE is logged - an exception string can quote the payload that caused it,
    which on this path could include the student's question (docs/rule9-stream/THIET-KE.md, Q6)."""
    telemetry = _current.get()
    if telemetry is None:
        return
    with telemetry._lock:
        stages = dict(telemetry.stage_seconds) or None
        stage_counts = {k: v for k, v in telemetry.stage_counts.items() if v > 1} or None
    payload: dict[str, Any] = {
        "request_id": telemetry.request_id,
        "user": telemetry.user_hash,
        "source": telemetry.source,
        "outcome": outcome,
        "path": telemetry.path,
        "passage_chars": telemetry.passage_chars,
        "passage_masked_dieu": telemetry.passage_masked_dieu,
        "total_seconds": round(telemetry.elapsed(), 3),
        "time_to_first_token": telemetry.time_to_first_token,
        "answering_model": telemetry.answering_model,
        "fallback_reasons": telemetry.fallback_reasons or None,
        "is_fallback_answer": telemetry.is_fallback_answer,
        "guard_tripped": telemetry.guard_tripped,
        "rule9": telemetry.rule9,
        "tokens": tokens_snapshot(telemetry),
        "context_unavailable": telemetry.context_unavailable,
        "history_saved": telemetry.history_saved,
        "stages": stages,
        "stage_counts": stage_counts,
        "seconds_since_process_start": telemetry.seconds_since_process_start,
        "first_request_after_boot": telemetry.first_request_after_boot,
    }
    if error is not None:
        payload["error_type"] = type(error).__name__
    logger.info("%s %s", END_EVENT, json.dumps(
        {k: v for k, v in payload.items() if v is not None}, ensure_ascii=False))
