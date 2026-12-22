"""Vở ghi cá nhân - storage + CRUD (Supabase table user_notes, migrations/0010_user_notes.sql and
0015_user_notes_v2.sql), plus the v2 additions: `chapter`, accent-insensitive search, filtering by
chapter, pagination and `cited_articles` (docs/vo-ghi/API-CONTRACT.md).

Chat no longer reads notes. Until 2026-10-12 this module also held retrieve_relevant_notes, a
brute-force cosine scan over the asking user's own notes that rag_service.py called on every chat
turn, so that Chat could answer "theo ghi chú của bạn". That direction was dropped in favour of
asking about a passage the student selects inside the Vở ghi page itself, so the retrieval half of
this module (note embedding, the in-process vector cache, the 0.70 score threshold) is gone and
only CRUD remains. Nothing here should grow a retrieval path again.

Unlike chat_log_service's conversation helpers (which swallow DB exceptions and turn them into a
plain 404, because a failed delete/rename of a side-effect log must never break an
already-successful chat turn), every function here lets exceptions propagate. A note write IS
the primary content of its own request - masking a real DB error as "note not found" would hide
data loss from the user instead of surfacing it as the 500 it actually is. The one exception is a
missing v2 column (migration 0015 not applied yet): every read and write then falls back to the
0010 columns, so the page keeps working and the v2 fields come back empty.

Search (decision 2026-12-04, see the contract): a derived column `search_text` holds title + tag +
content folded to lower case without diacritics (normalize_search_text), written by this module on
every save; a query is folded the same way and every word must appear (`ilike '%word%'`, AND).
Chosen over Postgres `unaccent`/full-text because the SAME Python function folds both sides (no
drift between a SQL and a Python notion of "không dấu", đ -> d included), it needs no extension and
no RPC through PostgREST, and substring matching finds "tam giu" inside "tạm giữ người" where
Vietnamese full-text would need a custom dictionary. The table is filtered by user_id first (index
user_notes_user_id_idx), so a substring scan only ever reads one student's notes. Rows saved before
0015 get their derived columns filled lazily (backfill_derived) the first time the list is read.
"""
from __future__ import annotations

import re
import unicodedata
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable

from supabase import Client

from app.core.logging import get_logger, log_exception_without_message
from app.services.notes_catalog import NotesCatalog, cited_articles

logger = get_logger(__name__)

NOTES_TABLE = "user_notes"
V1_COLUMNS = "id, title, content, tag, created_at, updated_at"
V2_COLUMNS = V1_COLUMNS + ", chapter, cited_articles"
V3_COLUMNS = V2_COLUMNS + ", is_pinned, pinned_at"
PIN_COLUMNS = "is_pinned, pinned_at"
DEFAULT_SORT = "updated_at"
VALID_SORTS = frozenset({"updated_at", "created_at", "title"})


class NotesPinUnavailable(Exception):
    """Raised when a caller attempts to pin/unpin a note before migration 0018 is applied."""

# chapter filter value meaning "notes with no chapter".
CHAPTER_NONE = "none"
# GET /api/notes without `limit` (the pre-v2 frontend) used to return every note; it now returns
# at most this many, which no real notebook reaches, so the old page is unchanged in practice.
LEGACY_LIST_CAP = 500
MAX_SEARCH_WORDS = 8
BACKFILL_BATCH = 200

# How PostgREST reports schema that is not there yet: undefined column (filter/select 42703, insert
# or update body PGRST204) and undefined table (42P01 / PGRST205 from the schema cache).
_MISSING_SCHEMA_CODES = frozenset({"42703", "PGRST204", "42P01", "PGRST205"})

_NON_ALNUM = re.compile(r"[^0-9a-z]+")


class _Unset:
    pass


UNSET: Any = _Unset()


def is_missing_schema(error: BaseException) -> bool:
    code = getattr(error, "code", None)
    return isinstance(code, str) and code in _MISSING_SCHEMA_CODES


def normalize_search_text(text: str | None) -> str:
    """Lower case, no diacritics, đ -> d, anything that is not a letter or digit -> one space.
    "Tạm giữ (Điều 117)" -> "tam giu dieu 117"."""
    decomposed = unicodedata.normalize("NFD", (text or "").replace("đ", "d").replace("Đ", "D"))
    stripped = "".join(ch for ch in decomposed if unicodedata.category(ch) != "Mn")
    return _NON_ALNUM.sub(" ", stripped.casefold()).strip()


def build_search_text(title: str | None, content: str, tag: str | None) -> str:
    return normalize_search_text(" ".join(part for part in (title, tag, content) if part))


def search_words(q: str | None) -> list[str]:
    return normalize_search_text(q).split()[:MAX_SEARCH_WORDS]


def note_text(title: str | None, content: str) -> str:
    return f"{title}\n{content}" if title else content


def derived_fields(title: str | None, content: str, tag: str | None,
                   catalog: NotesCatalog | None) -> dict[str, Any]:
    """search_text always; cited_articles only when the catalog could be read - left out (so NULL,
    filled later by backfill_derived) rather than written as an empty list that would look like
    "this note names no Điều"."""
    fields: dict[str, Any] = {"search_text": build_search_text(title, content, tag)}
    if catalog is not None:
        fields["cited_articles"] = cited_articles(note_text(title, content), catalog)
    return fields


def _with_v1_defaults(row: dict[str, Any]) -> dict[str, Any]:
    row.setdefault("chapter", None)
    row.setdefault("cited_articles", None)
    if row.get("is_pinned") is None:
        row["is_pinned"] = False
    row.setdefault("pinned_at", None)
    return row


def _apply_sort(query, sort: str, *, include_pin: bool):
    if include_pin:
        query = query.order("is_pinned", desc=True).order("pinned_at", desc=True, nullsfirst=False)
    if sort == "created_at":
        query = query.order("created_at", desc=True)
    elif sort == "title":
        query = query.order("title", desc=False, nullsfirst=False)
    else:
        query = query.order("updated_at", desc=True)
    return query.order("id", desc=True)


def _run_v2(v2: Callable[[], Any], v1: Callable[[], Any], what: str) -> tuple[Any, bool]:
    """Runs the v2 query; if it fails only because migration 0015 is not applied, runs the v1 one.
    Returns (response, v2_ok)."""
    try:
        return v2().execute(), True
    except Exception as error:
        if not is_missing_schema(error):
            raise
        logger.warning("%s: user_notes v2 columns do not exist yet (migration 0015 not applied) - "
                       "using the 0010 columns", what)
        return v1().execute(), False


def _run_v3(v3: Callable[[], Any], v2: Callable[[], Any], v1: Callable[[], Any], what: str) -> tuple[Any, int]:
    """Runs v3 (0018) -> v2 (0015) -> v1 (0010) on missing-schema errors. Returns (response, tier)."""
    try:
        return v3().execute(), 3
    except Exception as error:
        if not is_missing_schema(error):
            raise
        logger.warning("%s: user_notes pin columns do not exist yet (migration 0018 not applied) - "
                       "falling back to v2 columns", what)
    try:
        return v2().execute(), 2
    except Exception as error:
        if not is_missing_schema(error):
            raise
        logger.warning("%s: user_notes v2 columns do not exist yet (migration 0015 not applied) - "
                       "using the 0010 columns", what)
        return v1().execute(), 1


@dataclass
class NotesPage:
    notes: list[dict[str, Any]] = field(default_factory=list)
    has_more: bool = False
    next_offset: int | None = None
    v2: bool = True


def list_notes(supabase_client: Client, user_id: str, *, q: str | None = None, chapter: str | None = None,
               sort: str = DEFAULT_SORT, limit: int | None = None, offset: int = 0) -> NotesPage:
    """Pinned notes first (pinned_at desc), then by `sort` (updated_at desc, created_at desc, or
    title asc), tie-broken by id desc. `q`: every word must appear in title/tag/content, ignoring
    case and diacritics. `chapter`: a chương number, or CHAPTER_NONE for notes without one. `limit`
    None = the legacy call (up to LEGACY_LIST_CAP notes)."""
    size = limit if limit is not None else LEGACY_LIST_CAP
    words = search_words(q)

    def filtered_query(columns: str, *, include_pin: bool):
        def build():
            query = supabase_client.table(NOTES_TABLE).select(columns).eq("user_id", user_id)
            for word in words:
                query = query.ilike("search_text", f"%{word}%")
            if chapter == CHAPTER_NONE:
                query = query.is_("chapter", "null")
            elif chapter:
                query = query.eq("chapter", chapter)
            # range() is inclusive at both ends: size + 1 rows tells whether there is a next page.
            return _apply_sort(query, sort, include_pin=include_pin).range(offset, offset + size)
        return build

    def v1_query():
        query = supabase_client.table(NOTES_TABLE).select(V1_COLUMNS).eq("user_id", user_id)
        return _apply_sort(query, sort, include_pin=False).range(0, LEGACY_LIST_CAP - 1)

    response, tier = _run_v3(
        filtered_query(V3_COLUMNS, include_pin=True),
        filtered_query(V2_COLUMNS, include_pin=False),
        v1_query,
        "List notes",
    )
    v2_ok = tier >= 2
    rows = [_with_v1_defaults(r) for r in (response.data or [])]
    if not v2_ok:
        # Before 0015 there is no search_text and no chapter: filter here, over at most
        # LEGACY_LIST_CAP notes of one student, with the same folding as the column.
        if words:
            rows = [r for r in rows
                    if all(w in build_search_text(r.get("title"), r.get("content") or "", r.get("tag"))
                           for w in words)]
        if chapter and chapter != CHAPTER_NONE:
            rows = []
        rows = rows[offset:offset + size + 1]
    has_more = len(rows) > size
    rows = rows[:size]
    return NotesPage(notes=rows, has_more=has_more, next_offset=offset + size if has_more else None, v2=v2_ok)


def get_note(supabase_client: Client, user_id: str, note_id: uuid.UUID) -> dict[str, Any] | None:
    """None when the note does not exist or belongs to another user (404 either way)."""
    def query(columns: str):
        return lambda: (supabase_client.table(NOTES_TABLE).select(columns)
                        .eq("user_id", user_id).eq("id", str(note_id)).limit(1))

    response, _ = _run_v3(query(V3_COLUMNS), query(V2_COLUMNS), query(V1_COLUMNS), "Get note")
    rows = response.data or []
    return _with_v1_defaults(rows[0]) if rows else None


def create_note(supabase_client: Client, user_id: str, title: str | None, content: str,
                tag: str | None, chapter: str | None = None,
                catalog: NotesCatalog | None = None) -> dict[str, Any]:
    base = {"user_id": user_id, "title": title, "content": content, "tag": tag}
    v2_row = {**base, "chapter": chapter, **derived_fields(title, content, tag, catalog)}
    # Safe to resend without the v2 columns: PostgREST rejects an unknown column before writing.
    response, _ = _run_v2(lambda: supabase_client.table(NOTES_TABLE).insert(v2_row),
                          lambda: supabase_client.table(NOTES_TABLE).insert(base), "Create note")
    return _with_v1_defaults(response.data[0])


def update_note(supabase_client: Client, user_id: str, note_id: uuid.UUID, title: str | None,
                content: str, tag: str | None, chapter: str | None = UNSET,
                catalog: NotesCatalog | None = None) -> dict[str, Any] | None:
    """Returns the updated row, or None if note_id doesn't exist or doesn't belong to this user -
    both cases indistinguishable on purpose (404, not 403), same ownership pattern as
    chat_log_service.rename_conversation: user_id and note_id are filtered in the SAME update
    query, so a nonexistent id and another user's real id both match 0 rows here.

    `chapter` UNSET (the request did not send the field - the pre-v2 page) leaves it as it is."""
    base = {"title": title, "content": content, "tag": tag, "updated_at": datetime.now(timezone.utc).isoformat()}
    v2_row = {**base, **derived_fields(title, content, tag, catalog)}
    if chapter is not UNSET:
        v2_row["chapter"] = chapter

    def update(row: dict[str, Any]):
        return lambda: (supabase_client.table(NOTES_TABLE).update(row)
                        .eq("user_id", user_id).eq("id", str(note_id)))

    response, _ = _run_v2(update(v2_row), update(base), "Update note")
    rows = response.data or []
    return _with_v1_defaults(rows[0]) if rows else None


def patch_note(
    supabase_client: Client,
    user_id: str,
    note_id: uuid.UUID,
    *,
    title: str | None = UNSET,
    content: str | None = UNSET,
    tag: str | None = UNSET,
    chapter: str | None = UNSET,
    is_pinned: bool | None = UNSET,
    catalog: NotesCatalog | None = None,
) -> dict[str, Any] | None:
    """Partially updates a note (ownership enforced via user_id + note_id, returning None -> 404).
    Toggling `is_pinned` alone leaves `updated_at` untouched. Raises NotesPinUnavailable when
    `is_pinned` is requested before migration 0018 is applied."""
    existing = get_note(supabase_client, user_id, note_id)
    if existing is None:
        return None

    now = datetime.now(timezone.utc).isoformat()
    base: dict[str, Any] = {}
    v2_extra: dict[str, Any] = {}

    content_changed = any(val is not UNSET for val in (title, content, tag, chapter))
    if content_changed:
        new_title = existing.get("title") if title is UNSET else title
        new_content = existing["content"] if content is UNSET else content
        new_tag = existing.get("tag") if tag is UNSET else tag
        if title is not UNSET:
            base["title"] = title
        if content is not UNSET:
            base["content"] = content
        if tag is not UNSET:
            base["tag"] = tag
        base["updated_at"] = now
        v2_extra.update(derived_fields(new_title, new_content, new_tag, catalog))
        if chapter is not UNSET:
            v2_extra["chapter"] = chapter

    pin_extra: dict[str, Any] = {}
    if is_pinned is not UNSET:
        pin_extra["is_pinned"] = is_pinned
        pin_extra["pinned_at"] = now if is_pinned else None

    def run_update(payload: dict[str, Any]):
        return (
            supabase_client.table(NOTES_TABLE)
            .update(payload)
            .eq("user_id", user_id)
            .eq("id", str(note_id))
            .execute()
        )

    if pin_extra:
        full_payload = {**base, **v2_extra, **pin_extra}
        try:
            response = run_update(full_payload)
        except Exception as error:
            if not is_missing_schema(error):
                raise
            if not schema_available(supabase_client, NOTES_TABLE, PIN_COLUMNS):
                logger.warning("Patch note pin: pin columns do not exist yet (migration 0018 not applied)")
                raise NotesPinUnavailable() from error
            # Pin columns exist, only v2 columns are missing: retry without v2_extra.
            response = run_update({**base, **pin_extra})
        rows = response.data or []
        return _with_v1_defaults(rows[0]) if rows else None

    response, _ = _run_v2(
        lambda: supabase_client.table(NOTES_TABLE).update({**base, **v2_extra}).eq("user_id", user_id).eq("id", str(note_id)),
        lambda: supabase_client.table(NOTES_TABLE).update(base).eq("user_id", user_id).eq("id", str(note_id)),
        "Patch note",
    )
    rows = response.data or []
    return _with_v1_defaults(rows[0]) if rows else None


def delete_note(supabase_client: Client, user_id: str, note_id: uuid.UUID) -> bool:
    """Same ownership pattern as update_note above - returns whether a row was actually
    deleted, so the route can 404 on either a nonexistent id or another user's id. The note's AI
    history goes with it (foreign key ON DELETE CASCADE, migration 0015)."""
    response = (
        supabase_client.table(NOTES_TABLE)
        .delete()
        .eq("user_id", user_id)
        .eq("id", str(note_id))
        .execute()
    )
    return len(response.data or []) > 0


def backfill_derived(supabase_client: Client, user_id: str, catalog: NotesCatalog | None) -> int:
    """Fills search_text / cited_articles for this student's notes that do not have them yet (saved
    before 0015, or while Qdrant was down). Never raises: the list read that follows must still
    work. Does not touch updated_at, so the order of the list does not change."""
    try:
        query = supabase_client.table(NOTES_TABLE).select("id, title, content, tag").eq("user_id", user_id)
        if catalog is not None:
            query = query.or_("search_text.is.null,cited_articles.is.null")
        else:
            query = query.is_("search_text", "null")
        rows = query.limit(BACKFILL_BATCH).execute().data or []
        for row in rows:
            (supabase_client.table(NOTES_TABLE)
             .update(derived_fields(row.get("title"), row.get("content") or "", row.get("tag"), catalog))
             .eq("user_id", user_id).eq("id", row["id"]).execute())
        if rows:
            logger.info("Notes backfill: %d notes updated", len(rows))
        return len(rows)
    except Exception as error:
        if not is_missing_schema(error):
            log_exception_without_message(logger, "Notes backfill failed")
        return 0


def schema_available(supabase_client: Client, table: str, columns: str) -> bool:
    """Whether `columns` of `table` exist (a zero-row select). Other errors propagate."""
    try:
        supabase_client.table(table).select(columns).limit(0).execute()
        return True
    except Exception as error:
        if is_missing_schema(error):
            return False
        raise
