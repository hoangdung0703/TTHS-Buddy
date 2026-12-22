"""Vở ghi v2 - history of "Hỏi AI" per note (table user_note_ai_history, migration 0015).

One row per answered POST /api/notes/ask that carried a note_id: the scope (a selected passage or
the whole note), the question as typed, the answer AFTER rule 9 and the other guards (exactly what
the student was shown), its citation chips and when. The passage itself is never stored, as before:
for scope "selection" only the fact that it was a selection is kept.

Deleting a note deletes its history (ON DELETE CASCADE). Every read and delete is filtered by
user_id as well as the ids, so another student's note or item is a 404, never a 403.

Before migration 0015 the table does not exist: saving is skipped (logged), the list comes back
with available=False and a delete is a 404 - the ask itself still works.
"""
from __future__ import annotations

import uuid
from typing import Any

from supabase import Client

from app.core.logging import get_logger, log_exception_without_message
from app.services.notes_service import is_missing_schema
from app.services.rag_service import RagAnswer

logger = get_logger(__name__)

HISTORY_TABLE = "user_note_ai_history"
HISTORY_COLUMNS = "id, note_id, scope, question, answer, citations, is_fallback, conversation_id, created_at"
SCOPE_SELECTION = "selection"
SCOPE_NOTE = "note"
HISTORY_LIST_MAX = 50
# Maximum rows retained per (user_id, note_id); older items are pruned on write (fail-open).
HISTORY_PER_NOTE_MAX = HISTORY_LIST_MAX
HISTORY_PRUNE_BATCH = 500


def _prune_excess_history(supabase_client: Client, user_id: str, note_id: uuid.UUID,
                          keep: int = HISTORY_PER_NOTE_MAX) -> None:
    """Deletes the oldest history rows past `keep` for this (user_id, note_id). Fail-open: a
    failed prune is logged without exception details and never breaks the already-saved ask."""
    try:
        response = (
            supabase_client.table(HISTORY_TABLE)
            .select("id")
            .eq("user_id", user_id)
            .eq("note_id", str(note_id))
            .order("created_at", desc=True)
            .order("id", desc=True)
            .range(keep, keep + HISTORY_PRUNE_BATCH - 1)
            .execute()
        )
        stale_ids = [row["id"] for row in (response.data or []) if row.get("id")]
        if not stale_ids:
            return
        (
            supabase_client.table(HISTORY_TABLE)
            .delete()
            .eq("user_id", user_id)
            .eq("note_id", str(note_id))
            .in_("id", stale_ids)
            .execute()
        )
    except Exception:  # noqa: BLE001 - fail-open: pruning must never fail the saved ask
        log_exception_without_message(logger, "Failed to prune excess note AI history")


def save_ask(supabase_client: Client, user_id: str, note_id: uuid.UUID, scope: str, question: str,
             result: RagAnswer, conversation_id: uuid.UUID) -> bool:
    """One attempt, never raises (it runs after the answer was sent); returns whether it was saved."""
    row = {
        "user_id": user_id,
        "note_id": str(note_id),
        "scope": scope,
        "question": question,
        "answer": result.answer,
        "citations": [c.model_dump() for c in result.citations],
        "is_fallback": result.is_fallback,
        "conversation_id": str(conversation_id),
    }
    try:
        supabase_client.table(HISTORY_TABLE).insert(row).execute()
    except Exception as error:
        if is_missing_schema(error):
            logger.warning("Not storing note AI history: %s does not exist yet (migration 0015 not applied)",
                           HISTORY_TABLE)
        else:
            log_exception_without_message(logger, "Failed to store note AI history")
        return False
    _prune_excess_history(supabase_client, user_id, note_id)
    return True


def list_history(supabase_client: Client, user_id: str, note_id: uuid.UUID,
                 limit: int = HISTORY_LIST_MAX) -> tuple[list[dict[str, Any]], bool]:
    """Newest first. Returns (items, available); available=False when the table does not exist."""
    try:
        response = (supabase_client.table(HISTORY_TABLE).select(HISTORY_COLUMNS)
                    .eq("user_id", user_id).eq("note_id", str(note_id))
                    .order("created_at", desc=True).limit(limit).execute())
    except Exception as error:
        if is_missing_schema(error):
            return [], False
        raise
    return response.data or [], True


def delete_history_item(supabase_client: Client, user_id: str, note_id: uuid.UUID, item_id: uuid.UUID) -> bool:
    try:
        response = (supabase_client.table(HISTORY_TABLE).delete()
                    .eq("user_id", user_id).eq("note_id", str(note_id)).eq("id", str(item_id)).execute())
    except Exception as error:
        if is_missing_schema(error):
            return False
        raise
    return len(response.data or []) > 0
