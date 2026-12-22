import asyncio
import uuid
from collections.abc import AsyncIterator
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.responses import JSONResponse, Response, StreamingResponse

from app.api.chat import _sse_format
from app.core.config import Settings, get_settings
from app.core.data_access import DataUnavailable
from app.core.logging import get_logger, log_exception_without_message
from app.core.rate_limit import DEFAULT_RATE_LIMIT, LLM_ROUTE_RATE_LIMIT, limiter
from app.core.request_telemetry import (
    current as current_telemetry,
    finish_request,
    mark_context_unavailable,
    set_history_saved,
    start_request,
)
from app.core.security import require_supabase_user
from app.models.auth import AuthUser
from app.models.chat import ChatStreamErrorEvent, ChatStreamStatusEvent
from app.models.errors import ErrorResponse
from app.models.notes import (
    NOTE_ASK_MAX_CHARS,
    NOTE_CONTENT_MAX_CHARS,
    PASSAGE_MAX_CHARS,
    NoteAiHistoryItem,
    NoteAiHistoryResponse,
    NoteAnalyzeRequest,
    NoteAnalyzeResponse,
    NoteChapterOut,
    NoteListResponse,
    NoteOut,
    NotesAskRequest,
    NotesConfigResponse,
    NotesFeatures,
    NotesLimits,
    NoteUpsertRequest,
)
from app.services.chat_log_service import SOURCE_NOTES, get_recent_turns, log_chat_query
from app.services.llm_usage_service import record_usage_event
from app.services.notes_ask_service import stream_answer_about_passage
from app.services.notes_catalog import (
    NotesCatalog,
    cited_articles,
    get_catalog_async,
    is_valid_chapter,
    suggest_chapter,
)
from app.services.notes_history_service import (
    HISTORY_LIST_MAX,
    HISTORY_TABLE,
    SCOPE_NOTE,
    delete_history_item,
    list_history,
    save_ask,
)
from app.services.notes_service import (
    NOTES_TABLE,
    UNSET,
    NotesPage,
    backfill_derived,
    create_note,
    delete_note,
    get_note,
    list_notes,
    note_text,
    schema_available,
    update_note,
)
from app.services.rag_service import STATUS_READING_QUESTION, RagAnswer

logger = get_logger(__name__)

router = APIRouter(prefix="/api/notes", tags=["notes"])

LIST_PAGE_MAX = 100


def _error(status_code: int, code: str, message: str) -> JSONResponse:
    return JSONResponse(status_code=status_code,
                        content=ErrorResponse(error={"code": code, "message": message}).model_dump())


def _note_out(row: dict[str, Any]) -> NoteOut:
    return NoteOut(**row, suggested_chapter=suggest_chapter(row.get("cited_articles")))


def _invalid_chapter(chapter: str | None, catalog: NotesCatalog | None) -> JSONResponse | None:
    if chapter is None or is_valid_chapter(chapter, catalog):
        return None
    return _error(422, "invalid_chapter",
                  "chapter must be one of the numbers in GET /api/notes/config")


@router.get("/config", response_model=NotesConfigResponse)
@limiter.limit(DEFAULT_RATE_LIMIT)
async def get_notes_config(
    request: Request,
    current_user: AuthUser = Depends(require_supabase_user),
    settings: Settings = Depends(get_settings),
) -> NotesConfigResponse:
    """v2: the BLTTHS chương list (from the corpus, see notes_catalog), which v2 features this
    deployment can serve (migration 0015 applied or not) and the size limits the page enforces."""
    supabase_client = request.app.state.supabase_client
    catalog = await get_catalog_async(request.app.state.qdrant_client, settings.qdrant_collection)

    def probe(table: str, columns: str) -> bool:
        try:
            return schema_available(supabase_client, table, columns)
        except Exception:  # noqa: BLE001 - a failed probe only hides a feature
            log_exception_without_message(logger, "Notes schema probe failed")
            return False

    note_fields, ai_history = await asyncio.gather(
        asyncio.to_thread(probe, NOTES_TABLE, "chapter, search_text, cited_articles"),
        asyncio.to_thread(probe, HISTORY_TABLE, "id"),
    )
    return NotesConfigResponse(
        chapters=[NoteChapterOut(**vars(c)) for c in (catalog.chapters if catalog else [])],
        features=NotesFeatures(chapters=catalog is not None, note_fields=note_fields, ai_history=ai_history),
        limits=NotesLimits(content_max_chars=NOTE_CONTENT_MAX_CHARS, passage_max_chars=PASSAGE_MAX_CHARS,
                           note_ask_max_chars=NOTE_ASK_MAX_CHARS, list_page_max=LIST_PAGE_MAX),
    )


@router.post("/analyze", response_model=NoteAnalyzeResponse)
@limiter.limit(DEFAULT_RATE_LIMIT)
async def analyze_note(
    body: NoteAnalyzeRequest,
    request: Request,
    current_user: AuthUser = Depends(require_supabase_user),
    settings: Settings = Depends(get_settings),
) -> NoteAnalyzeResponse:
    """v2: cited_articles and the chapter suggestion for text that is not saved yet (the editor),
    computed exactly as on save. Code only - no LLM call, nothing stored, nothing logged."""
    catalog = await get_catalog_async(request.app.state.qdrant_client, settings.qdrant_collection)
    if catalog is None:
        return NoteAnalyzeResponse(cited_articles=None, suggested_chapter=None)
    cited = cited_articles(note_text(body.title, body.content), catalog)
    return NoteAnalyzeResponse(cited_articles=cited, suggested_chapter=suggest_chapter(cited))


@router.get("", response_model=NoteListResponse)
@limiter.limit(DEFAULT_RATE_LIMIT)
async def get_notes(
    request: Request,
    q: str | None = Query(default=None, max_length=200),
    chapter: str | None = Query(default=None, max_length=8),
    limit: int | None = Query(default=None, ge=1, le=LIST_PAGE_MAX),
    offset: int = Query(default=0, ge=0, le=10000),
    current_user: AuthUser = Depends(require_supabase_user),
    settings: Settings = Depends(get_settings),
) -> NoteListResponse:
    """Only the caller's notes (filtered by user_id in the query). Without any parameter this is
    the pre-v2 call and returns the notes as before (up to LEGACY_LIST_CAP)."""
    supabase_client = request.app.state.supabase_client
    catalog = await get_catalog_async(request.app.state.qdrant_client, settings.qdrant_collection)

    def read() -> NotesPage:
        backfill_derived(supabase_client, current_user.user_id, catalog)
        return list_notes(supabase_client, current_user.user_id, q=q, chapter=chapter, limit=limit, offset=offset)

    page = await asyncio.to_thread(read)
    return NoteListResponse(notes=[_note_out(n) for n in page.notes], has_more=page.has_more,
                            next_offset=page.next_offset)


@router.get("/{note_id}", response_model=NoteOut)
@limiter.limit(DEFAULT_RATE_LIMIT)
async def get_note_route(
    note_id: uuid.UUID, request: Request, current_user: AuthUser = Depends(require_supabase_user)
) -> NoteOut:
    """v2. Same 404-not-403 ownership pattern as PUT below."""
    note = await asyncio.to_thread(get_note, request.app.state.supabase_client, current_user.user_id, note_id)
    if note is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Note not found")
    return _note_out(note)


@router.post("", response_model=NoteOut, status_code=status.HTTP_201_CREATED)
@limiter.limit(DEFAULT_RATE_LIMIT)
async def create_note_route(
    body: NoteUpsertRequest,
    request: Request,
    current_user: AuthUser = Depends(require_supabase_user),
    settings: Settings = Depends(get_settings),
) -> NoteOut | JSONResponse:
    supabase_client = request.app.state.supabase_client
    catalog = await get_catalog_async(request.app.state.qdrant_client, settings.qdrant_collection)
    if (invalid := _invalid_chapter(body.chapter, catalog)) is not None:
        return invalid
    note = create_note(supabase_client, current_user.user_id, body.title, body.content, body.tag,
                       chapter=body.chapter, catalog=catalog)
    return _note_out(note)


@router.put("/{note_id}", response_model=NoteOut)
@limiter.limit(DEFAULT_RATE_LIMIT)
async def update_note_route(
    note_id: uuid.UUID,
    body: NoteUpsertRequest,
    request: Request,
    current_user: AuthUser = Depends(require_supabase_user),
    settings: Settings = Depends(get_settings),
) -> NoteOut | JSONResponse:
    """SECURITY: ownership is enforced inside update_note (user_id + note_id filtered in the same
    Supabase update query) - a note_id that exists but belongs to a different user 404s exactly
    like one that doesn't exist at all, same 404-not-403 pattern as the conversation routes."""
    supabase_client = request.app.state.supabase_client
    catalog = await get_catalog_async(request.app.state.qdrant_client, settings.qdrant_collection)
    if (invalid := _invalid_chapter(body.chapter, catalog)) is not None:
        return invalid
    chapter = body.chapter if "chapter" in body.model_fields_set else UNSET
    note = update_note(supabase_client, current_user.user_id, note_id, body.title, body.content, body.tag,
                       chapter=chapter, catalog=catalog)
    if note is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Note not found")
    return _note_out(note)


@router.delete("/{note_id}", status_code=status.HTTP_204_NO_CONTENT)
@limiter.limit(DEFAULT_RATE_LIMIT)
async def delete_note_route(
    note_id: uuid.UUID, request: Request, current_user: AuthUser = Depends(require_supabase_user)
) -> None:
    """SECURITY: same 404-not-403 ownership pattern as PUT above - see update_note_route. The
    note's AI history is deleted with it by the database (ON DELETE CASCADE, migration 0015)."""
    supabase_client = request.app.state.supabase_client
    deleted = delete_note(supabase_client, current_user.user_id, note_id)
    if not deleted:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Note not found")


@router.get("/{note_id}/ai-history", response_model=NoteAiHistoryResponse)
@limiter.limit(DEFAULT_RATE_LIMIT)
async def get_note_ai_history(
    note_id: uuid.UUID,
    request: Request,
    limit: int = Query(default=HISTORY_LIST_MAX, ge=1, le=HISTORY_LIST_MAX),
    current_user: AuthUser = Depends(require_supabase_user),
) -> NoteAiHistoryResponse:
    """v2. 404 when the note is not the caller's. available=false before migration 0015."""
    supabase_client = request.app.state.supabase_client
    if await asyncio.to_thread(get_note, supabase_client, current_user.user_id, note_id) is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Note not found")
    items, available = await asyncio.to_thread(list_history, supabase_client, current_user.user_id, note_id, limit)
    return NoteAiHistoryResponse(items=[NoteAiHistoryItem(**i) for i in items], available=available)


@router.delete("/{note_id}/ai-history/{item_id}", status_code=status.HTTP_204_NO_CONTENT)
@limiter.limit(DEFAULT_RATE_LIMIT)
async def delete_note_ai_history_item(
    note_id: uuid.UUID, item_id: uuid.UUID, request: Request,
    current_user: AuthUser = Depends(require_supabase_user),
) -> None:
    """v2. 404 when the item does not exist, is not under this note, or is not the caller's."""
    deleted = await asyncio.to_thread(delete_history_item, request.app.state.supabase_client,
                                      current_user.user_id, note_id, item_id)
    if not deleted:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="History item not found")


@router.post("/ask")
@limiter.limit(LLM_ROUTE_RATE_LIMIT)
async def ask_about_passage(
    body: NotesAskRequest,
    request: Request,
    current_user: AuthUser = Depends(require_supabase_user),
    settings: Settings = Depends(get_settings),
) -> Response:
    """Vở ghi Giai đoạn 2 - ask the AI about a passage the student selected in their notes. SSE, in
    the same event format as POST /api/chat/query: status -> answer_delta -> citations -> done, or
    an `error` event followed by a clean close. All the safety logic lives in
    notes_ask_service.stream_answer_about_passage; this route does auth, rate limiting, SSE
    transport, telemetry and storing the turn, mirroring api/chat.py's query_chat (see its
    docstring for why all I/O runs inside the generator and auth/limits stay outside it).

    The passage is NEVER stored or logged. The stored turn (source='notes') holds the question as
    typed, the answer and its citations; the telemetry lines hold the passage's LENGTH only.

    v2 (docs/vo-ghi/API-CONTRACT.md): with `note_id` the answer is also saved to that note's AI
    history, and scope "note" checks the whole note (read here from the database) instead of a
    selection. That one note read runs BEFORE the stream starts, unlike the rest of the I/O, so
    that a note that is not the caller's is a real 404 and a note over NOTE_ASK_MAX_CHARS a real
    422 `note_too_long`; a request without note_id does no extra I/O, exactly as before."""
    qdrant_client = request.app.state.qdrant_client
    supabase_client = request.app.state.supabase_client

    passage = body.passage or ""
    if body.note_id is not None:
        note = await asyncio.to_thread(get_note, supabase_client, current_user.user_id, body.note_id)
        if note is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Note not found")
        if body.scope == SCOPE_NOTE:
            passage = note_text(note.get("title"), note.get("content") or "")
            if len(passage) > NOTE_ASK_MAX_CHARS:
                return _error(422, "note_too_long",
                              f"The note is longer than {NOTE_ASK_MAX_CHARS} characters - select a part of it.")

    start_request(current_user.user_id, source=SOURCE_NOTES, passage_chars=len(passage))

    conversation_id = body.conversation_id or uuid.uuid4()
    result = RagAnswer(
        answer="", citations=[], related_articles=[], suggested_followups=[],
        is_fallback=False, retrieved_chunks=[], used_academic_reference=False
    )

    async def event_stream() -> AsyncIterator[str]:
        outcome: str = "ok"
        failure: BaseException | None = None
        try:
            yield _sse_format("status", ChatStreamStatusEvent(message=STATUS_READING_QUESTION))

            # Earlier turns of THIS Vở ghi conversation only (source='notes'). A brand-new
            # conversation has none, so the read is skipped. A failed read degrades exactly as on
            # Chat: the answer goes ahead without history and the citations event says so.
            recent_turns: list[dict[str, str]] = []
            context_unavailable = False
            if body.conversation_id is not None:
                try:
                    recent_turns = await asyncio.to_thread(
                        get_recent_turns, supabase_client, current_user.user_id, conversation_id, SOURCE_NOTES
                    )
                except DataUnavailable:
                    context_unavailable = True
                    mark_context_unavailable()

            async for event_name, event_payload in stream_answer_about_passage(
                body.question, passage, conversation_id, settings, qdrant_client, result, recent_turns
            ):
                if event_name == "citations" and context_unavailable:
                    event_payload = event_payload.model_copy(update={"context_unavailable": True})
                yield _sse_format(event_name, event_payload)
        except (asyncio.CancelledError, GeneratorExit):
            outcome = "cancelled"
            raise
        except BaseException as error:  # noqa: BLE001 - same reasoning as api/chat.py's query_chat
            # Type and frames only: the exception's message could quote the passage.
            log_exception_without_message(
                logger, "Notes ask request failed after the response started (conversation_id=%s)", conversation_id)
            outcome, failure = "error", error
            yield _sse_format("error", ChatStreamErrorEvent(
                message="Xin lỗi, đã có lỗi xảy ra khi xử lý câu hỏi. Bạn vui lòng thử lại."
            ))
        finally:
            # The answer is buffered and sent in one piece, so an error before that point leaves
            # result.answer empty and nothing is stored - the student saw no answer either.
            if result.answer:
                set_history_saved(log_chat_query(
                    supabase_client, current_user.user_id, conversation_id, body.question,
                    body.question, result, source=SOURCE_NOTES
                ))
                if body.note_id is not None:
                    save_ask(supabase_client, current_user.user_id, body.note_id, body.scope, body.question,
                             result, conversation_id)
            record_usage_event(supabase_client, current_telemetry(), outcome)
            finish_request(outcome, failure)

    return StreamingResponse(event_stream(), media_type="text/event-stream")
