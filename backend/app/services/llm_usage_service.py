"""Persists per-request Gemini token usage into public.llm_usage_events (migration 0016).

One row per HTTP request that made at least one LLM or embedding call across Chat RAG, Vở ghi,
and Phiên tòa giả định. Never stores user or model text; never raises into the caller; tolerates
migration 0016 not being applied yet (PostgREST 42P01 / PGRST205 / 42703 / PGRST204) by logging a
warning and skipping the write.
"""
from __future__ import annotations

import uuid
from typing import Any

from app.core.logging import get_logger, log_exception_without_message
from app.core.request_telemetry import RequestTelemetry, tokens_snapshot
from app.services.notes_service import is_missing_schema

logger = get_logger(__name__)

LLM_USAGE_EVENTS_TABLE = "llm_usage_events"
_VALID_SOURCES = frozenset({"chat", "notes", "trial"})
_VALID_OUTCOMES = frozenset({"ok", "cancelled", "error"})


def _uuid_or_none(value: str | None) -> str | None:
    if not value:
        return None
    try:
        return str(uuid.UUID(str(value)))
    except (ValueError, TypeError):
        return None


def build_usage_event_row(req: RequestTelemetry | None, outcome: str) -> dict[str, Any] | None:
    """Builds an insert payload for llm_usage_events, or None when no Gemini/embedding call ran."""
    snapshot = tokens_snapshot(req)
    if req is None or snapshot is None:
        return None
    source = req.source if req.source in _VALID_SOURCES else "chat"
    resolved_outcome = outcome if outcome in _VALID_OUTCOMES else "error"
    return {
        "user_id": _uuid_or_none(req.user_id),
        "source": source,
        "path": req.path,
        "outcome": resolved_outcome,
        "trial_session_id": _uuid_or_none(req.trial_session_id),
        "llm_calls": snapshot["llm_calls"],
        "embed_calls": snapshot["embed_calls"],
        "embed_chars": snapshot["embed_chars"],
        "prompt_tokens": snapshot["prompt_tokens"],
        "output_tokens": snapshot["output_tokens"],
        "thinking_tokens": snapshot["thinking_tokens"],
        "cached_tokens": snapshot["cached_tokens"],
        "by_model": snapshot["by_model"],
    }


def record_usage_event(supabase_client: Any, req: RequestTelemetry | None, outcome: str) -> bool:
    """Single-attempt insert into llm_usage_events (no retry; never raises).

    Returns True when a row was inserted, False when skipped (0 calls or no client) or failed.
    """
    if supabase_client is None:
        return False
    row = build_usage_event_row(req, outcome)
    if row is None:
        return False
    try:
        supabase_client.table(LLM_USAGE_EVENTS_TABLE).insert(row).execute()
        return True
    except Exception as error:  # noqa: BLE001 - telemetry write must never break a response
        if is_missing_schema(error):
            logger.warning(
                "Not storing LLM usage event: %s does not exist yet (migration 0016 not applied)",
                LLM_USAGE_EVENTS_TABLE,
            )
        else:
            log_exception_without_message(logger, "Failed to store LLM usage event")
        return False
