from __future__ import annotations

import uuid
from typing import Literal

from pydantic import BaseModel, Field, model_validator

from app.models.chat import Citation


# Generous headroom for a real study note, tight enough to block spam-sized payloads.
NOTE_CONTENT_MAX_CHARS = 20000
NoteSort = Literal["updated_at", "created_at", "title"]


class NoteUpsertRequest(BaseModel):
    title: str | None = Field(default=None, max_length=200)
    content: str = Field(min_length=1, max_length=NOTE_CONTENT_MAX_CHARS)
    tag: str | None = Field(default=None, max_length=100)
    # v2 (migration 0015): a BLTTHS chương number from GET /api/notes/config ("VII"), or null to
    # clear it. Leaving the field out of a PUT keeps the stored value (the pre-v2 page never sends
    # it) - see notes_service.update_note.
    chapter: str | None = Field(default=None, max_length=8)


class NotePatchRequest(BaseModel):
    """Partial update for PATCH /api/notes/{note_id}. Allows toggling `is_pinned` on its own or
    alongside title/content/tag/chapter."""
    title: str | None = Field(default=None, max_length=200)
    content: str | None = Field(default=None, min_length=1, max_length=NOTE_CONTENT_MAX_CHARS)
    tag: str | None = Field(default=None, max_length=100)
    chapter: str | None = Field(default=None, max_length=8)
    is_pinned: bool | None = None

    @model_validator(mode="after")
    def _validate_patch(self) -> "NotePatchRequest":
        if not self.model_fields_set:
            raise ValueError("at least one field must be provided")
        if "content" in self.model_fields_set and self.content is None:
            raise ValueError("content cannot be null")
        if "is_pinned" in self.model_fields_set and self.is_pinned is None:
            raise ValueError("is_pinned must be a boolean")
        return self


class CitedArticle(BaseModel):
    document: Literal["BLTTHS", "BLHS"]
    law_version: str | None
    dieu_number: str
    dieu_title: str | None
    chapter: str | None          # BLTTHS chương; null for BLHS


class NoteOut(BaseModel):
    id: str
    title: str | None
    content: str
    tag: str | None
    created_at: str
    updated_at: str
    # v2. null before migration 0015 (and cited_articles null until it has been computed).
    chapter: str | None = None
    cited_articles: list[CitedArticle] | None = None
    # Computed on every read from cited_articles; never stored, never applied automatically.
    suggested_chapter: str | None = None
    # Migration 0018 pin fields; defaults keep pre-0018 rows valid.
    is_pinned: bool = False
    pinned_at: str | None = None


class NoteListResponse(BaseModel):
    notes: list[NoteOut]
    # v2 pagination; a pre-v2 client ignores these.
    has_more: bool = False
    next_offset: int | None = None


class NoteChapterOut(BaseModel):
    number: str
    title: str
    dieu_from: str
    dieu_to: str
    dieu_count: int


class NotesFeatures(BaseModel):
    chapters: bool               # chương list loaded from the corpus
    note_fields: bool            # migration 0015 columns exist (chapter, search, cited_articles)
    ai_history: bool             # migration 0015 history table exists
    note_quiz: bool = False      # B8-1: feature flag enabled for this user and migration 0017 ready
    note_check: bool = False     # B7: feature flag enabled for this user and migration 0019 ready


class NotesLimits(BaseModel):
    content_max_chars: int
    passage_max_chars: int
    note_ask_max_chars: int
    list_page_max: int


class NotesConfigResponse(BaseModel):
    chapters: list[NoteChapterOut]
    features: NotesFeatures
    limits: NotesLimits


class NoteAnalyzeRequest(BaseModel):
    title: str | None = Field(default=None, max_length=200)
    content: str = Field(min_length=1, max_length=NOTE_CONTENT_MAX_CHARS)


class NoteAnalyzeResponse(BaseModel):
    cited_articles: list[CitedArticle] | None
    suggested_chapter: str | None


class NoteAiHistoryItem(BaseModel):
    id: str
    note_id: str
    scope: Literal["selection", "note"]
    question: str
    answer: str
    citations: list[Citation]
    is_fallback: bool
    conversation_id: str | None
    created_at: str


class NoteAiHistoryResponse(BaseModel):
    items: list[NoteAiHistoryItem]
    available: bool


# Vở ghi Giai đoạn 2 - POST /api/notes/ask. Over the limit is a plain 422 (the validation handler
# in core/middleware.py returns a fixed message and never echoes the submitted text back). The page
# counts characters against the same number, so a student never reaches the 422 by typing.
PASSAGE_MAX_CHARS = 3000
# v2 scope "note": the whole note is sent as the passage, so the same ceiling applies (same prompt
# size, embedding input and latency as a selection, all measured at 3000). A longer note gets a
# 422 `note_too_long` and the page asks the student to select the part to check.
NOTE_ASK_MAX_CHARS = PASSAGE_MAX_CHARS


class NotesAskRequest(BaseModel):
    # The selected passage. Sent to the model and then discarded - never stored, never logged.
    # Required for scope "selection"; must be omitted for scope "note" (the server reads the note).
    passage: str | None = Field(default=None, min_length=1, max_length=PASSAGE_MAX_CHARS)
    # Same ceiling as ChatQueryRequest.question.
    question: str = Field(min_length=1, max_length=2000)
    # Omitted (or never seen before) starts a new Vở ghi conversation; Vở ghi conversations live in
    # chat_query_logs with source='notes' and never appear in the Chat sidebar.
    conversation_id: uuid.UUID | None = None
    # v2: the note the question is about. With it, the answer is saved to that note's AI history.
    note_id: uuid.UUID | None = None
    scope: Literal["selection", "note"] = "selection"

    @model_validator(mode="after")
    def _scope_fields(self) -> "NotesAskRequest":
        if self.scope == "selection" and self.passage is None:
            raise ValueError("passage is required for scope 'selection'")
        if self.scope == "note" and (self.note_id is None or self.passage is not None):
            raise ValueError("scope 'note' takes note_id and no passage")
        return self


# --- B8-1: Quizzes generated from a student's study note -----------------------------------------

class NoteQuizQuestionOut(BaseModel):
    """Client-safe view of one generated question: omits mcq_correct, explanation, evidence_quote."""
    question_id: str
    question_text: str
    mcq_options: list[str]
    source_document: Literal["BLTTHS", "BLHS"]
    dieu_number: str


class NoteQuizSummaryOut(BaseModel):
    id: str
    note_id: str
    note_title: str | None
    question_count: int
    cited_articles: list[CitedArticle]
    last_score: int | None
    last_total: int | None
    last_submitted_at: str | None
    created_at: str


class NoteQuizListResponse(BaseModel):
    quizzes: list[NoteQuizSummaryOut]


class NoteQuizDetailResponse(BaseModel):
    id: str
    note_id: str
    note_title: str | None
    question_count: int
    cited_articles: list[CitedArticle]
    questions: list[NoteQuizQuestionOut]
    last_score: int | None
    last_total: int | None
    last_submitted_at: str | None
    created_at: str


class NoteQuizAnswerIn(BaseModel):
    question_id: str = Field(min_length=1, max_length=64)
    selected_option: str = Field(min_length=1, max_length=2000)


class NoteQuizSubmitRequest(BaseModel):
    answers: list[NoteQuizAnswerIn] = Field(min_length=1, max_length=20)


class NoteQuizResultOut(BaseModel):
    question_id: str
    is_correct: bool
    mcq_correct: str
    source_document: Literal["BLTTHS", "BLHS"]
    dieu_number: str
    evidence_quote: str
    explanation: str


class NoteQuizSubmitResponse(BaseModel):
    quiz_id: str
    note_id: str
    score: int
    total: int
    results: list[NoteQuizResultOut]
    saved: bool = True


# --- B7: Contradiction check flags for a student's study note -----------------------------------

NOTE_CHECK_MAX_CHARS = 6000
NoteCheckStatus = Literal["fresh", "stale", "none"]
NoteCheckCategory = Literal[
    "number_or_deadline",
    "authority_or_subject",
    "condition_or_effect",
    "calculation_error",
    "wrong_article",
]


class NoteCheckFlagOut(BaseModel):
    source_document: Literal["BLTTHS", "BLHS"]
    dieu_number: str
    note_excerpt: str
    law_quote: str
    category: NoteCheckCategory
    confidence: Literal["high", "medium"]
    brief_reason: str


class NoteCheckResponse(BaseModel):
    status: NoteCheckStatus
    cached: bool | None = None
    note_id: str
    content_hash: str
    prompt_version: str
    checked_at: str | None = None
    cited_articles: list[CitedArticle] = Field(default_factory=list)
    flags: list[NoteCheckFlagOut] = Field(default_factory=list)
