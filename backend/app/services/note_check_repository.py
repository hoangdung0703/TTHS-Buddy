"""Supabase persistence, content-hash cache, and daily quota log for B7 (migration 0019_note_checks.sql).

Every read and write filters by user_id alongside note_id so another student's note check is
indistinguishable from a missing one (404 at the route level, never 403).

Fail-closed on quota and schema: when migration 0019 has not been applied yet (42P01 / PGRST205 /
42703 / PGRST204), raises NoteCheckSchemaUnavailable so B7 routes return 503 cleanly while all
pre-existing Vở ghi endpoints remain completely unaffected.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

from supabase import Client

from app.core.data_access import DataUnavailable, execute_with_retry
from app.core.logging import get_logger
from app.services.notes_service import is_missing_schema

logger = get_logger(__name__)

CHECKS_TABLE = "user_note_checks"
USAGE_LOG_TABLE = "user_note_check_usage_log"
USAGE_RETENTION_DAYS = 35

CHECK_COLUMNS = (
    "id, note_id, content_hash, prompt_version, cited_articles, flags, checked_at, created_at"
)


class NoteCheckSchemaUnavailable(Exception):
    """Migration 0019 tables are not available yet."""


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _unwrap_schema_error(error: Exception) -> None:
    cause = error.__cause__ if isinstance(error, DataUnavailable) else error
    if is_missing_schema(error) or (cause is not None and is_missing_schema(cause)):
        raise NoteCheckSchemaUnavailable("migration 0019 not applied") from error


def count_user_usage_since(supabase_client: Client, user_id: str, since: datetime) -> int:
    try:
        response = execute_with_retry(
            lambda: supabase_client.table(USAGE_LOG_TABLE)
            .select("id", count="exact")
            .eq("user_id", user_id)
            .gte("created_at", _iso(since)),
            "note_check: count user usage",
        )
    except Exception as error:  # noqa: BLE001
        _unwrap_schema_error(error)
        raise
    return response.count or 0


def count_global_usage_since(supabase_client: Client, since: datetime) -> int:
    try:
        response = execute_with_retry(
            lambda: supabase_client.table(USAGE_LOG_TABLE)
            .select("id", count="exact")
            .gte("created_at", _iso(since)),
            "note_check: count global usage",
        )
    except Exception as error:  # noqa: BLE001
        _unwrap_schema_error(error)
        raise
    return response.count or 0


def log_check_executed(supabase_client: Client, user_id: str) -> None:
    """Single-attempt insert into user_note_check_usage_log + best-effort 35-day cleanup."""
    try:
        supabase_client.table(USAGE_LOG_TABLE).insert({"user_id": user_id}).execute()
    except Exception as error:  # noqa: BLE001
        _unwrap_schema_error(error)
        raise DataUnavailable("note_check: log usage", transient=False) from error
    cutoff = utc_now() - timedelta(days=USAGE_RETENTION_DAYS)
    try:
        supabase_client.table(USAGE_LOG_TABLE).delete().lt("created_at", _iso(cutoff)).execute()
    except Exception:  # noqa: BLE001 - retried on the next check
        pass


def get_cached_check(
    supabase_client: Client,
    *,
    user_id: str,
    note_id: uuid.UUID,
    content_hash: str,
    prompt_version: str,
) -> dict[str, Any] | None:
    """Returns the cached check row matching (user_id, note_id, content_hash, prompt_version)."""
    try:
        response = execute_with_retry(
            lambda: supabase_client.table(CHECKS_TABLE)
            .select(CHECK_COLUMNS)
            .eq("user_id", user_id)
            .eq("note_id", str(note_id))
            .eq("content_hash", content_hash)
            .eq("prompt_version", prompt_version)
            .limit(1),
            "note_check: get cached check",
        )
    except Exception as error:  # noqa: BLE001
        _unwrap_schema_error(error)
        raise
    rows = response.data or []
    return rows[0] if rows else None


def get_latest_check_for_note(
    supabase_client: Client,
    *,
    user_id: str,
    note_id: uuid.UUID,
) -> dict[str, Any] | None:
    """Returns the most recent check row for (user_id, note_id), or None if never checked."""
    try:
        response = execute_with_retry(
            lambda: supabase_client.table(CHECKS_TABLE)
            .select(CHECK_COLUMNS)
            .eq("user_id", user_id)
            .eq("note_id", str(note_id))
            .order("checked_at", desc=True)
            .limit(1),
            "note_check: get latest check",
        )
    except Exception as error:  # noqa: BLE001
        _unwrap_schema_error(error)
        raise
    rows = response.data or []
    return rows[0] if rows else None


def upsert_note_check(
    supabase_client: Client,
    *,
    user_id: str,
    note_id: uuid.UUID,
    content_hash: str,
    prompt_version: str,
    cited_articles: list[dict[str, Any]],
    flags: list[dict[str, Any]],
) -> dict[str, Any]:
    """Upserts a guard-verified check result by (user_id, note_id, content_hash, prompt_version)."""
    now_iso = _iso(utc_now())
    row = {
        "user_id": user_id,
        "note_id": str(note_id),
        "content_hash": content_hash,
        "prompt_version": prompt_version,
        "cited_articles": cited_articles,
        "flags": flags,
        "checked_at": now_iso,
    }
    try:
        response = (
            supabase_client.table(CHECKS_TABLE)
            .upsert(row, on_conflict="user_id,note_id,content_hash,prompt_version")
            .execute()
        )
    except Exception as error:  # noqa: BLE001
        _unwrap_schema_error(error)
        raise DataUnavailable("note_check: upsert check", transient=False) from error
    if response.data:
        return response.data[0]
    return {**row, "id": str(uuid.uuid4()), "created_at": now_iso}
