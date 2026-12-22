"""Supabase persistence and daily quota log for B8-1 (migration 0017_note_quizzes.sql).

Every read, update, and delete filters by user_id alongside the resource id(s) so another
student's quiz is indistinguishable from a missing one (404, never 403).

Fail-closed on quota and schema: when migration 0017 has not been applied yet (42P01 / PGRST205 /
42703 / PGRST204), raises NoteQuizSchemaUnavailable so note-quiz routes return 503 cleanly while
all pre-existing Vở ghi endpoints remain completely unaffected.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

from supabase import Client

from app.core.data_access import DataUnavailable, execute_with_retry
from app.core.logging import get_logger, log_exception_without_message
from app.services.notes_service import is_missing_schema

logger = get_logger(__name__)

QUIZZES_TABLE = "user_note_quizzes"
USAGE_LOG_TABLE = "user_note_quiz_usage_log"
USAGE_RETENTION_DAYS = 35

SUMMARY_COLUMNS = (
    "id, note_id, note_title_snapshot, question_count, cited_articles, "
    "last_score, last_total, last_submitted_at, created_at"
)
DETAIL_COLUMNS = SUMMARY_COLUMNS + ", questions"


class NoteQuizSchemaUnavailable(Exception):
    """Migration 0017 tables are not available yet."""


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _unwrap_schema_error(error: Exception) -> None:
    cause = error.__cause__ if isinstance(error, DataUnavailable) else error
    if is_missing_schema(error) or (cause is not None and is_missing_schema(cause)):
        raise NoteQuizSchemaUnavailable("migration 0017 not applied") from error


def count_user_usage_since(supabase_client: Client, user_id: str, since: datetime) -> int:
    try:
        response = execute_with_retry(
            lambda: supabase_client.table(USAGE_LOG_TABLE)
            .select("id", count="exact")
            .eq("user_id", user_id)
            .gte("created_at", _iso(since)),
            "note_quiz: count user usage",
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
            "note_quiz: count global usage",
        )
    except Exception as error:  # noqa: BLE001
        _unwrap_schema_error(error)
        raise
    return response.count or 0


def log_quiz_created(supabase_client: Client, user_id: str) -> None:
    """Single-attempt insert into user_note_quiz_usage_log + best-effort 35-day cleanup."""
    try:
        supabase_client.table(USAGE_LOG_TABLE).insert({"user_id": user_id}).execute()
    except Exception as error:  # noqa: BLE001
        _unwrap_schema_error(error)
        raise DataUnavailable("note_quiz: log usage", transient=False) from error
    cutoff = utc_now() - timedelta(days=USAGE_RETENTION_DAYS)
    try:
        supabase_client.table(USAGE_LOG_TABLE).delete().lt("created_at", _iso(cutoff)).execute()
    except Exception:  # noqa: BLE001 - retried on the next creation
        pass


def insert_quiz(
    supabase_client: Client,
    *,
    user_id: str,
    note_id: uuid.UUID,
    note_title_snapshot: str | None,
    cited_articles: list[dict[str, Any]],
    questions: list[dict[str, Any]],
) -> dict[str, Any]:
    """Single-attempt insert into user_note_quizzes; returns the stored row."""
    row = {
        "user_id": user_id,
        "note_id": str(note_id),
        "note_title_snapshot": note_title_snapshot,
        "cited_articles": cited_articles,
        "questions": questions,
        "question_count": len(questions),
    }
    try:
        response = supabase_client.table(QUIZZES_TABLE).insert(row).execute()
    except Exception as error:  # noqa: BLE001
        _unwrap_schema_error(error)
        raise DataUnavailable("note_quiz: insert quiz", transient=False) from error
    return response.data[0]


def delete_quiz(supabase_client: Client, user_id: str, note_id: uuid.UUID, quiz_id: uuid.UUID) -> bool:
    try:
        response = execute_with_retry(
            lambda: supabase_client.table(QUIZZES_TABLE)
            .delete()
            .eq("user_id", user_id)
            .eq("note_id", str(note_id))
            .eq("id", str(quiz_id)),
            "note_quiz: delete quiz",
        )
    except Exception as error:  # noqa: BLE001
        _unwrap_schema_error(error)
        raise
    return len(response.data or []) > 0


def list_quizzes_for_user(supabase_client: Client, user_id: str, limit: int = 50) -> list[dict[str, Any]]:
    try:
        response = execute_with_retry(
            lambda: supabase_client.table(QUIZZES_TABLE)
            .select(SUMMARY_COLUMNS)
            .eq("user_id", user_id)
            .order("created_at", desc=True)
            .limit(limit),
            "note_quiz: list user quizzes",
        )
    except Exception as error:  # noqa: BLE001
        _unwrap_schema_error(error)
        raise
    return response.data or []


def list_quizzes_for_note(
    supabase_client: Client, user_id: str, note_id: uuid.UUID, limit: int = 50
) -> list[dict[str, Any]]:
    try:
        response = execute_with_retry(
            lambda: supabase_client.table(QUIZZES_TABLE)
            .select(SUMMARY_COLUMNS)
            .eq("user_id", user_id)
            .eq("note_id", str(note_id))
            .order("created_at", desc=True)
            .limit(limit),
            "note_quiz: list note quizzes",
        )
    except Exception as error:  # noqa: BLE001
        _unwrap_schema_error(error)
        raise
    return response.data or []


def get_quiz(supabase_client: Client, user_id: str, note_id: uuid.UUID, quiz_id: uuid.UUID) -> dict[str, Any] | None:
    try:
        response = execute_with_retry(
            lambda: supabase_client.table(QUIZZES_TABLE)
            .select(DETAIL_COLUMNS)
            .eq("user_id", user_id)
            .eq("note_id", str(note_id))
            .eq("id", str(quiz_id))
            .limit(1),
            "note_quiz: get quiz",
        )
    except Exception as error:  # noqa: BLE001
        _unwrap_schema_error(error)
        raise
    rows = response.data or []
    return rows[0] if rows else None


def save_quiz_submission(
    supabase_client: Client,
    *,
    user_id: str,
    note_id: uuid.UUID,
    quiz_id: uuid.UUID,
    score: int,
    total: int,
    answers: list[dict[str, Any]],
) -> bool:
    """Updates last_score/last_total/last_answers/last_submitted_at. Never raises after grading."""
    payload = {
        "last_score": score,
        "last_total": total,
        "last_answers": answers,
        "last_submitted_at": _iso(utc_now()),
    }
    try:
        response = (
            supabase_client.table(QUIZZES_TABLE)
            .update(payload)
            .eq("user_id", user_id)
            .eq("note_id", str(note_id))
            .eq("id", str(quiz_id))
            .execute()
        )
        return len(response.data or []) > 0
    except Exception:  # noqa: BLE001 - grading already succeeded; surface saved=False
        log_exception_without_message(logger, "Failed to save note quiz submission")
        return False
