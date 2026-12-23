import asyncio
import uuid
from collections.abc import AsyncIterator
from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.responses import JSONResponse, Response, StreamingResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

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
    set_path,
    stage,
    start_request,
)
from app.core.security import require_supabase_user
from app.models.auth import AuthUser
from app.models.chat import ChatStreamErrorEvent, ChatStreamStatusEvent
from app.models.errors import ErrorResponse
from app.models.notes import (
    NOTE_ASK_MAX_CHARS,
    NOTE_CHECK_MAX_CHARS,
    NOTE_CONTENT_MAX_CHARS,
    PASSAGE_MAX_CHARS,
    NoteAiHistoryItem,
    NoteAiHistoryResponse,
    NoteAnalyzeRequest,
    NoteAnalyzeResponse,
    NoteChapterOut,
    NoteCheckFlagOut,
    NoteCheckResponse,
    NoteListResponse,
    NoteOut,
    NotePatchRequest,
    NoteQuizDetailResponse,
    NoteQuizListResponse,
    NoteQuizQuestionOut,
    NoteQuizResultOut,
    NoteQuizSubmitRequest,
    NoteQuizSubmitResponse,
    NoteQuizSummaryOut,
    NotesAskRequest,
    NotesConfigResponse,
    NotesFeatures,
    NotesLimits,
    NoteSort,
    NoteUpsertRequest,
)
from app.services.chat_log_service import SOURCE_NOTES, get_recent_turns, log_chat_query
from app.services.llm_usage_service import record_usage_event
from app.services.note_check_repository import (
    CHECKS_TABLE,
    USAGE_LOG_TABLE as CHECK_USAGE_LOG_TABLE,
    NoteCheckSchemaUnavailable,
    count_global_usage_since as count_check_global_usage_since,
    count_user_usage_since as count_check_user_usage_since,
    get_cached_check,
    get_latest_check_for_note,
    log_check_executed,
    upsert_note_check,
)
from app.services.note_check_service import (
    MAX_ARTICLES_PER_CHECK,
    NOTE_CHECK_PROMPT_VERSION,
    NoteCheckGenerationFailed,
    check_note_contradictions,
    compute_note_content_hash,
)
from app.services.note_quiz_repository import (
    QUIZZES_TABLE,
    USAGE_LOG_TABLE,
    NoteQuizSchemaUnavailable,
    count_global_usage_since,
    count_user_usage_since,
    delete_quiz,
    get_quiz,
    insert_quiz,
    list_quizzes_for_note,
    list_quizzes_for_user,
    log_quiz_created,
    save_quiz_submission,
)
from app.services.note_quiz_service import (
    NoteQuizGenerationFailed,
    generate_note_quiz,
    grade_note_quiz,
    load_legal_context_from_qdrant,
    select_note_articles,
    strip_answer_key,
)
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
    NotesPinUnavailable,
    backfill_derived,
    create_note,
    delete_note,
    get_note,
    list_notes,
    note_text,
    patch_note,
    schema_available,
    update_note,
)
from app.services.rag_service import STATUS_READING_QUESTION, RagAnswer

logger = get_logger(__name__)

router = APIRouter(prefix="/api/notes", tags=["notes"])

LIST_PAGE_MAX = 100
QUIZ_LIST_MAX = 50
VIETNAM_TZ = timezone(timedelta(hours=7))
DEFAULT_NOTE_QUIZ_DAILY_USER_LIMIT = 5
DEFAULT_NOTE_QUIZ_GLOBAL_DAILY_LIMIT = 100
DEFAULT_NOTE_CHECK_DAILY_USER_LIMIT = 30
DEFAULT_NOTE_CHECK_GLOBAL_DAILY_LIMIT = 300
NOTE_QUIZ_UNAVAILABLE_TEXT = "Tính năng tạo trắc nghiệm từ ghi chú tạm thời chưa sẵn sàng. Bạn vui lòng thử lại sau."
NOTE_CHECK_UNAVAILABLE_TEXT = "Tính năng kiểm tra đối chiếu ghi chú tạm thời chưa sẵn sàng. Bạn vui lòng thử lại sau."
NOTES_PIN_UNAVAILABLE_TEXT = "Tính năng ghim ghi chú tạm thời chưa sẵn sàng. Bạn vui lòng thử lại sau."


def _error(status_code: int, code: str, message: str) -> JSONResponse:
    return JSONResponse(status_code=status_code,
                        content=ErrorResponse(error={"code": code, "message": message}).model_dump())


def _note_quiz_allowed_emails(settings: Settings) -> frozenset[str]:
    raw = getattr(settings, "note_quiz_allowed_emails", "") or ""
    return frozenset(e.strip().casefold() for e in raw.split(",") if e.strip())


def _is_note_quiz_enabled_for_user(user: AuthUser, settings: Settings) -> bool:
    if not getattr(settings, "note_quiz_enabled", False):
        return False
    allowed = _note_quiz_allowed_emails(settings)
    if not allowed:
        return True
    return (user.email or "").strip().casefold() in allowed


def _require_note_quiz_enabled(user: AuthUser, settings: Settings) -> None:
    if not _is_note_quiz_enabled_for_user(user, settings):
        raise StarletteHTTPException(status_code=status.HTTP_404_NOT_FOUND)


def _note_check_allowed_emails(settings: Settings) -> frozenset[str]:
    raw = getattr(settings, "note_check_allowed_emails", "") or ""
    return frozenset(e.strip().casefold() for e in raw.split(",") if e.strip())


def _is_note_check_enabled_for_user(user: AuthUser, settings: Settings) -> bool:
    if not getattr(settings, "note_check_enabled", False):
        return False
    allowed = _note_check_allowed_emails(settings)
    if not allowed:
        return True
    return (user.email or "").strip().casefold() in allowed


def _require_note_check_enabled(user: AuthUser, settings: Settings) -> None:
    if not _is_note_check_enabled_for_user(user, settings):
        raise StarletteHTTPException(status_code=status.HTTP_404_NOT_FOUND)


def _today_start_utc() -> datetime:
    local = datetime.now(VIETNAM_TZ)
    return local.replace(hour=0, minute=0, second=0, microsecond=0).astimezone(timezone.utc)


def _quiz_summary_out(row: dict[str, Any]) -> NoteQuizSummaryOut:
    return NoteQuizSummaryOut(
        id=str(row["id"]),
        note_id=str(row["note_id"]),
        note_title=row.get("note_title_snapshot"),
        question_count=int(row["question_count"]),
        cited_articles=row.get("cited_articles") or [],
        last_score=row.get("last_score"),
        last_total=row.get("last_total"),
        last_submitted_at=row.get("last_submitted_at"),
        created_at=str(row["created_at"]),
    )


def _quiz_detail_out(row: dict[str, Any]) -> NoteQuizDetailResponse:
    client_questions = [NoteQuizQuestionOut(**q) for q in strip_answer_key(row.get("questions") or [])]
    return NoteQuizDetailResponse(
        id=str(row["id"]),
        note_id=str(row["note_id"]),
        note_title=row.get("note_title_snapshot"),
        question_count=int(row["question_count"]),
        cited_articles=row.get("cited_articles") or [],
        questions=client_questions,
        last_score=row.get("last_score"),
        last_total=row.get("last_total"),
        last_submitted_at=row.get("last_submitted_at"),
        created_at=str(row["created_at"]),
    )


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

    note_quiz_flag = _is_note_quiz_enabled_for_user(current_user, settings)
    note_check_flag = _is_note_check_enabled_for_user(current_user, settings)
    probes: list[tuple[str, str, str]] = [
        ("note_fields", NOTES_TABLE, "chapter, search_text, cited_articles"),
        ("ai_history", HISTORY_TABLE, "id"),
    ]
    if note_quiz_flag:
        probes.extend([
            ("quiz_table", QUIZZES_TABLE, "id"),
            ("quiz_usage", USAGE_LOG_TABLE, "id"),
        ])
    if note_check_flag:
        probes.extend([
            ("check_table", CHECKS_TABLE, "id"),
            ("check_usage", CHECK_USAGE_LOG_TABLE, "id"),
        ])
    probe_results = await asyncio.gather(
        *(asyncio.to_thread(probe, table, columns) for _, table, columns in probes)
    )
    probed = {name: ok for (name, _, _), ok in zip(probes, probe_results)}
    note_fields = bool(probed["note_fields"])
    ai_history = bool(probed["ai_history"])
    note_quiz_ready = bool(note_quiz_flag and probed.get("quiz_table") and probed.get("quiz_usage"))
    note_check_ready = bool(note_check_flag and probed.get("check_table") and probed.get("check_usage"))
    return NotesConfigResponse(
        chapters=[NoteChapterOut(**vars(c)) for c in (catalog.chapters if catalog else [])],
        features=NotesFeatures(
            chapters=catalog is not None,
            note_fields=note_fields,
            ai_history=ai_history,
            note_quiz=note_quiz_ready,
            note_check=note_check_ready,
        ),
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
    sort: NoteSort = Query(default="updated_at"),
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
        return list_notes(supabase_client, current_user.user_id, q=q, chapter=chapter, sort=sort,
                          limit=limit, offset=offset)

    page = await asyncio.to_thread(read)
    return NoteListResponse(notes=[_note_out(n) for n in page.notes], has_more=page.has_more,
                            next_offset=page.next_offset)


# IMPORTANT: Static `/quizzes` MUST stay registered BEFORE `/{note_id}` so FastAPI does not try to
# parse "quizzes" as a UUID note_id.
@router.get("/quizzes", response_model=NoteQuizListResponse)
@limiter.limit(DEFAULT_RATE_LIMIT)
async def list_all_note_quizzes(
    request: Request,
    limit: int = Query(default=QUIZ_LIST_MAX, ge=1, le=QUIZ_LIST_MAX),
    current_user: AuthUser = Depends(require_supabase_user),
    settings: Settings = Depends(get_settings),
) -> NoteQuizListResponse | JSONResponse:
    """B8-1: All practice quizzes generated from this user's study notes (for /quiz and /notes)."""
    _require_note_quiz_enabled(current_user, settings)
    try:
        rows = await asyncio.to_thread(
            list_quizzes_for_user, request.app.state.supabase_client, current_user.user_id, limit
        )
    except NoteQuizSchemaUnavailable:
        return _error(status.HTTP_503_SERVICE_UNAVAILABLE, "note_quiz_unavailable", NOTE_QUIZ_UNAVAILABLE_TEXT)
    return NoteQuizListResponse(quizzes=[_quiz_summary_out(r) for r in rows])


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


@router.patch("/{note_id}", response_model=NoteOut)
@limiter.limit(DEFAULT_RATE_LIMIT)
async def patch_note_route(
    note_id: uuid.UUID,
    body: NotePatchRequest,
    request: Request,
    current_user: AuthUser = Depends(require_supabase_user),
    settings: Settings = Depends(get_settings),
) -> NoteOut | JSONResponse:
    """Partial note update: supports toggling `is_pinned` independently or alongside title, content,
    tag, and chapter. Enforces 404-not-403 ownership and returns 503 `notes_pin_unavailable` if
    pinning is requested before migration 0018 is applied."""
    supabase_client = request.app.state.supabase_client
    fields = body.model_fields_set
    needs_catalog = any(name in fields for name in ("title", "content", "tag", "chapter"))
    catalog = await get_catalog_async(request.app.state.qdrant_client, settings.qdrant_collection) if needs_catalog else None
    if "chapter" in fields and (invalid := _invalid_chapter(body.chapter, catalog)) is not None:
        return invalid
    try:
        note = await asyncio.to_thread(
            patch_note,
            supabase_client,
            current_user.user_id,
            note_id,
            title=body.title if "title" in fields else UNSET,
            content=body.content if "content" in fields else UNSET,
            tag=body.tag if "tag" in fields else UNSET,
            chapter=body.chapter if "chapter" in fields else UNSET,
            is_pinned=body.is_pinned if "is_pinned" in fields else UNSET,
            catalog=catalog,
        )
    except NotesPinUnavailable:
        return _error(status.HTTP_503_SERVICE_UNAVAILABLE, "notes_pin_unavailable", NOTES_PIN_UNAVAILABLE_TEXT)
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


# --- B8-1: Per-note practice quizzes -------------------------------------------------------------

@router.get("/{note_id}/quizzes", response_model=NoteQuizListResponse)
@limiter.limit(DEFAULT_RATE_LIMIT)
async def list_note_quizzes_route(
    note_id: uuid.UUID,
    request: Request,
    limit: int = Query(default=QUIZ_LIST_MAX, ge=1, le=QUIZ_LIST_MAX),
    current_user: AuthUser = Depends(require_supabase_user),
    settings: Settings = Depends(get_settings),
) -> NoteQuizListResponse | JSONResponse:
    _require_note_quiz_enabled(current_user, settings)
    supabase_client = request.app.state.supabase_client
    if await asyncio.to_thread(get_note, supabase_client, current_user.user_id, note_id) is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Note not found")
    try:
        rows = await asyncio.to_thread(list_quizzes_for_note, supabase_client, current_user.user_id, note_id, limit)
    except NoteQuizSchemaUnavailable:
        return _error(status.HTTP_503_SERVICE_UNAVAILABLE, "note_quiz_unavailable", NOTE_QUIZ_UNAVAILABLE_TEXT)
    return NoteQuizListResponse(quizzes=[_quiz_summary_out(r) for r in rows])


@router.post("/{note_id}/quizzes", response_model=NoteQuizDetailResponse, status_code=status.HTTP_201_CREATED)
@limiter.limit(LLM_ROUTE_RATE_LIMIT)
async def create_note_quiz_route(
    note_id: uuid.UUID,
    request: Request,
    current_user: AuthUser = Depends(require_supabase_user),
    settings: Settings = Depends(get_settings),
) -> NoteQuizDetailResponse | JSONResponse:
    """B8-1: Generates a 4-choice practice quiz strictly grounded in the articles cited by this note."""
    _require_note_quiz_enabled(current_user, settings)
    supabase_client = request.app.state.supabase_client
    qdrant_client = request.app.state.qdrant_client
    user_id = current_user.user_id

    note_row = await asyncio.to_thread(get_note, supabase_client, user_id, note_id)
    if note_row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Note not found")

    catalog = await get_catalog_async(qdrant_client, settings.qdrant_collection)
    if catalog is None:
        return _error(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "note_quiz_corpus_unavailable",
            "Không đọc được văn bản điều luật lúc này. Bạn vui lòng thử lại sau.",
        )

    combined = note_text(note_row.get("title"), note_row.get("content") or "")
    selected = select_note_articles(combined, catalog)
    if not selected:
        return _error(
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            "note_no_articles",
            "Ghi chú chưa nhắc tới Điều luật BLTTHS hoặc BLHS nào có trong hệ thống. "
            "Hãy nêu ít nhất 1 Điều luật rồi thử lại.",
        )

    # Fail-closed daily quota check (mirrors mock_trial_usage_log).
    today_utc = _today_start_utc()
    try:
        user_used = await asyncio.to_thread(count_user_usage_since, supabase_client, user_id, today_utc)
        global_used = await asyncio.to_thread(count_global_usage_since, supabase_client, today_utc)
    except (NoteQuizSchemaUnavailable, DataUnavailable):
        logger.warning("Note quiz usage log unreadable (is migration 0017 run?); creation refused")
        return _error(status.HTTP_503_SERVICE_UNAVAILABLE, "note_quiz_unavailable", NOTE_QUIZ_UNAVAILABLE_TEXT)

    user_limit = getattr(settings, "note_quiz_daily_user_limit", DEFAULT_NOTE_QUIZ_DAILY_USER_LIMIT)
    global_limit = getattr(settings, "note_quiz_global_daily_limit", DEFAULT_NOTE_QUIZ_GLOBAL_DAILY_LIMIT)
    if user_used >= user_limit:
        return _error(
            status.HTTP_429_TOO_MANY_REQUESTS,
            "note_quiz_daily_limit",
            f"Mỗi ngày chỉ tạo được tối đa {user_limit} bộ câu hỏi trắc nghiệm từ ghi chú.",
        )
    if global_used >= global_limit:
        logger.warning("Note quiz global daily limit reached")
        return _error(
            status.HTTP_429_TOO_MANY_REQUESTS,
            "note_quiz_global_daily_limit",
            "Hôm nay hệ thống đã tạo đủ số bộ câu hỏi từ ghi chú cho phép. Bạn vui lòng quay lại vào ngày mai.",
        )

    start_request(user_id, source=SOURCE_NOTES, passage_chars=len(combined))
    set_path("notes_quiz")
    outcome, failure = "ok", None
    try:
        with stage("legal_pack"):
            legal_context = await load_legal_context_from_qdrant(selected, settings, qdrant_client)
        if not legal_context.articles:
            outcome = "error"
            return _error(
                status.HTTP_503_SERVICE_UNAVAILABLE,
                "note_quiz_corpus_unavailable",
                "Không tải được toàn văn các Điều luật trong ghi chú. Bạn vui lòng thử lại sau.",
            )
        with stage("quiz_generation"):
            generated = await generate_note_quiz(
                note_text=combined,
                legal_context=legal_context,
                settings=settings,
            )

        def _persist() -> dict[str, Any]:
            saved_row = insert_quiz(
                supabase_client,
                user_id=user_id,
                note_id=note_id,
                note_title_snapshot=note_row.get("title"),
                cited_articles=generated.cited_articles,
                questions=generated.questions,
            )
            try:
                log_quiz_created(supabase_client, user_id)
            except Exception:
                try:
                    delete_quiz(supabase_client, user_id, note_id, uuid.UUID(str(saved_row["id"])))
                except Exception:  # noqa: BLE001
                    pass
                raise
            return saved_row

        stored_row = await asyncio.to_thread(_persist)
        return _quiz_detail_out(stored_row)
    except NoteQuizGenerationFailed as error:
        outcome, failure = "error", error
        return _error(
            status.HTTP_502_BAD_GATEWAY,
            "note_quiz_generation_failed",
            "Chưa tạo được bộ câu hỏi đạt chuẩn kiểm tra điều luật. Bạn vui lòng thử lại.",
        )
    except NoteQuizSchemaUnavailable as error:
        outcome, failure = "error", error
        return _error(status.HTTP_503_SERVICE_UNAVAILABLE, "note_quiz_unavailable", NOTE_QUIZ_UNAVAILABLE_TEXT)
    except asyncio.CancelledError:
        outcome = "cancelled"
        raise
    except Exception as error:  # noqa: BLE001
        log_exception_without_message(logger, "Note quiz generation failed")
        outcome, failure = "error", error
        return _error(
            status.HTTP_502_BAD_GATEWAY,
            "note_quiz_generation_failed",
            "Đã có lỗi xảy ra khi tạo bộ câu hỏi trắc nghiệm. Bạn vui lòng thử lại.",
        )
    finally:
        record_usage_event(supabase_client, current_telemetry(), outcome)
        finish_request(outcome, failure)


@router.get("/{note_id}/quizzes/{quiz_id}", response_model=NoteQuizDetailResponse)
@limiter.limit(DEFAULT_RATE_LIMIT)
async def get_note_quiz_route(
    note_id: uuid.UUID,
    quiz_id: uuid.UUID,
    request: Request,
    current_user: AuthUser = Depends(require_supabase_user),
    settings: Settings = Depends(get_settings),
) -> NoteQuizDetailResponse | JSONResponse:
    _require_note_quiz_enabled(current_user, settings)
    try:
        row = await asyncio.to_thread(get_quiz, request.app.state.supabase_client, current_user.user_id, note_id, quiz_id)
    except NoteQuizSchemaUnavailable:
        return _error(status.HTTP_503_SERVICE_UNAVAILABLE, "note_quiz_unavailable", NOTE_QUIZ_UNAVAILABLE_TEXT)
    if row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Quiz not found")
    return _quiz_detail_out(row)


@router.post("/{note_id}/quizzes/{quiz_id}/submit", response_model=NoteQuizSubmitResponse)
@limiter.limit(DEFAULT_RATE_LIMIT)
async def submit_note_quiz_route(
    note_id: uuid.UUID,
    quiz_id: uuid.UUID,
    body: NoteQuizSubmitRequest,
    request: Request,
    current_user: AuthUser = Depends(require_supabase_user),
    settings: Settings = Depends(get_settings),
) -> NoteQuizSubmitResponse | JSONResponse:
    _require_note_quiz_enabled(current_user, settings)
    supabase_client = request.app.state.supabase_client
    try:
        row = await asyncio.to_thread(get_quiz, supabase_client, current_user.user_id, note_id, quiz_id)
    except NoteQuizSchemaUnavailable:
        return _error(status.HTTP_503_SERVICE_UNAVAILABLE, "note_quiz_unavailable", NOTE_QUIZ_UNAVAILABLE_TEXT)
    if row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Quiz not found")

    try:
        score, total, results, stored_answers = grade_note_quiz(
            row.get("questions") or [],
            [a.model_dump() for a in body.answers],
        )
    except ValueError:
        return _error(
            status.HTTP_400_BAD_REQUEST,
            "note_quiz_invalid_answer",
            "Danh sách câu trả lời không khớp với các câu hỏi của bộ đề này.",
        )

    saved = await asyncio.to_thread(
        save_quiz_submission,
        supabase_client,
        user_id=current_user.user_id,
        note_id=note_id,
        quiz_id=quiz_id,
        score=score,
        total=total,
        answers=stored_answers,
    )
    return NoteQuizSubmitResponse(
        quiz_id=str(quiz_id),
        note_id=str(note_id),
        score=score,
        total=total,
        results=[NoteQuizResultOut(**r) for r in results],
        saved=saved,
    )


@router.delete("/{note_id}/quizzes/{quiz_id}", status_code=status.HTTP_204_NO_CONTENT)
@limiter.limit(DEFAULT_RATE_LIMIT)
async def delete_note_quiz_route(
    note_id: uuid.UUID,
    quiz_id: uuid.UUID,
    request: Request,
    current_user: AuthUser = Depends(require_supabase_user),
    settings: Settings = Depends(get_settings),
) -> Response:
    _require_note_quiz_enabled(current_user, settings)
    try:
        deleted = await asyncio.to_thread(
            delete_quiz, request.app.state.supabase_client, current_user.user_id, note_id, quiz_id
        )
    except NoteQuizSchemaUnavailable:
        return _error(status.HTTP_503_SERVICE_UNAVAILABLE, "note_quiz_unavailable", NOTE_QUIZ_UNAVAILABLE_TEXT)
    if not deleted:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Quiz not found")
    return Response(status_code=status.HTTP_204_NO_CONTENT)


def _check_flags_out(raw_flags: list[dict[str, Any]] | None) -> list[NoteCheckFlagOut]:
    return [NoteCheckFlagOut(**f) for f in (raw_flags or [])]


@router.get("/{note_id}/check", response_model=NoteCheckResponse)
@limiter.limit(DEFAULT_RATE_LIMIT)
async def get_note_check_route(
    note_id: uuid.UUID,
    request: Request,
    current_user: AuthUser = Depends(require_supabase_user),
    settings: Settings = Depends(get_settings),
) -> NoteCheckResponse | JSONResponse:
    """B7: Returns cached contradiction check status (fresh/stale/none) without calling the LLM."""
    _require_note_check_enabled(current_user, settings)
    supabase_client = request.app.state.supabase_client
    user_id = current_user.user_id

    note_row = await asyncio.to_thread(get_note, supabase_client, user_id, note_id)
    if note_row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Note not found")

    combined = note_text(note_row.get("title"), note_row.get("content") or "")
    current_hash = compute_note_content_hash(combined)
    try:
        latest = await asyncio.to_thread(
            get_latest_check_for_note,
            supabase_client,
            user_id=user_id,
            note_id=note_id,
        )
    except NoteCheckSchemaUnavailable:
        return _error(status.HTTP_503_SERVICE_UNAVAILABLE, "note_check_unavailable", NOTE_CHECK_UNAVAILABLE_TEXT)

    if latest is None:
        return NoteCheckResponse(
            status="none",
            note_id=str(note_id),
            content_hash=current_hash,
            prompt_version=NOTE_CHECK_PROMPT_VERSION,
            checked_at=None,
            cited_articles=note_row.get("cited_articles") or [],
            flags=[],
        )

    if (
        latest.get("content_hash") == current_hash
        and latest.get("prompt_version") == NOTE_CHECK_PROMPT_VERSION
    ):
        return NoteCheckResponse(
            status="fresh",
            note_id=str(note_id),
            content_hash=current_hash,
            prompt_version=NOTE_CHECK_PROMPT_VERSION,
            checked_at=str(latest.get("checked_at")) if latest.get("checked_at") else None,
            cited_articles=latest.get("cited_articles") or [],
            flags=_check_flags_out(latest.get("flags")),
        )

    return NoteCheckResponse(
        status="stale",
        note_id=str(note_id),
        content_hash=current_hash,
        prompt_version=NOTE_CHECK_PROMPT_VERSION,
        checked_at=str(latest.get("checked_at")) if latest.get("checked_at") else None,
        cited_articles=note_row.get("cited_articles") or [],
        flags=[],
    )


@router.post("/{note_id}/check", response_model=NoteCheckResponse)
@limiter.limit(LLM_ROUTE_RATE_LIMIT)
async def run_note_check_route(
    note_id: uuid.UUID,
    request: Request,
    current_user: AuthUser = Depends(require_supabase_user),
    settings: Settings = Depends(get_settings),
) -> NoteCheckResponse | JSONResponse:
    """B7: Checks the saved note against its cited BLTTHS/BLHS articles (content-hash cached)."""
    _require_note_check_enabled(current_user, settings)
    supabase_client = request.app.state.supabase_client
    qdrant_client = request.app.state.qdrant_client
    user_id = current_user.user_id

    note_row = await asyncio.to_thread(get_note, supabase_client, user_id, note_id)
    if note_row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Note not found")

    combined = note_text(note_row.get("title"), note_row.get("content") or "")
    if len(combined) > NOTE_CHECK_MAX_CHARS:
        return _error(
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            "note_too_long",
            f"Ghi chú dài quá {NOTE_CHECK_MAX_CHARS:,} ký tự. Hãy rút gọn hoặc tách nhỏ ghi chú rồi thử lại.",
        )

    catalog = await get_catalog_async(qdrant_client, settings.qdrant_collection)
    if catalog is None:
        return _error(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "note_check_corpus_unavailable",
            "Không đọc được văn bản điều luật lúc này. Bạn vui lòng thử lại sau.",
        )

    selected = select_note_articles(combined, catalog, max_articles=MAX_ARTICLES_PER_CHECK)
    if not selected:
        return _error(
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            "note_no_articles",
            "Ghi chú chưa nhắc tới Điều luật BLTTHS hoặc BLHS nào có trong hệ thống. "
            "Hãy nêu ít nhất 1 Điều luật rồi thử lại.",
        )

    current_hash = compute_note_content_hash(combined)
    try:
        cached = await asyncio.to_thread(
            get_cached_check,
            supabase_client,
            user_id=user_id,
            note_id=note_id,
            content_hash=current_hash,
            prompt_version=NOTE_CHECK_PROMPT_VERSION,
        )
    except NoteCheckSchemaUnavailable:
        return _error(status.HTTP_503_SERVICE_UNAVAILABLE, "note_check_unavailable", NOTE_CHECK_UNAVAILABLE_TEXT)

    if cached is not None:
        return NoteCheckResponse(
            status="fresh",
            cached=True,
            note_id=str(note_id),
            content_hash=current_hash,
            prompt_version=NOTE_CHECK_PROMPT_VERSION,
            checked_at=str(cached.get("checked_at")) if cached.get("checked_at") else None,
            cited_articles=cached.get("cited_articles") or [],
            flags=_check_flags_out(cached.get("flags")),
        )

    # Cache miss: fail-closed daily quota check before calling Gemini.
    today_utc = _today_start_utc()
    try:
        user_used = await asyncio.to_thread(count_check_user_usage_since, supabase_client, user_id, today_utc)
        global_used = await asyncio.to_thread(count_check_global_usage_since, supabase_client, today_utc)
    except (NoteCheckSchemaUnavailable, DataUnavailable):
        logger.warning("Note check usage log unreadable (is migration 0019 run?); check refused")
        return _error(status.HTTP_503_SERVICE_UNAVAILABLE, "note_check_unavailable", NOTE_CHECK_UNAVAILABLE_TEXT)

    user_limit = getattr(settings, "note_check_daily_user_limit", DEFAULT_NOTE_CHECK_DAILY_USER_LIMIT)
    global_limit = getattr(settings, "note_check_global_daily_limit", DEFAULT_NOTE_CHECK_GLOBAL_DAILY_LIMIT)
    if user_used >= user_limit:
        return _error(
            status.HTTP_429_TOO_MANY_REQUESTS,
            "note_check_daily_limit",
            f"Mỗi ngày chỉ kiểm tra đối chiếu tối đa {user_limit} lần.",
        )
    if global_used >= global_limit:
        logger.warning("Note check global daily limit reached")
        return _error(
            status.HTTP_429_TOO_MANY_REQUESTS,
            "note_check_global_daily_limit",
            "Hôm nay hệ thống đã dùng hết lượt kiểm tra đối chiếu cho phép. Bạn vui lòng quay lại vào ngày mai.",
        )

    start_request(user_id, source=SOURCE_NOTES, passage_chars=len(combined))
    set_path("notes_check")
    outcome, failure = "ok", None
    try:
        with stage("legal_pack"):
            legal_context = await load_legal_context_from_qdrant(selected, settings, qdrant_client)
        if not legal_context.articles:
            outcome = "error"
            return _error(
                status.HTTP_503_SERVICE_UNAVAILABLE,
                "note_check_corpus_unavailable",
                "Không tải được toàn văn các Điều luật trong ghi chú. Bạn vui lòng thử lại sau.",
            )

        with stage("contradiction_check"):
            checked = await check_note_contradictions(
                note_text=combined,
                legal_context=legal_context,
                settings=settings,
            )

        def _persist() -> dict[str, Any]:
            saved_row = upsert_note_check(
                supabase_client,
                user_id=user_id,
                note_id=note_id,
                content_hash=current_hash,
                prompt_version=checked.prompt_version,
                cited_articles=checked.cited_articles,
                flags=checked.flags,
            )
            log_check_executed(supabase_client, user_id)
            return saved_row

        stored_row = await asyncio.to_thread(_persist)
        return NoteCheckResponse(
            status="fresh",
            cached=False,
            note_id=str(note_id),
            content_hash=current_hash,
            prompt_version=checked.prompt_version,
            checked_at=str(stored_row.get("checked_at")) if stored_row.get("checked_at") else None,
            cited_articles=stored_row.get("cited_articles") or checked.cited_articles,
            flags=_check_flags_out(stored_row.get("flags")),
        )
    except NoteCheckGenerationFailed as error:
        outcome, failure = "error", error
        return _error(
            status.HTTP_502_BAD_GATEWAY,
            "note_check_failed",
            "Chưa đối chiếu được ghi chú với văn bản luật lúc này. Bạn vui lòng thử lại.",
        )
    except NoteCheckSchemaUnavailable as error:
        outcome, failure = "error", error
        return _error(status.HTTP_503_SERVICE_UNAVAILABLE, "note_check_unavailable", NOTE_CHECK_UNAVAILABLE_TEXT)
    except asyncio.CancelledError:
        outcome = "cancelled"
        raise
    except Exception as error:  # noqa: BLE001
        log_exception_without_message(logger, "Note contradiction check failed")
        outcome, failure = "error", error
        return _error(
            status.HTTP_502_BAD_GATEWAY,
            "note_check_failed",
            "Đã có lỗi xảy ra khi đối chiếu ghi chú. Bạn vui lòng thử lại.",
        )
    finally:
        record_usage_event(supabase_client, current_telemetry(), outcome)
        finish_request(outcome, failure)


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
                body.question, passage, conversation_id, settings, qdrant_client, result, recent_turns,
                scope=body.scope,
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
