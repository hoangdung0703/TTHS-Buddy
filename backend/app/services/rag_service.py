"""RAG orchestration for POST /api/chat/query.

Retrieval is tiered by source_type, per requirements.md mục 4 ("Phân biệt rõ nguồn pháp lý
chính thức và nguồn tham khảo học thuật"): legal_text is the mandatory source for anything
that states a legal rule, and academic_reference is a secondary, analytical-only source. The
two are queried unconditionally and independently every time (see requirements.md "BUG PHÁT
HIỆN SAU" note - the old either/or short-circuit skipped academic_reference whenever legal_text
happened to score above threshold, even when that score came from incidental keyword overlap
rather than an answer to the question), each thresholded and labeled on its own, and academic
content never appears in the `citations` field (which is legal-citation-shaped only).
"""
from __future__ import annotations

import asyncio
import json
import os
import random
import re
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

import httpx
from qdrant_client import QdrantClient
from qdrant_client.models import FieldCondition, Filter, MatchValue, Range

from app.core.config import Settings
from app.core.document_display_names import get_display_name
from app.core.logging import get_logger
from app.core import request_telemetry as telemetry
from app.models.chat import (
    ChatStreamAnswerDeltaEvent,
    ChatStreamCitationsEvent,
    ChatStreamDoneEvent,
    ChatStreamGradingEvent,
    ChatStreamStatusEvent,
    ChatStreamSuggestedFollowupsEvent,
    Citation,
    RelatedArticle,
    SuggestedFollowup,
)
from app.prompts.conversational_prompts import (
    EXPLAIN_SIMPLER_SYSTEM_PROMPT,
    GREETING_TEMPLATES,
    NO_PREVIOUS_ANSWER_FOR_EXPLAIN_MESSAGE,
    NO_PREVIOUS_ANSWER_MESSAGE,
    NO_SCENARIO_CONTEXT_MESSAGE,
    NO_SCENARIO_TO_GRADE_MESSAGE,
    SUMMARIZE_SYSTEM_PROMPT,
    build_explain_simpler_prompt,
    build_summarize_prompt,
)
from app.prompts.rag_prompts import (
    ANONYMIZATION_DISCLAIMER,
    ANONYMIZATION_LEAK_FALLBACK_ANSWER,
    HYDE_SYSTEM_PROMPT,
    RERANK_RESPONSE_SCHEMA,
    RERANK_SYSTEM_PROMPT,
    RULE9_GRADING_FEEDBACK_FALLBACK,
    RULE9_VIOLATION_FALLBACK_ANSWER,
    build_hyde_user_prompt,
    build_multi_part_user_prompt,
    build_rerank_user_prompt,
    build_rule9_retry_addendum,
    build_system_prompt,
    build_user_prompt,
    format_academic_context_block,
    format_legal_context_block,
)
from app.services import rag_citation_guard as guard
from app.services.chat_suggestions_service import build_suggested_question
from app.services.gemini_client import embed_query, generate_answer, stream_generate_answer
from app.services.scenario_grading_service import grade_scenario_answer
from app.services.scenario_service import generate_scenario

logger = get_logger(__name__)

# A student typing a question uses standard Vietnamese diacritics (unlike the OCR'd source
# PDFs in ingestion/chunking.py, which needed tolerance for font-glitched "Dieu" spellings) -
# so a plain case-insensitive match on the correctly-accented word is sufficient here.
DIEU_NUMBER_PATTERN = re.compile(r"điều\s+(\d+[a-z]?)", re.IGNORECASE)

# Several ingested legal_text documents number their own Dieu starting from 1 (BLTTHS, BLHS,
# Nghi dinh 250, 2 Thong tu lien tich all have a "Dieu 13" or similar), so an exact dieu_number
# match without a document filter would return every one of them as if they were all equally
# relevant to a question naming a single law - a real bug found via end-to-end browser testing
# (asking about "Dieu 13 Bo luat To tung hinh su" also surfaced Nghi dinh 250's and Thong tu lien
# tich 05's unrelated Dieu 13). Ordered most-specific-first so "Thong tu lien tich 01" is checked
# before a hypothetical looser prefix match, though the two TTLT numbers ("01"/"05") don't
# actually collide with each other here.
LAW_NAME_TO_SOURCE_DOCUMENT: list[tuple[re.Pattern[str], str]] = [
    # "tths" (not "bltths") is the match target on purpose: it matches both the standalone
    # abbreviation "TTHS" (as students commonly write "Bo luat TTHS"/"Luat TTHS") AND "BLTTHS" (a
    # substring of it) with one alternative. The previous pattern here was "blths" (5 letters,
    # missing a "t") - a typo that silently never matched EITHER real spelling ("BLTTHS" is 6
    # letters, "blths" is not a substring of it) - confirmed by direct regex testing before this
    # fix; this is what caused source_document detection to fail for a real reported question
    # ("Bo luat TTHS gom bao nhieu chuong, bao nhieu dieu?" - see requirements.md Phase 3
    # Extension) even though the code "looked" like it should have matched.
    (re.compile(r"bộ luật tố tụng hình sự|tths", re.IGNORECASE), "Bộ luật TTHS.pdf"),
    (re.compile(r"bộ luật hình sự|blhs", re.IGNORECASE), "Văn bản hợp nhất BLHS 2015.pdf"),
    (re.compile(r"nghị định\s*250", re.IGNORECASE), "Nghị định 250_NĐ-CP.pdf"),
    (re.compile(r"thông tư liên tịch\s*05", re.IGNORECASE), "Thông tư liên tịch 05.pdf"),
    (re.compile(r"thông tư liên tịch\s*01", re.IGNORECASE), "Thông tư liên tịch 01_2026 VKSND - BCA - BQP.pdf"),
]

ANALYTICAL_INTENT_KEYWORDS = (
    "tại sao", "vì sao", "ý nghĩa", "phân tích", "giải thích", "bản chất",
    "so sánh", "đánh giá", "quan điểm", "vai trò"
)

# Phase 3 Extension: a question like "Bo luat TTHS gom bao nhieu chuong, bao nhieu dieu?" has no
# single chunk that answers it - it's a structural/counting question about the WHOLE document,
# not a lookup of one provision - so no amount of retrieval tuning fixes it (grounding correctly
# refuses since nothing retrieved actually answers it). Handled as a separate short-circuit intent
# instead: detect it, then count directly against Qdrant (distinct chuong_number/dieu_number for
# the named document) rather than asking the LLM to infer a count from retrieved context (an LLM
# counting from a handful of retrieved chunks would either miscount or fabricate a total).
AGGREGATE_QUERY_PATTERN = re.compile(
    r"(bao nhiêu|tổng số|có mấy|gồm mấy)\s+(chương|điều|khoản)", re.IGNORECASE
)

AGGREGATE_SCROLL_PAGE_SIZE = 1000

# A chuong's chunks are scattered across however many Khoan-split pieces its Dieu happen to need
# (see ingestion/chunking.py LONG_DIEU_CHAR_THRESHOLD) - the largest real chuong in the corpus
# (BLHS Chuong XVIII) has 114 chunks, so this is set well above that to guarantee one scroll call
# sees every chunk of any chuong without needing pagination.
SUGGESTED_FOLLOWUP_CHUONG_SCROLL_LIMIT = 200

# requirements.md "Cải thiện retrieval..." Bước 1 originally widened this pool ONLY for long/
# tình huống questions (len(question) > 250), on the theory that only a long, multi-fact question
# dilutes the embedding enough to push the correct Dieu out of a small top-k. A later real UAT
# case (short multi-turn question, ~190 chars, about a co-defendant discovered mid-trial) showed
# the same failure mode on a SHORT question too: the correct Dieu (280 - "Trả hồ sơ để điều tra bổ
# sung") scored 0.66 (above LEGAL_SCORE_THRESHOLD) but ranked #11, outside a top_k=5 pool - the
# "long question" proxy simply didn't cover this case. Measured empirically (real API, not just
# this one case) before generalizing: applying top_k=25/primary_count=8 to EVERY legal_text
# question (not just long ones) costs +0.058s mean retrieval latency (retrieval already runs
# concurrently with academic_reference and dominated by the embed call, not Qdrant's own top-k
# search cost) and, on the 29-question eval suite, citation exact_match_rate 95%->100% and
# mean_recall 95%->100%, with mean_precision only 77%->75% (2pp, within noise - LEGAL_SCORE_THRESHOLD
# still filters low-relevance chunks and primary_count still caps how many Dieu reach the final
# context/citations either way). No length-based proxy needed - always use the wider pool.
LEGAL_SEMANTIC_TOP_K = 25
LEGAL_PRIMARY_COUNT = 8

# requirements.md "Điều 280 vs Điều 170" investigation: with LEGAL_PRIMARY_COUNT=8 chosen purely by
# score-order distinct-Dieu rank, several near-duplicate administrative Dieu from the SAME source
# document (e.g. Thông tư liên tịch 01/2026's Điều 8/9/14/29, all about khởi tố bị can/nhập tách vụ
# án - topically adjacent to nearly every procedural question) can occupy most of the 8 slots ahead
# of the actually-relevant Dieu from a DIFFERENT document (real case: Điều 280 BLTTHS ranked #9
# distinct-Dieu, one slot past the cap, on ~10-20% of runs depending on minor Query Understanding
# rewrite variance) - confirmed via direct _retrieve_legal debugging: the correct Dieu was in the
# top-25 semantic pool but never reached legal_primary, and legal_related (where it landed instead)
# is NEVER fed into context_blocks/generation, so this was a retrieval-selection bug, not a
# generation "picked the wrong of two co-present Dieu" bug. 3 (not 4) is the smallest cap that
# empirically resolves the reproduced case - see _retrieve_legal for how it's applied.
MAX_PRIMARY_PER_SOURCE_DOCUMENT = 3
LEGAL_RELATED_COUNT = 2

# requirements.md muc A (LLM re-ranking): only worth an extra Gemini call when there's more than
# one distinct Dieu to actually choose between - a single-candidate pool has nothing to reorder.
RERANK_MIN_CANDIDATES = 2
# Candidate snippet length sent to the re-rank prompt - short on purpose (requirements.md muc A:
# "Điều + Khoản liên quan, không cần toàn văn để tiết kiệm token"), just enough for the model to
# judge topical relevance, not a substitute for the full chunk_text used at generation time.
RERANK_SNIPPET_CHARS = 220
# Sort key given to a non-exact candidate the re-rank call didn't return a score for (missing id
# in a malformed response) - sinks it below every candidate that WAS scored (0-10 scale) without
# discarding it outright, so a partial/malformed re-rank response degrades gracefully instead of
# silently dropping a candidate from consideration.
RERANK_MISSING_SCORE_FALLBACK = -1.0

# Latency budget for the two retrieval-stage Gemini calls that have a designed fallback. Both are
# passed straight to httpx as the per-attempt socket timeout, with max_attempts=1 - see
# gemini_client._post_with_retry's docstring for why the bound must live in the blocking call
# rather than in asyncio, and why capping the timeout without also capping the retry count leaves
# a 27s hole.
#
# Chosen from the telemetry of 61 real buffered chat requests:
#
#   hyde     p50 1.30  p90 1.53  p95 1.58  p99 27.84  max 66.45   (2 requests over 2s)
#   rerank   p50 1.94  p90 2.34  p95 2.41  p99 2.87   max  3.15   (0 requests over 4s)
#
# Both distributions are tight and then fall off a cliff. HyDE's p95 is 1.58s, so 4s is ~2.5x p95
# and the ONLY sample it would have cut short is the 66.45s one (1 of 61, 1.6%) - a request that
# cost its student 75.2s in total. Re-rank never once exceeded 3.15s, so 6s is ~2x the observed
# maximum; it is deliberately the looser of the two because re-rank's fallback costs more quality
# (plain similarity ordering, losing the muc A re-ranking entirely) than HyDE's does (embedding
# the question directly, which is simply the pre-HyDE behaviour), so it should be the more
# reluctant of the two to give up. Both samples come from the dev machine - the shape, not the
# absolute values, is what justifies the thresholds.
HYDE_TIMEOUT_SECONDS = 4.0
RERANK_TIMEOUT_SECONDS = 6.0

ACADEMIC_TOP_K = 3
LEGAL_SCORE_THRESHOLD = 0.5
ACADEMIC_SCORE_THRESHOLD = 0.5

# Still used by stream_answer_question below (generation model/CoT addendum selection for long/
# tình huống questions) - retrieval pool width no longer depends on this (see above).
LONG_QUESTION_CHAR_THRESHOLD = 250

# requirements.md "Tăng impact LLM..." fallback step: settings.resolved_complex_chat_model
# (preview-tier, high latency variance - 5s-68s observed) gets this long to produce a first token
# before stream_generate_answer gives up and falls back to the fast/reliable gemini_chat_model -
# picked from the middle of the requested 15-20s range, low enough to cap worst-case latency,
# high enough not to abandon a pro-preview response that was already about to arrive.
LONG_QUESTION_FIRST_TOKEN_TIMEOUT_SECONDS = 18.0

# An academic_reference passage that spans multiple paragraphs (ingestion/chunking.py splits
# academic_reference by paragraph, not by whole subsection - see requirements.md Phase 3) gets
# fragmented into several consecutive chunk_index values, only some of which score high enough
# to land in the top-k semantic hits: the paragraph that states the topic/opens the passage
# scores highest (densest keyword overlap with a broad question), while later paragraphs that
# narrate specific facts (dates, law names) within the SAME passage often score noticeably lower
# and fall out of a small top-k - confirmed by direct reproduction on "lich su phat trien phap
# luat TTHS": the corpus has the full 1975-1988 and 1989-nay periods (chunk_index 23-30 of
# "Giao trinh Luat To tung hinh su"), but ACADEMIC_TOP_K=3 only ever surfaced the opening chunks
# (20-21) - even raising top-k to 20 never surfaced chunk_index 27/29 (they don't score high
# enough on pure semantic similarity despite being textually contiguous with what did score
# high). Bounded window expansion around each real anchor's chunk_index fixes this in a way pure
# top-k tuning structurally cannot, since it goes by document position (guaranteed complete) not
# by semantic score (gappy).
#
# Biased forward-heavy (BACKWARD=2, FORWARD=10) rather than a symmetric window: both reproduced
# cases (this one and "phuong phap dieu chinh" from the same chapter) show the top-scoring anchor
# landing at or near the START of the relevant passage, not its middle/end - the opening sentence
# of a subsection is exactly what's keyword-dense enough to rank highest. A symmetric window
# would waste half its budget re-fetching content already adjacent to the anchor's own opening
# paragraph instead of reaching the continuation that's actually missing.
ACADEMIC_EXPANSION_BACKWARD = 2
ACADEMIC_EXPANSION_FORWARD = 10
# Hard cap on total EXTRA chunks (beyond the original anchors) added across every anchor combined
# - bounds worst-case context growth regardless of how many anchors or how wide the window is.
# ~933 chars/chunk average (see requirements.md) x 12 = ~11k extra chars (~2.8k tokens): enough to
# fully cover one fragmented passage (the reproduced case needs 9 chunks forward of its anchor)
# without letting expansion balloon on every query.
ACADEMIC_EXPANSION_MAX_EXTRA = 12

# Phase 6: how many "next question" chips to surface after an answer, and how many neighbor
# candidates to fetch before filtering out self/already-cited Dieu (fetch a buffer since some
# of the nearest neighbors are typically other Khoan of Dieu already in citations/related).
SUGGESTED_FOLLOWUP_COUNT = 3
SUGGESTED_FOLLOWUP_FETCH_LIMIT = 8

# Progress text for the buffered path, where nothing reaches the client until generation is
# finished and the rule 9 guard has run (requirements.md 2026-10-12: 80.2% of traffic). The guard,
# the event order and the answer itself are untouched - this only replaces a contentless spinner
# with what the server is actually doing.
#
# STATUS_RETRIEVING is emitted for every legal_question. Since docs/rule9-stream (pha 2) every
# legal answer is buffered, so STATUS_CROSS_CHECKING always follows it, and STATUS_RECHECKING
# when the one rule 9 regeneration runs. The short-circuit intents (greeting, out_of_scope, ...)
# emit no status at all - they have an answer already.
# Emitted by the chat route the instant the generator starts, BEFORE query understanding, so the
# very first byte reaches the client in well under a second instead of waiting on two Supabase
# reads plus a Gemini call. Lives here next to the other two so all the progress wording stays in
# one place.
STATUS_READING_QUESTION = "Đang đọc câu hỏi của bạn..."
STATUS_RETRIEVING = "Đang tra cứu luật..."
STATUS_CROSS_CHECKING = "Đang đối chiếu trích dẫn..."
# Shown while the one rule 9 regeneration runs (docs/rule9-stream/THIET-KE.md).
STATUS_RECHECKING = "Đang kiểm lại trích dẫn..."

FALLBACK_ANSWER = (
    "Xin lỗi, tôi không tìm thấy nội dung liên quan trong dữ liệu pháp luật hiện có để trả lời "
    "câu hỏi này."
)

# requirements.md muc C: a fully-repealed Dieu (is_repealed=True - see ingestion/vector_store.py's
# payload docstring) must never be used as a legal_primary/legal_related citation basis regardless
# of similarity score, so every legal_text retrieval query excludes it with this must_not filter.
REPEALED_FILTER_CONDITION = FieldCondition(key="is_repealed", match=MatchValue(value=True))


@dataclass
class RetrievedChunk:
    point_id: str
    score: float | None
    is_exact_match: bool
    payload: dict[str, Any]


@dataclass
class RagAnswer:
    answer: str
    citations: list[Citation]
    related_articles: list[RelatedArticle]
    suggested_followups: list[SuggestedFollowup]
    is_fallback: bool
    retrieved_chunks: list[RetrievedChunk]
    used_academic_reference: bool
    # Hidden rubric for intent=request_scenario (requirements.md "Sinh tình huống minh họa" Lượt
    # 1) - never sent over SSE (see stream_answer_question's docstring), only logged to
    # chat_query_logs for Lượt 2 grading (not built yet). None for every other intent/branch.
    scenario_key_points: list[str] | None = None
    # Rule 9 (docs/rule9-stream/THIET-KE.md): the Dieu numbers the FIRST generated answer cited
    # wrongly (hard findings, by pair). Never sent over SSE, only logged to chat_query_logs.
    # Non-empty with is_fallback=False means the one regeneration rescued the answer; non-empty
    # with is_fallback=True means it fell back. [] = checked and clean. None = no check ran
    # (no generated legal content, or the answer was replaced for another reason first).
    rule9_ungrounded_dieu_numbers: list[str] | None = None
    # requirements.md "Viec 3" Buoc 3 completeness guard: which 1-indexed PHAN labels (of the
    # sub_questions sent to the multi-part branch) never appeared in the generated answer -
    # discovered when the multi-part prompt's fallback model (see stream_generate_answer's
    # fallback_model docstring) was observed silently skipping the first N-2 PHAN of a 5-part
    # answer despite each PHAN having correct, isolated context. A fail-closed guard, same pattern
    # as rule9_ungrounded_dieu_numbers - see
    # _multipart_missing_parts's docstring. None for every branch except the multi-part one
    # (nothing to check); [] means the check ran and every PHAN was present.
    multipart_missing_parts: list[int] | None = None


@dataclass
class RetrievalResult:
    """Output of the retrieval phase, ahead of - and independent from - generation. Split out
    from the old single-shot answer_question (Phase 4) so the SSE path (Phase 4 Extension) can
    emit the "citations" event as soon as this is ready, without waiting for the model to start
    generating."""
    context_blocks: list[str]
    legal_primary: list[RetrievedChunk]
    legal_related: list[RetrievedChunk]
    all_retrieved: list[RetrievedChunk]
    used_academic_reference: bool


def detect_dieu_number(question: str) -> str | None:
    match = DIEU_NUMBER_PATTERN.search(question)
    return match.group(1) if match else None


def detect_source_document(question: str) -> str | None:
    """Returns the source_document the question names explicitly (e.g. "Bo luat To tung hinh
    su", "Nghi dinh 250"), or None if it doesn't name one - callers should fall back to
    unscoped retrieval in that case rather than guessing."""
    for pattern, source_document in LAW_NAME_TO_SOURCE_DOCUMENT:
        if pattern.search(question):
            return source_document
    return None


def is_analytical_question(question: str) -> bool:
    lowered = question.lower()
    return any(keyword in lowered for keyword in ANALYTICAL_INTENT_KEYWORDS)


def is_aggregate_structure_question(question: str) -> bool:
    return bool(AGGREGATE_QUERY_PATTERN.search(question))


def _dieu_sort_key(dieu_number: str) -> tuple[int, str]:
    match = re.match(r"(\d+)([a-z]*)", dieu_number)
    if not match:
        return (0, dieu_number)
    return (int(match.group(1)), match.group(2))


def count_chuong_and_dieu(client: QdrantClient, collection: str,
                          source_document: str) -> tuple[int, int, str | None]:
    """Counts distinct chuong_number and dieu_number for one legal_text document by scrolling
    every one of its chunks - not a similarity search, since an aggregate/structural question has
    no single "most relevant" chunk to rank against. law_version is read off whichever chunk
    happens to be seen first (every chunk of one document carries the same law_version)."""
    chuong_numbers: set[str] = set()
    dieu_numbers: set[str] = set()
    law_version: str | None = None
    scroll_filter = Filter(must=[
        FieldCondition(key="source_type", match=MatchValue(value="legal_text")),
        FieldCondition(key="source_document", match=MatchValue(value=source_document)),
    ])

    offset = None
    while True:
        points, offset = client.scroll(
            collection_name=collection,
            scroll_filter=scroll_filter,
            limit=AGGREGATE_SCROLL_PAGE_SIZE,
            offset=offset,
            with_payload=["chuong_number", "dieu_number", "law_version"],
            with_vectors=False,
        )
        for point in points:
            payload = point.payload or {}
            if payload.get("chuong_number"):
                chuong_numbers.add(payload["chuong_number"])
            if payload.get("dieu_number"):
                dieu_numbers.add(payload["dieu_number"])
            if law_version is None and payload.get("law_version"):
                law_version = payload["law_version"]
        if offset is None:
            break

    return len(chuong_numbers), len(dieu_numbers), law_version


def build_aggregate_structure_answer(source_document: str, law_version: str | None,
                                      chuong_count: int, dieu_count: int) -> str:
    display_name = law_version or get_display_name(source_document)
    if chuong_count > 0:
        body = f"Theo dữ liệu đã được nạp vào hệ thống, {display_name} gồm {chuong_count} chương và {dieu_count} điều."
    else:
        body = (
            f"Theo dữ liệu đã được nạp vào hệ thống, {display_name} không được chia thành các "
            f"chương và gồm {dieu_count} điều."
        )
    note = (
        " Lưu ý: đây là số liệu đếm trực tiếp từ dữ liệu văn bản đã được nạp vào hệ thống (ingest), "
        "không phải trích dẫn từ một Điều/Khoản cụ thể, và có thể lệch nếu văn bản đã có sửa đổi, "
        "bổ sung sau thời điểm dữ liệu được nạp."
    )
    return body + note


def build_repealed_dieu_answer(dieu_number: str, source_document: str, repealed_note: str | None) -> str:
    display_name = get_display_name(source_document)
    note = repealed_note or "Điều này đã bị bãi bỏ, chưa xác định rõ văn bản/ngày hiệu lực thay thế."
    return (
        f"Điều {dieu_number} {display_name} đã bị bãi bỏ, không còn là căn cứ pháp luật hiện hành. {note} "
        "Bạn có thể hỏi về văn bản thay thế nếu văn bản đó đã có trong dữ liệu của hệ thống."
    )


def _retrieve_legal_exact(client: QdrantClient, collection: str, dieu_number: str,
                           source_document: str | None) -> list[RetrievedChunk]:
    must_conditions = [
        FieldCondition(key="source_type", match=MatchValue(value="legal_text")),
        FieldCondition(key="dieu_number", match=MatchValue(value=dieu_number)),
    ]
    if source_document:
        must_conditions.append(FieldCondition(key="source_document", match=MatchValue(value=source_document)))

    points, _ = client.scroll(
        collection_name=collection,
        scroll_filter=Filter(must=must_conditions, must_not=[REPEALED_FILTER_CONDITION]),
        limit=10,
        with_payload=True,
    )
    return [RetrievedChunk(point_id=str(p.id), score=None, is_exact_match=True, payload=p.payload)
            for p in points]


def _retrieve_repealed_dieu(client: QdrantClient, collection: str, dieu_number: str,
                             source_document: str | None) -> RetrievedChunk | None:
    """requirements.md muc C ("dung metadata is_repealed de bao ve chu dong"): mirrors
    _retrieve_legal_exact's filter but INVERTED (must is_repealed=True instead of must_not) - a
    direct question naming a fully-repealed Dieu (e.g. "Dieu 63 Luat To chuc TAND") must never
    silently fall through to ordinary semantic retrieval (which would either find nothing, or
    worse, surface a topically-similar but different Dieu) - it needs its own explicit "this Dieu
    was abolished" answer instead of citing stale content as if it were current law."""
    must_conditions = [
        FieldCondition(key="source_type", match=MatchValue(value="legal_text")),
        FieldCondition(key="dieu_number", match=MatchValue(value=dieu_number)),
        REPEALED_FILTER_CONDITION,
    ]
    if source_document:
        must_conditions.append(FieldCondition(key="source_document", match=MatchValue(value=source_document)))

    points, _ = client.scroll(
        collection_name=collection,
        scroll_filter=Filter(must=must_conditions),
        limit=1,
        with_payload=True,
    )
    if not points:
        return None
    return RetrievedChunk(point_id=str(points[0].id), score=None, is_exact_match=True, payload=points[0].payload)


def _retrieve_semantic(client: QdrantClient, collection: str, vector: list[float], source_type: str,
                        limit: int) -> list[RetrievedChunk]:
    # is_repealed only ever appears on legal_text chunks (see ingestion/vector_store.py), but the
    # must_not is scoped to that source_type anyway so an academic_reference call never carries a
    # filter condition that has nothing to do with it.
    query_filter_conditions = [FieldCondition(key="source_type", match=MatchValue(value=source_type))]
    must_not = [REPEALED_FILTER_CONDITION] if source_type == "legal_text" else []
    result = client.query_points(
        collection_name=collection,
        query=vector,
        query_filter=Filter(must=query_filter_conditions, must_not=must_not),
        limit=limit,
        with_payload=True,
    )
    return [RetrievedChunk(point_id=str(p.id), score=p.score, is_exact_match=False, payload=p.payload)
            for p in result.points]


def _dedup_by_point_id(chunks: list[RetrievedChunk]) -> list[RetrievedChunk]:
    seen: set[str] = set()
    deduped: list[RetrievedChunk] = []
    for chunk in chunks:
        if chunk.point_id in seen:
            continue
        seen.add(chunk.point_id)
        deduped.append(chunk)
    return deduped


def _dedup_by_dieu_number(chunks: list[RetrievedChunk],
                           exclude_keys: set[tuple[str, str | None]]) -> list[RetrievedChunk]:
    seen: set[tuple[str, str | None]] = set(exclude_keys)
    deduped: list[RetrievedChunk] = []
    for chunk in chunks:
        key = (chunk.payload["dieu_number"], chunk.payload["law_version"])
        if key in seen:
            continue
        seen.add(key)
        deduped.append(chunk)
    return deduped


def _build_citations(chunks: list[RetrievedChunk]) -> list[Citation]:
    """A long Dieu is split into several Khoan chunks (see ingestion/chunking.py), which share
    the same dieu_number + law_version - dedup on that pair so the citations list doesn't show
    the same Dieu multiple times just because several of its Khoan were retrieved."""
    seen: set[tuple[str, str | None]] = set()
    citations: list[Citation] = []
    for chunk in chunks:
        key = (chunk.payload["dieu_number"], chunk.payload["law_version"])
        if key in seen:
            continue
        seen.add(key)
        citations.append(Citation(dieu_number=chunk.payload["dieu_number"], dieu_title=chunk.payload["dieu_title"],
                                   law_version=chunk.payload["law_version"]))
    return citations


def _build_related_articles(chunks: list[RetrievedChunk]) -> list[RelatedArticle]:
    seen: set[tuple[str, str | None]] = set()
    related: list[RelatedArticle] = []
    for chunk in chunks:
        key = (chunk.payload["dieu_number"], chunk.payload["law_version"])
        if key in seen:
            continue
        seen.add(key)
        related.append(RelatedArticle(dieu_number=chunk.payload["dieu_number"], dieu_title=chunk.payload["dieu_title"]))
    return related


def _same_chuong_followups(client: QdrantClient, collection: str, top_chunk: RetrievedChunk,
                            seen_keys: set[tuple[str, str | None]]) -> list[SuggestedFollowup]:
    """Now that chuong_number is real ingested metadata (Phase 3 Extension - see
    requirements.md), an exact Qdrant filter on it is strictly more precise than vector
    similarity for "other Dieu in the same chapter" - similarity can surface a topically related
    Dieu from a different chuong (the old accepted-limitation), while this can't, by
    construction. Ordered by NUMERIC PROXIMITY to the cited Dieu (not plain ascending order) -
    a large chuong (e.g. BLHS Chuong XVIII has 70 Dieu) would otherwise always surface its first
    few Dieu regardless of which one was actually cited, instead of the functionally-related
    neighbors right around it (Vietnamese legal drafting groups a role's Dieu consecutively, e.g.
    Tham phan/Tham tra vien/Thu ky Toa an sit right next to each other - see the Dieu 45 test)."""
    chuong_number = top_chunk.payload.get("chuong_number")
    if not chuong_number:
        return []

    points, _ = client.scroll(
        collection_name=collection,
        scroll_filter=Filter(must=[
            FieldCondition(key="source_type", match=MatchValue(value="legal_text")),
            FieldCondition(key="source_document", match=MatchValue(value=top_chunk.payload["source_document"])),
            FieldCondition(key="chuong_number", match=MatchValue(value=chuong_number)),
        ]),
        limit=SUGGESTED_FOLLOWUP_CHUONG_SCROLL_LIMIT,
        with_payload=True,
    )

    top_dieu_number, _ = _dieu_sort_key(top_chunk.payload["dieu_number"])

    def proximity_key(point) -> tuple[int, tuple[int, str]]:  # noqa: ANN001 - qdrant ScoredPoint/Record
        dieu_key = _dieu_sort_key(point.payload["dieu_number"])
        return (abs(dieu_key[0] - top_dieu_number), dieu_key)

    followups: list[SuggestedFollowup] = []
    for point in sorted(points, key=proximity_key):
        key = (point.payload["dieu_number"], point.payload["law_version"])
        if key in seen_keys:
            continue
        seen_keys.add(key)
        followups.append(SuggestedFollowup(
            dieu_number=point.payload["dieu_number"],
            suggested_question=build_suggested_question(point.payload["dieu_title"] or ""),
        ))
        if len(followups) == SUGGESTED_FOLLOWUP_COUNT:
            break

    return followups


def _vector_similarity_followups(client: QdrantClient, collection: str, top_chunk: RetrievedChunk,
                                  seen_keys: set[tuple[str, str | None]],
                                  remaining_count: int) -> list[SuggestedFollowup]:
    """Fallback for when the same-chuong filter can't fill all slots (e.g. this Dieu's chuong has
    too few other Dieu, or the document has no Chuong structure at all - see requirements.md).
    Reuses the just-cited chunk's own stored vector (no re-embedding)."""
    records = client.retrieve(collection_name=collection, ids=[top_chunk.point_id], with_vectors=True)
    if not records or records[0].vector is None:
        return []

    result = client.query_points(
        collection_name=collection,
        query=records[0].vector,
        query_filter=Filter(must=[
            FieldCondition(key="source_type", match=MatchValue(value="legal_text")),
            FieldCondition(key="source_document", match=MatchValue(value=top_chunk.payload["source_document"])),
        ]),
        limit=SUGGESTED_FOLLOWUP_FETCH_LIMIT,
        with_payload=True,
    )

    followups: list[SuggestedFollowup] = []
    for point in result.points:
        if str(point.id) == top_chunk.point_id:
            continue
        key = (point.payload["dieu_number"], point.payload["law_version"])
        if key in seen_keys:
            continue
        seen_keys.add(key)
        followups.append(SuggestedFollowup(
            dieu_number=point.payload["dieu_number"],
            suggested_question=build_suggested_question(point.payload["dieu_title"] or ""),
        ))
        if len(followups) == remaining_count:
            break

    return followups


def _build_suggested_followups(client: QdrantClient, collection: str, top_chunk: RetrievedChunk,
                                cited_dieu_numbers: set[tuple[str, str | None]]) -> list[SuggestedFollowup]:
    seen_keys = set(cited_dieu_numbers)
    seen_keys.add((top_chunk.payload["dieu_number"], top_chunk.payload["law_version"]))

    followups = _same_chuong_followups(client, collection, top_chunk, seen_keys)

    if len(followups) < SUGGESTED_FOLLOWUP_COUNT:
        followups += _vector_similarity_followups(
            client, collection, top_chunk, seen_keys, SUGGESTED_FOLLOWUP_COUNT - len(followups)
        )

    return followups


def _rerank_legal_candidates(question: str, non_exact_candidates: list[RetrievedChunk],
                              settings: Settings) -> dict[tuple[str, str | None], float]:
    """requirements.md muc A (LLM re-ranking): dedupes `non_exact_candidates` (chunk-level,
    score-ordered - may contain several Khoan chunks of the same Dieu) down to ONE row per
    distinct (dieu_number, law_version) BEFORE sending to the model - this is what fixes the "Dieu
    15 has 5 Khoan chunks and eats 5 of the raw top-25 pool slots" crowding problem HyDE's own
    diagnostic surfaced (see requirements.md muc B, tinhhuong-q4 case): a multi-Khoan Dieu now
    competes as ONE candidate, not as many, so it can no longer win purely by chunk count. The
    snippet sent per candidate is the single highest-scored chunk's own text, truncated to
    RERANK_SNIPPET_CHARS - short by design (requirements.md muc A: "không cần toàn văn để tiết
    kiệm token"), just enough signal for a relevance judgment, not a substitute for the full
    chunk_text used later at generation time.

    Reads the question the student actually asked (never the HyDE passage - see RERANK_SYSTEM_PROMPT's
    docstring) alongside each candidate and asks for a real 0-10 relevance judgment, meant to catch
    exactly the failure cosine similarity can't: high surface lexical overlap with the question but
    the wrong governing rule (the Dieu 165/110 crowding diagnostic case).

    Returns {} on ANY failure (API error, malformed JSON, schema violation) - the caller then keeps
    the original similarity-score ordering entirely unchanged (see _retrieve_legal's sort_key),
    same "degrade gracefully instead of breaking the request" contract as _generate_hyde_passage."""
    candidates_by_key: dict[tuple[str, str | None], dict] = {}
    id_to_key: dict[int, tuple[str, str | None]] = {}
    for chunk in non_exact_candidates:
        key = (chunk.payload["dieu_number"], chunk.payload["law_version"])
        if key in candidates_by_key:
            continue
        candidate_id = len(candidates_by_key) + 1
        id_to_key[candidate_id] = key
        candidates_by_key[key] = {
            "id": candidate_id, "dieu_number": chunk.payload["dieu_number"],
            "dieu_title": chunk.payload["dieu_title"],
            "source_document": get_display_name(chunk.payload["source_document"]),
            "snippet": chunk.payload["chunk_text"][:RERANK_SNIPPET_CHARS],
        }

    if len(candidates_by_key) < RERANK_MIN_CANDIDATES:
        return {}

    try:
        response_text = generate_answer(
            RERANK_SYSTEM_PROMPT, build_rerank_user_prompt(question, list(candidates_by_key.values())),
            settings, response_json=True, response_schema=RERANK_RESPONSE_SCHEMA,
            timeout=RERANK_TIMEOUT_SECONDS, max_attempts=1
        )
        parsed = json.loads(response_text)
        scores: dict[tuple[str, str | None], float] = {}
        for entry in parsed["scores"]:
            key = id_to_key.get(int(entry["id"]))
            if key is not None:
                scores[key] = float(entry["relevance_score"])
        return scores
    except httpx.TimeoutException:
        # Expected and handled, so logged WITHOUT a traceback - a timeout here is a budget
        # decision, not a defect, and a full stack trace per occurrence would bury the real
        # exceptions this same handler still reports below.
        logger.warning("LLM re-ranking exceeded its %ss budget - falling back to plain "
                        "similarity-score ordering", RERANK_TIMEOUT_SECONDS)
        telemetry.add_fallback_reason("rerank:timeout")
        return {}
    except Exception:
        logger.exception("LLM re-ranking failed - falling back to plain similarity-score ordering")
        telemetry.add_fallback_reason("rerank:error")
        return {}


def _merge_semantic_pools(pool_a: list[RetrievedChunk], pool_b: list[RetrievedChunk]) -> list[RetrievedChunk]:
    """requirements.md "Union pool": merges two top-K semantic result sets (e.g. one fetched
    against the HyDE vector, one against the raw-question vector) by point_id, keeping whichever
    instance scored higher when a chunk appears in both - a chunk found by either search is a
    legitimate candidate, and if both found it, its better-supported score should win. Returns the
    union sorted by score descending, same ordering convention _retrieve_semantic's raw Qdrant
    results already have."""
    by_point_id: dict[str, RetrievedChunk] = {}
    for chunk in pool_a + pool_b:
        existing = by_point_id.get(chunk.point_id)
        if existing is None or (chunk.score or 0.0) > (existing.score or 0.0):
            by_point_id[chunk.point_id] = chunk
    return sorted(by_point_id.values(), key=lambda c: c.score or 0.0, reverse=True)


def _retrieve_legal(client: QdrantClient, collection: str, question: str,
                     semantic_chunks: list[RetrievedChunk],
                     settings: Settings) -> tuple[list[RetrievedChunk], list[RetrievedChunk]]:
    """Returns (primary_chunks, related_chunks). Exact Dieu-number matches (if the question names
    one) always take priority over semantic search results for the primary slots.

    `semantic_chunks` is the already-fetched legal_text candidate pool (see retrieve_context's
    "Union pool" comment for why it's fetched by the caller against TWO vectors and merged, not a
    single vector fetched inside this function) - LEGAL_SEMANTIC_TOP_K/LEGAL_PRIMARY_COUNT still
    govern how wide each underlying fetch was and how many Dieu ultimately reach legal_primary,
    see those constants' comment for why a length-based proxy for "does this question need a wider
    pool" was tried first and replaced. Exact-match and academic_reference retrieval are
    untouched - only the legal_text semantic branch is affected by pool width.
    """
    dieu_number = detect_dieu_number(question)
    source_document = detect_source_document(question) if dieu_number else None
    exact_chunks = _retrieve_legal_exact(client, collection, dieu_number, source_document) if dieu_number else []

    merged = _dedup_by_point_id(exact_chunks + semantic_chunks)
    above_threshold = [c for c in merged if c.is_exact_match or (c.score or 0.0) >= LEGAL_SCORE_THRESHOLD]

    # requirements.md muc A: re-order the non-exact candidates by LLM-judged relevance instead of
    # raw similarity score - exact-Dieu matches are excluded from re-ranking and always keep first
    # priority (see _retrieve_legal_exact's own precedence, unchanged). A candidate missing from
    # the re-rank result (call failed, or fewer than RERANK_MIN_CANDIDATES to begin with) falls
    # back to RERANK_MISSING_SCORE_FALLBACK, and an EMPTY rerank_scores dict (whole call failed)
    # makes every non-exact candidate tie on the re-rank key, so the stable sort's tertiary key
    # (original similarity score) reconstructs the exact pre-A ordering - a no-op fallback, not a
    # degraded one.
    non_exact = [c for c in above_threshold if not c.is_exact_match]
    with telemetry.stage("rerank"):
        rerank_scores = _rerank_legal_candidates(question, non_exact, settings)

    def _sort_key(chunk: RetrievedChunk) -> tuple[int, float, float]:
        if chunk.is_exact_match:
            return (1, 0.0, 0.0)
        key = (chunk.payload["dieu_number"], chunk.payload["law_version"])
        return (0, rerank_scores.get(key, RERANK_MISSING_SCORE_FALLBACK), chunk.score or 0.0)

    ordered = sorted(above_threshold, key=_sort_key, reverse=True)

    # Group by (dieu_number, law_version) rather than slicing the flat chunk list, so a long
    # Dieu split into several Khoan chunks (see ingestion/chunking.py) counts as ONE Dieu
    # towards primary_count instead of eating multiple primary slots with itself.
    #
    # Diversity-aware selection (see MAX_PRIMARY_PER_SOURCE_DOCUMENT's comment): still walk
    # `ordered` in the SAME order as before (a single source's own internal ranking - now re-rank
    # order rather than raw similarity order, see muc A above - is untouched), but once a
    # source_document has filled its per-source cap, further Dieu from that SAME source are
    # deferred rather than immediately consuming a primary slot - giving a competitive Dieu from a
    # DIFFERENT source room to be picked up first. Deferred keys backfill any slots still empty
    # after one full pass, so a question that genuinely has no competing source in the pool (e.g.
    # asking broadly about one specific Thông tư/Nghị định) still fills up to LEGAL_PRIMARY_COUNT
    # instead of being short-changed by a cap with nothing to trade off against - the cap is a
    # tie-breaker among competing sources, not a hard ceiling.
    primary_keys_ordered: list[tuple[str, str | None]] = []
    deferred_keys: list[tuple[str, str | None]] = []
    seen_keys: set[tuple[str, str | None]] = set()
    source_counts: dict[str, int] = {}
    for chunk in ordered:
        key = (chunk.payload["dieu_number"], chunk.payload["law_version"])
        if key in seen_keys:
            continue
        seen_keys.add(key)
        source_document = chunk.payload["source_document"]
        if (len(primary_keys_ordered) < LEGAL_PRIMARY_COUNT
                and source_counts.get(source_document, 0) < MAX_PRIMARY_PER_SOURCE_DOCUMENT):
            primary_keys_ordered.append(key)
            source_counts[source_document] = source_counts.get(source_document, 0) + 1
        else:
            deferred_keys.append(key)
    if len(primary_keys_ordered) < LEGAL_PRIMARY_COUNT:
        primary_keys_ordered.extend(deferred_keys[:LEGAL_PRIMARY_COUNT - len(primary_keys_ordered)])
    primary_keys = set(primary_keys_ordered[:LEGAL_PRIMARY_COUNT])

    primary = [c for c in ordered
               if (c.payload["dieu_number"], c.payload["law_version"]) in primary_keys]
    remaining = [c for c in ordered
                 if (c.payload["dieu_number"], c.payload["law_version"]) not in primary_keys]
    related = _dedup_by_dieu_number(remaining, primary_keys)[:LEGAL_RELATED_COUNT]

    return primary, related


def _expand_academic_neighbors(client: QdrantClient, collection: str,
                                anchors: list[RetrievedChunk]) -> list[RetrievedChunk]:
    """For each anchor academic_reference chunk, pulls in nearby chunk_index neighbors from the
    SAME source_document (see ACADEMIC_EXPANSION_* constants for why forward-biased and bounded)
    to fill in a paragraph-fragmented passage a small top-k would otherwise only partially
    surface. An anchor with an isolated chunk_index (nothing else nearby in the corpus - e.g. a
    stray bibliography-entry chunk far from any real passage) simply yields no neighbors, so this
    never manufactures context that isn't already position-adjacent to a real semantic hit."""
    seen_keys = {(a.payload["source_document"], a.payload["chunk_index"]) for a in anchors}
    extra: list[RetrievedChunk] = []

    for anchor in anchors:
        chunk_index = anchor.payload.get("chunk_index")
        if chunk_index is None:
            continue

        points, _ = client.scroll(
            collection_name=collection,
            scroll_filter=Filter(must=[
                FieldCondition(key="source_type", match=MatchValue(value="academic_reference")),
                FieldCondition(key="source_document", match=MatchValue(value=anchor.payload["source_document"])),
                FieldCondition(key="chunk_index", range=Range(
                    gte=chunk_index - ACADEMIC_EXPANSION_BACKWARD, lte=chunk_index + ACADEMIC_EXPANSION_FORWARD
                )),
            ]),
            limit=ACADEMIC_EXPANSION_BACKWARD + ACADEMIC_EXPANSION_FORWARD + 1,
            with_payload=True,
        )
        for point in points:
            key = (point.payload["source_document"], point.payload["chunk_index"])
            if key in seen_keys:
                continue
            seen_keys.add(key)
            extra.append(RetrievedChunk(point_id=str(point.id), score=None, is_exact_match=False,
                                         payload=point.payload))
            if len(extra) == ACADEMIC_EXPANSION_MAX_EXTRA:
                return extra

    return extra


def _retrieve_academic(client: QdrantClient, collection: str, vector: list[float]) -> list[RetrievedChunk]:
    chunks = _retrieve_semantic(client, collection, vector, "academic_reference", ACADEMIC_TOP_K)
    anchors = [c for c in chunks if (c.score or 0.0) >= ACADEMIC_SCORE_THRESHOLD]
    if not anchors:
        return anchors

    neighbors = _expand_academic_neighbors(client, collection, anchors)
    combined = anchors + neighbors
    combined.sort(key=lambda c: (c.payload["source_document"], c.payload["chunk_index"]))
    return combined


def _is_fallback_answer(answer_text: str) -> bool:
    return "không tìm thấy nội dung liên quan" in answer_text.lower()


def _answer_leaks_real_name(answer_text: str, anonymized_names: list[str]) -> bool:
    """requirements.md muc C's absolute constraint (never repeat the real name, even indirectly)
    is enforced at two independent layers: RAG_ANONYMIZATION_ADDENDUM (instruction-level) and this
    check (code-level, fail-closed) - a plain case-insensitive substring match against every name
    query_understanding_service flagged as replaced is a blunt tool, but it's a reliable one for
    the concrete failure mode this guards against (the model recognizing and volunteering the real
    name/nickname despite being told not to), and false positives here only cost a safe generic
    fallback answer rather than ever letting a real name pass through."""
    lowered = answer_text.lower()
    return any(name.lower() in lowered for name in anonymized_names if name)


# Replacement text for a Dieu a student-written passage mentions that is not grounded by pair -
# see rag_citation_guard.mask_unverified_citations (Vở ghi).
UNVERIFIED_PASSAGE_DIEU_PLACEHOLDER = "[một Điều do bạn tự ghi, chưa được xác thực]"

# docs/rule9-stream/THIET-KE.md (pha 2). Rule 9 for every answer that shows law to the student:
# check by (văn bản, Điều) pair -> on a hard finding, look up the BLTTHS/BLHS pairs the corpus has
# (exact Qdrant lookup, no LLM call), add them to the context, regenerate ONCE -> check again ->
# fall back if anything hard remains. The per-request cost is bounded by these two constants.
RULE9_MAX_SUPPLEMENT = 4
RULE9_MAX_LOOKUPS = 8

# What each branch's regeneration may draw on, as named in the retry instruction.
RULE9_SOURCE_CONTEXT = "NGỮ CẢNH"
RULE9_SOURCE_PREVIOUS_ANSWER = "câu trả lời gốc"
RULE9_SOURCE_CONVERSATION = "hội thoại trước đó"


def _payloads(chunks: list[RetrievedChunk]) -> list[dict[str, Any]]:
    return [chunk.payload for chunk in chunks]


def _cited_chunks(answer_text: str, chunks: list[RetrievedChunk]) -> list[RetrievedChunk]:
    """The given legal chunks the answer cites, matched by (văn bản, Điều) pair - the chips. Two
    documents numbering their own Điều from 1 no longer both get a chip for one "Điều 13"."""
    cited = guard.cited_pairs(answer_text, _payloads(chunks))
    return [c for c in chunks if (c.payload["source_document"], c.payload["dieu_number"]) in cited]


def _lookup_core_pairs(client: QdrantClient, collection: str,
                       pairs: list[guard.Pair]) -> dict[guard.Pair, list[RetrievedChunk]]:
    """Exact corpus lookup of BLTTHS/BLHS pairs (repealed Điều excluded, so they count as absent)."""
    found: dict[guard.Pair, list[RetrievedChunk]] = {}
    for document, dieu in pairs[:RULE9_MAX_LOOKUPS]:
        chunks = _retrieve_legal_exact(client, collection, dieu, document)
        if chunks:
            found[(document, dieu)] = chunks
    return found


async def _rule9_check(answer_text: str, grounding: guard.Grounding, settings: Settings,
                       qdrant_client: QdrantClient) -> tuple[guard.CheckResult, dict[guard.Pair, list[RetrievedChunk]]]:
    pairs = guard.ungrounded_core_pairs(answer_text, grounding)
    found = (await asyncio.to_thread(_lookup_core_pairs, qdrant_client, settings.qdrant_collection, pairs)
             if pairs else {})
    return guard.check(answer_text, grounding, set(found)), found


@dataclass
class Rule9Outcome:
    """Filled by _rule9_guard. `answer` is what may be sent unless `failed`; `extra_chunks` are the
    supplemented chunks the final answer may cite (they become chips like retrieved ones)."""
    answer: str = ""
    first: guard.CheckResult | None = None
    final: guard.CheckResult | None = None
    extra_chunks: list[RetrievedChunk] = field(default_factory=list)
    regenerated: bool = False
    failed: bool = False

    def first_hard_dieu_numbers(self) -> list[str]:
        """Stored in chat_query_logs.rule9_ungrounded_dieu_numbers: what the FIRST answer cited
        wrongly. Non-empty with is_fallback=false means the regeneration rescued the answer."""
        return self.first.hard_dieu_numbers() if self.first else []


Regenerate = Callable[[list[RetrievedChunk], str], Awaitable[str]]


async def _rule9_guard(answer_text: str, grounding: guard.Grounding, regenerate: Regenerate,
                       settings: Settings, qdrant_client: QdrantClient, outcome: Rule9Outcome, *,
                       source: str, supplement: bool = True,
                       extra_check: Callable[[str], bool] | None = None) -> AsyncIterator[tuple[str, ChatStreamStatusEvent]]:
    """Async generator: yields the status event shown while regenerating; the result lands in
    `outcome`. `regenerate(extra_chunks, system_addendum)` must return the new answer text.
    `supplement=False` for branches whose source is not retrieval (the previous answer, the
    conversation): a Điều outside that source is never added, only forbidden. `extra_check`, if
    given, must also pass on the regenerated text (e.g. the anonymisation leak check)."""
    outcome.answer = answer_text
    first, found = await _rule9_check(answer_text, grounding, settings, qdrant_client)
    outcome.first = outcome.final = first
    summary: dict[str, Any] = {"first": first.counts() or None, "regenerated": False}
    if first.ok:
        summary["outcome"] = "clean"
        telemetry.set_rule9({k: v for k, v in summary.items() if v is not None})
        return

    to_add = first.supplementable_pairs()[:RULE9_MAX_SUPPLEMENT] if supplement else []
    extra_chunks = [chunk for pair in to_add for chunk in found[pair]]
    same_number = set(first.same_number_pairs())

    def label(document: str, dieu: str) -> str:
        title = found[(document, dieu)][0].payload.get("dieu_title")
        text = f"Điều {dieu} {guard.CORE_SHORT_NAMES[document]}" + (f" ({title})" if title else "")
        if (document, dieu) in same_number:
            other = guard.BLHS_DOCUMENT if document == guard.BLTTHS_DOCUMENT else guard.BLTTHS_DOCUMENT
            text += (f" - khác với Điều {dieu} {guard.CORE_SHORT_NAMES[other]} đã có trong NGỮ CẢNH; "
                     "kiểm tra lại tên văn bản")
        return text

    added_labels = [label(doc, dieu) for doc, dieu in to_add]
    forbidden_labels = sorted({f.label() for f in first.hard if f.pair() not in to_add})
    addendum = build_rule9_retry_addendum(source, added_labels, forbidden_labels)

    yield ("status", ChatStreamStatusEvent(message=STATUS_RECHECKING))
    outcome.regenerated = True
    summary.update(regenerated=True, supplemented=len(to_add))
    try:
        with telemetry.stage("rule9_regeneration"):
            new_text = await regenerate(extra_chunks, addendum)
    except Exception as error:  # noqa: BLE001 - a failed retry must fail closed, never send the first answer
        logger.warning("Rule 9 regeneration failed (%s) - failing closed", type(error).__name__)
        new_text = ""

    if not new_text.strip() or (extra_check and not extra_check(new_text)):
        outcome.failed = True
        summary["outcome"] = "fallback"
        telemetry.set_rule9(summary)
        return

    final_grounding = guard.Grounding(set(grounding.pairs), set(grounding.cross_refs), set(grounding.other_numbers))
    final_grounding.extend_payloads(_payloads(extra_chunks))
    final, _ = await _rule9_check(new_text, final_grounding, settings, qdrant_client)
    outcome.final = final
    outcome.answer = new_text
    outcome.extra_chunks = extra_chunks
    outcome.failed = not final.ok
    summary["final"] = final.counts() or None
    summary["outcome"] = "fallback" if outcome.failed else "rescued"
    telemetry.set_rule9({k: v for k, v in summary.items() if v is not None})


async def _generate_buffered(system_prompt: str, user_prompt: str, settings: Settings, **kwargs: Any) -> str:
    parts: list[str] = []
    async for text_chunk in stream_generate_answer(system_prompt, user_prompt, settings, **kwargs):
        parts.append(text_chunk)
    return "".join(parts)


def _legal_context_block(payload: dict[str, Any]) -> str:
    return format_legal_context_block(
        source_document=payload["source_document"], law_version=payload["law_version"],
        dieu_number=payload["dieu_number"], dieu_title=payload["dieu_title"],
        chunk_text=payload["chunk_text"],
        repealed_clause_note=payload.get("repealed_clause_note") if payload.get("has_repealed_clause") else None,
    )


def _log_rule9_outcome(path: str, outcome: Rule9Outcome) -> None:
    """Codes and counts only - never the question or the answer (docs/rule9-stream, Q6)."""
    if outcome.first is None or outcome.first.ok:
        return
    logger.warning("Rule 9 (%s): first answer had %s; regenerated=%s; outcome=%s", path,
                   outcome.first.counts(), outcome.regenerated,
                   "fallback" if outcome.failed else "rescued")


_MULTIPART_LABEL_PATTERN = re.compile(r"ph[aầ]n\s*(\d+)(?!\d)", re.IGNORECASE)


def _multipart_missing_parts(answer_text: str, num_parts: int) -> list[int]:
    """requirements.md "Viec 3" Buoc 3 completeness guard: returns the 1-indexed PHAN numbers (of
    num_parts total, matching build_multi_part_user_prompt's own "PHAN {index}" labeling) that
    never appear anywhere in answer_text. Found via testing: on a 5-part UAT case, the model
    (running on stream_generate_answer's fallback_model after gemini-3.1-pro-preview's first-token
    timeout - see that function's docstring) consistently answered ONLY the last 2 PHAN and
    silently dropped the first 3, despite each PHAN's own retrieved context being correct and
    isolated (verified via a 2-part version of the same case answering both parts correctly, 2/2
    runs) - a real completeness failure the rule 9 grounding guard was never designed to catch (it
    only checks WHICH Dieu numbers appear, not whether every PHAN was addressed at all). Matches
    loosely on "Phan N"/"PHAN N" (case-insensitive, tolerant of "**PHẦN 1:**"/"### Phần 4:"/etc
    formatting) rather than requiring the exact bolded/heading style the system prompt suggests -
    a false negative here (missing a genuinely-skipped PHAN) is the risk this function exists to
    eliminate, so the match is deliberately loose; a false positive (flagging a PHAN that WAS
    answered but under different wording) only costs an unnecessary fail-closed reroute, the safer
    direction to err in."""
    found_numbers = {int(m.group(1)) for m in _MULTIPART_LABEL_PATTERN.finditer(answer_text)}
    return [i for i in range(1, num_parts + 1) if i not in found_numbers]


def _generate_hyde_passage(question: str, settings: Settings) -> str:
    """requirements.md muc B (HyDE): see HYDE_SYSTEM_PROMPT's docstring for the voice-mismatch
    rationale. Falls back to returning the question itself (pre-HyDE behavior - embed the
    question directly) if the generation call fails, so a Gemini hiccup on this extra lightweight
    call degrades retrieval quality rather than breaking the request - same resilience pattern as
    summarize_previous/explain_simpler's try/except fallback in stream_answer_question."""
    try:
        with telemetry.stage("hyde"):
            passage = generate_answer(HYDE_SYSTEM_PROMPT, build_hyde_user_prompt(question), settings,
                                       timeout=HYDE_TIMEOUT_SECONDS, max_attempts=1)
        return passage or question
    except httpx.TimeoutException:
        # Expected and handled - see the matching branch in _rerank_legal_candidates for why this
        # one logs a warning instead of a traceback.
        logger.warning("HyDE passage generation exceeded its %ss budget - falling back to "
                        "embedding the question directly", HYDE_TIMEOUT_SECONDS)
        telemetry.add_fallback_reason("hyde:timeout")
        return question
    except Exception:
        logger.exception("HyDE passage generation failed - falling back to embedding the question directly")
        telemetry.add_fallback_reason("hyde:error")
        return question


# EXPERIMENT-ONLY switch for the HyDE on/off comparison (requirements.md Muc 4,
# backend/evaluation/hyde_diagnostic_set.json). With RAG_EXPERIMENT_DISABLE_HYDE=1, legal_text is
# retrieved with the raw-question vector alone: no HyDE generation, no second embed, one legal_text
# Qdrant search instead of the union of two - i.e. what retrieval would cost and return if HyDE
# were removed. Unset (the default) changes nothing, and with ENVIRONMENT=production it is IGNORED
# even when set - see _hyde_disabled_for_experiment and the startup warning in main.lifespan. Read
# per call so an experiment can flip it inside one process; every request that runs with it on
# records "hyde:disabled_by_experiment_flag" in telemetry, so it cannot be left on silently.
HYDE_EXPERIMENT_DISABLE_ENV = "RAG_EXPERIMENT_DISABLE_HYDE"


def hyde_experiment_flag_present() -> bool:
    """Whether the variable is set at all, to any value - used by main.lifespan's startup warning."""
    return os.getenv(HYDE_EXPERIMENT_DISABLE_ENV) is not None


def _hyde_disabled_for_experiment(settings: Settings) -> bool:
    """Honoured ONLY outside production. In production the switch is ignored outright - HyDE stays
    on whatever the variable says - and main.lifespan logs a warning at every startup that finds it
    set, so a stray value on Render is both harmless and visible."""
    return settings.environment != "production" and os.getenv(HYDE_EXPERIMENT_DISABLE_ENV) == "1"


async def retrieve_context(question: str, settings: Settings,
                           qdrant_client: QdrantClient) -> RetrievalResult:
    # requirements.md muc B (HyDE): legal_text retrieval embeds a generated hypothetical
    # normative-voice passage instead of the question itself (see _generate_hyde_passage),
    # academic_reference retrieval keeps embedding the question directly (HyDE's voice-mismatch
    # rationale is specific to legal_text's statutory phrasing - academic_reference is itself
    # written in explanatory/analytical prose closer to how a question is phrased, so there's no
    # comparable mismatch to fix there, and mục B was scoped to legal_text only). The HyDE
    # generation call and the academic embed don't depend on each other, so they run concurrently
    # - only the legal embed (which needs the HyDE passage as input) has to wait for it, keeping
    # the added latency to roughly one extra Gemini round trip rather than two serialized ones.
    if _hyde_disabled_for_experiment(settings):
        telemetry.add_fallback_reason("hyde:disabled_by_experiment_flag")
        academic_vector = await asyncio.to_thread(embed_query, question, settings)
        legal_pool_baseline, academic_chunks = await asyncio.gather(
            asyncio.to_thread(_retrieve_semantic, qdrant_client, settings.qdrant_collection, academic_vector,
                               "legal_text", LEGAL_SEMANTIC_TOP_K),
            asyncio.to_thread(_retrieve_academic, qdrant_client, settings.qdrant_collection, academic_vector),
        )
        return await _finish_retrieval(question, settings, qdrant_client,
                                       legal_pool_baseline[:LEGAL_SEMANTIC_TOP_K], academic_chunks)

    hyde_task = asyncio.to_thread(_generate_hyde_passage, question, settings)
    academic_vector_task = asyncio.to_thread(embed_query, question, settings)
    hyde_passage, academic_vector = await asyncio.gather(hyde_task, academic_vector_task)
    legal_vector = await asyncio.to_thread(embed_query, hyde_passage, settings)

    # requirements.md "Union pool": muc A's own Dieu 109 diagnostic found HyDE can exclude a
    # genuinely-correct Dieu from the raw top-K pool entirely (a Dieu that scores better under
    # HyDE's normative-voice framing crowds it out before re-ranking ever runs) - re-ranking alone
    # can't rescue a candidate Qdrant never returned. Fetching top-K against BOTH the HyDE vector
    # AND the raw-question vector (reusing academic_vector - same embed_query(question) call
    # already made for academic_reference just below, no extra Gemini call) and merging recaptures
    # whatever the raw-question search alone would have found, without giving up HyDE's own win on
    # cases where its normative-voice passage ranks the correct Dieu higher than the raw question
    # would have. Both legal_text fetches run concurrently with each other AND with the
    # academic_reference fetch - three concurrent Qdrant calls instead of two, kept cheap since
    # Qdrant's own per-call latency is small relative to the two Gemini calls this whole function
    # already makes.
    legal_pool_hyde, legal_pool_baseline, academic_chunks = await asyncio.gather(
        asyncio.to_thread(_retrieve_semantic, qdrant_client, settings.qdrant_collection, legal_vector,
                           "legal_text", LEGAL_SEMANTIC_TOP_K),
        asyncio.to_thread(_retrieve_semantic, qdrant_client, settings.qdrant_collection, academic_vector,
                           "legal_text", LEGAL_SEMANTIC_TOP_K),
        asyncio.to_thread(_retrieve_academic, qdrant_client, settings.qdrant_collection, academic_vector),
    )
    # requirements.md "Union pool" follow-up: sending the FULL merged union (measured 32-38
    # distinct Dieu, vs ~17-19 for a single pool) into _rerank_legal_candidates made the re-rank
    # call itself the dominant latency cost (3-8.6s observed, vs 2.1-2.5s for a single pool) -
    # Gemini's own generateContent latency scales with how many candidates it has to score, and
    # doubling the candidate count doubled-to-quadrupled that one call. Capping back to
    # LEGAL_SEMANTIC_TOP_K by score AFTER merging (not before - the whole point of fetching both
    # pools is to let a Dieu that ranks well in EITHER search survive the cut, not just the HyDE
    # one) keeps re-rank's input size the same as the pre-union A+B config while still recapturing
    # Dieu 109 (it ranked in the baseline pool's own top-25, so survives this cut easily - the
    # problem this whole change fixes was HyDE's pool excluding it, not the union being too wide).
    legal_semantic_pool = _merge_semantic_pools(legal_pool_hyde, legal_pool_baseline)[:LEGAL_SEMANTIC_TOP_K]
    return await _finish_retrieval(question, settings, qdrant_client, legal_semantic_pool, academic_chunks)


async def _finish_retrieval(question: str, settings: Settings, qdrant_client: QdrantClient,
                            legal_semantic_pool: list[RetrievedChunk],
                            academic_chunks: list[RetrievedChunk]) -> RetrievalResult:
    """Everything after the semantic pools are in hand - shared by the normal path and the
    experiment-only no-HyDE path, so the two differ in how the pool is built and nothing else."""
    legal_primary, legal_related = await asyncio.to_thread(
        _retrieve_legal, qdrant_client, settings.qdrant_collection, question, legal_semantic_pool, settings
    )

    context_blocks: list[str] = []
    for chunk in legal_primary:
        context_blocks.append(_legal_context_block(chunk.payload))
    for chunk in academic_chunks:
        payload = chunk.payload
        context_blocks.append(format_academic_context_block(
            source_document=payload["source_document"], section_heading=payload["section_heading"],
            chunk_text=payload["chunk_text"]
        ))

    return RetrievalResult(
        context_blocks=context_blocks, legal_primary=legal_primary, legal_related=legal_related,
        all_retrieved=legal_primary + legal_related + academic_chunks, used_academic_reference=bool(academic_chunks)
    )


async def retrieve_context_for_subquestions(
    sub_questions: list[str], settings: Settings, qdrant_client: QdrantClient
) -> list[RetrievalResult]:
    """requirements.md "Viec 3" Buoc 2 (tach cau hoi nhieu chu de truoc khi retrieval) - calls
    retrieve_context() INDEPENDENTLY for each sub-question (its own embed_query call, its own
    top_k=25/primary_count=8/diversity-aware selection, completely unchanged from the single-
    question path) instead of embedding the whole multi-topic message as one vector. This is what
    mục A/B's investigation showed fixes the "embedding dilution" root cause: a Dieu that ranks #1
    when its own sub-question is embedded alone gets crowded out to rank in the hundreds when
    embedded together with 5 other unrelated sub-questions in the same vector (see requirements.md
    for the measured rank comparison). Concurrent via asyncio.gather, same pattern as the two
    concurrent calls inside retrieve_context itself - N sub-questions costs N embed+Qdrant round
    trips, but they overlap in wall-clock time rather than serializing.

    Returns the list of independent RetrievalResult, one per sub-question, in the same order as
    `sub_questions`. Consumed by stream_answer_question's multi-part branch (Buoc 3 - see
    build_multi_part_user_prompt) to build one generation call with per-PHAN context labeling.
    """
    return list(await asyncio.gather(
        *(retrieve_context(sub_question, settings, qdrant_client) for sub_question in sub_questions)
    ))


def _grounding_from_previous_answer(answer_text: str, citations: list[Citation]) -> guard.Grounding:
    grounding = guard.Grounding().extend_text(answer_text)
    for citation in citations:
        document = guard.core_document_for_law_version(citation.law_version)
        if document:
            grounding.pairs.add((document, citation.dieu_number))
        else:
            grounding.other_numbers.add(citation.dieu_number)
    return grounding


def _previous_citations_cited(answer_text: str, citations: list[Citation]) -> list[Citation]:
    """The previous turn's chips that the rewritten answer still cites, matched by pair (a core
    code by its law, any other document by number among the previous chips)."""
    payloads = [{"source_document": guard.core_document_for_law_version(c.law_version) or f"other:{c.law_version}",
                 "dieu_number": c.dieu_number, "law_version": c.law_version} for c in citations]
    cited = guard.cited_pairs(answer_text, payloads)
    return [c for c, p in zip(citations, payloads) if (p["source_document"], p["dieu_number"]) in cited]


def _scenario_text_for_rule9(scenario: str, key_points: list[str]) -> str:
    return "\n".join([scenario, *key_points])


def _grading_text_for_rule9(feedback: str, missing_points_display: list[str] | None) -> str:
    return "\n".join([feedback, *(missing_points_display or [])])


async def stream_answer_question(
    question: str, conversation_id: uuid.UUID, settings: Settings, qdrant_client: QdrantClient, result: RagAnswer,
    recent_turns: list[dict[str, str]] | None = None, intent: str = "legal_question",
    last_turn: dict[str, Any] | None = None, needs_anonymization: bool = False,
    anonymized_names: list[str] | None = None, sub_questions: list[str] | None = None
) -> AsyncIterator[tuple[str, ChatStreamCitationsEvent | ChatStreamAnswerDeltaEvent |
                          ChatStreamGradingEvent | ChatStreamSuggestedFollowupsEvent |
                          ChatStreamStatusEvent | ChatStreamDoneEvent]]:
    """Streaming counterpart of the old answer_question (Phase 4 Extension - see
    requirements.md). Yields (event_name, payload) tuples in the order: status (0..n) ->
    answer_delta -> citations -> suggested_followups -> done. Since docs/rule9-stream (pha 2) a
    legal answer arrives as ONE answer_delta, after rule 9 has run. The early-return cases
    (aggregate-structure, no-context-blocks, the short-circuit intents) emit citations before
    their single answer_delta.

    `result` is mutated in place with the final answer/citations/is_fallback/etc as a side
    effect, for the caller to log to chat_query_logs after the stream ends - kept OUT of the
    yielded events on purpose, since is_fallback/used_academic_reference/retrieved_chunks are
    intentionally not part of the public API response (see requirements.md Phase 9: those two
    fields are read only from chat_query_logs via the service role, never exposed to the client).

    Citations are trustworthy only once both (a) we know the answer isn't a refusal disguised as
    "context was found" (generation can still refuse even when retrieval passed threshold), and
    (b) we know which of the retrieved legal_text chunks the model actually used - retrieval
    threshold is intentionally lenient, and since the either/or short-circuit between legal_text
    and academic_reference was removed (see requirements.md "BUG PHÁT HIỆN SAU"), legal_primary
    can contain a Dieu that scored high purely from incidental keyword overlap (e.g. "Dieu 1.
    Pham vi dieu chinh" matching a question about "phuong phap dieu chinh") that the model
    correctly ignored in favor of academic_reference. Both require the complete answer text, so
    citations are computed after the stream ends rather than guessed from retrieval alone -
    forwarding every token to the client immediately keeps the perceived response latency the
    same as before; only the citations badge is delayed until the answer it describes exists.

    `intent` (query_understanding_service.rewrite_question's own classification, computed by the
    caller BEFORE this function runs - requirements.md muc E, extended by the "Mở rộng phân loại ý
    định Query Understanding" feature and again by "Sinh tình huống minh họa" Lượt 1/2 to 6 values)
    short-circuits 5 of its 6 possible values straight past retrieval/generation, all in this same
    shape (citations event -> single answer_delta -> empty suggested_followups -> done), except
    answer_evaluation which additionally emits a grading_result event between the two:
    - "out_of_scope": the refusal answer (unchanged behavior from muc E) - a question already
      classified as unrelated to Luat To tung Hinh su has nothing for retrieval/generation to
      usefully do, and skipping both avoids a malformed/off-topic query string reaching either.
    - "greeting": one of GREETING_TEMPLATES, picked at random - no LLM call at all, cheapest and
      fastest path possible, same short-circuit spirit as out_of_scope.
    - "summarize_previous": one lightweight LLM call constrained to `last_turn`'s own answer text
      (see SUMMARIZE_SYSTEM_PROMPT) - never touches retrieval, and reuses `last_turn`'s own
      citations verbatim (no recomputation) since the underlying legal content hasn't changed,
      only its presentation. `last_turn` is None when this is the first message of the
      conversation (nothing to summarize yet - see NO_PREVIOUS_ANSWER_MESSAGE).
    - "explain_simpler": same shape as summarize_previous (one lightweight LLM call constrained to
      `last_turn`'s own answer, reuses its citations verbatim, same None-first-turn guard) but a
      DIFFERENT prompt (EXPLAIN_SIMPLER_SYSTEM_PROMPT) optimized for easier-to-understand rather
      than shorter - split out as its own intent because summarize_previous's length-constrained
      prompt was mechanically shortening "tôi không hiểu, giải thích đơn giản hơn" requests instead
      of reducing jargon/adding examples (see requirements.md UAT investigation).
    - "request_scenario": one LLM call (scenario_service.generate_scenario) grounded ONLY in
      `recent_turns` (no retrieval - reuses whatever Điều luật was already discussed) that
      produces a visible fictional scenario AND a hidden key_points rubric. Only the scenario text
      goes into `result.answer`/the SSE stream; `result.scenario_key_points` carries the rubric
      for chat_log_service.log_chat_query to persist for Lượt 2 grading (not built yet) - it must
      never be sent to the client (same "logged, not served" precedent as is_fallback/
      retrieved_chunks above). Falls back to NO_SCENARIO_CONTEXT_MESSAGE when there's no prior
      conversation turn, or when generate_scenario itself reports nothing to illustrate.
    - "answer_evaluation": one LLM call (scenario_grading_service.grade_scenario_answer) grading
      `question` (the student's analysis) against `last_turn["scenario_key_points"]` - the hidden
      rubric request_scenario saved on the immediately preceding turn. Only reachable when that
      rubric actually exists: query_understanding_service.rewrite_question already hard-downgrades
      this intent to legal_question otherwise (see that module), so `last_turn` and its rubric are
      trusted here, with a defensive NO_SCENARIO_TO_GRADE_MESSAGE fallback if that invariant is
      ever violated. `result.answer` carries only the qualitative "feedback" sentence (no
      score/percentage - requirements.md's core philosophy for this whole feature line); the
      matched/missing points go out ONLY in the grading_result event, never persisted back to
      chat_query_logs (grading is terminal - nothing downstream needs to re-read it).
    Only "legal_question" (the default) falls through to the retrieval/generation pipeline below.

    `needs_anonymization`/`anonymized_names` (requirements.md muc C, only ever true alongside
    intent="legal_question" - query_understanding_service.rewrite_question already forces both to
    False/[] for every other intent) mean `question` here has already had every real name replaced
    by an A/B/C label before it ever reached retrieval. Its answer is leak-checked against
    `anonymized_names` (_answer_leaks_real_name), rule 9-checked like every other answer, and gets
    ANONYMIZATION_DISCLAIMER appended in code - all BEFORE anything reaches the client.

    Rule 9 (docs/rule9-stream/THIET-KE.md, pha 2): every branch that shows generated legal text -
    single, multi-part, anonymised, summarize_previous, explain_simpler, request_scenario,
    answer_evaluation - is buffered and checked by (văn bản, Điều) pair (rag_citation_guard). A
    hard finding gets one regeneration (with the BLTTHS/BLHS Điều the corpus has added to the
    context on the retrieval branches) and falls back if anything hard remains. History: a prompt
    alone did not stop the model leaking Dieu numbers from academic_reference text (20/20 runs).

    `sub_questions` (requirements.md "Viec 3", only ever non-empty alongside intent="legal_question"
    with >=2 elements - query_understanding_service already enforces this) triggers the multi-part
    branch just above the aggregate-structure check: retrieve_context_for_subquestions runs
    retrieval INDEPENDENTLY per sub-question (fixing the embedding-dilution root cause from muc A/B
    - a Dieu that ranks #1 alone got crowded out to rank in the hundreds when embedded together
    with unrelated sub-questions), then build_multi_part_user_prompt labels each sub-question's
    own retrieved context as its own "PHAN" so RAG_MULTI_PART_ADDENDUM can instruct the model not
    to borrow one PHAN's Dieu to answer another. Rule 9 is checked against the UNION of every
    sub-question's own legal_primary. Falls through to the ordinary
    single-question path when needs_anonymization is also true (see the inline comment there for
    why) or when sub_questions
    has fewer than 2 elements (nothing to split).
    """
    # Every non-legal_question intent short-circuits without retrieval or generation; the
    # branches that short-circuit inside the legal_question flow relabel this below.
    if intent != "legal_question":
        telemetry.set_path(f"short_circuit:{intent}")

    if intent == "out_of_scope":
        result.answer = FALLBACK_ANSWER
        result.citations = []
        result.related_articles = []
        result.suggested_followups = []
        result.is_fallback = True
        result.used_academic_reference = False
        result.retrieved_chunks = []
        yield ("citations", ChatStreamCitationsEvent(
            citations=[], related_articles=[], conversation_id=conversation_id, rewritten_question=question
        ))
        yield ("answer_delta", ChatStreamAnswerDeltaEvent(delta=FALLBACK_ANSWER))
        yield ("suggested_followups", ChatStreamSuggestedFollowupsEvent(suggested_followups=[]))
        yield ("done", ChatStreamDoneEvent())
        return

    if intent == "greeting":
        answer_text = random.choice(GREETING_TEMPLATES)
        result.answer = answer_text
        result.citations = []
        result.related_articles = []
        result.suggested_followups = []
        result.is_fallback = False
        result.used_academic_reference = False
        result.retrieved_chunks = []
        yield ("citations", ChatStreamCitationsEvent(
            citations=[], related_articles=[], conversation_id=conversation_id, rewritten_question=question
        ))
        yield ("answer_delta", ChatStreamAnswerDeltaEvent(delta=answer_text))
        yield ("suggested_followups", ChatStreamSuggestedFollowupsEvent(suggested_followups=[]))
        yield ("done", ChatStreamDoneEvent())
        return

    if intent in ("summarize_previous", "explain_simpler"):
        is_summary = intent == "summarize_previous"
        system_prompt = SUMMARIZE_SYSTEM_PROMPT if is_summary else EXPLAIN_SIMPLER_SYSTEM_PROMPT
        rule9_numbers: list[str] | None = None
        if last_turn is None:
            answer_text = NO_PREVIOUS_ANSWER_MESSAGE if is_summary else NO_PREVIOUS_ANSWER_FOR_EXPLAIN_MESSAGE
            citations: list[Citation] = []
        else:
            original_answer = last_turn["answer"]
            previous_citations = [Citation(**c) for c in last_turn["citations"]]
            user_prompt = (build_summarize_prompt if is_summary else build_explain_simpler_prompt)(
                original_answer, question)
            try:
                response = await asyncio.to_thread(generate_answer, system_prompt, user_prompt, settings)
                answer_text = response.strip() or original_answer
            except Exception:
                logger.exception("%s call failed - falling back to the original answer", intent)
                answer_text = original_answer
            if answer_text != original_answer:
                # The rewrite may only cite what the original answer (already checked) cited.
                grounding = _grounding_from_previous_answer(original_answer, previous_citations)

                async def regenerate(_extra: list[RetrievedChunk], addendum: str) -> str:
                    return (await asyncio.to_thread(generate_answer, system_prompt + addendum, user_prompt,
                                                    settings)).strip()

                outcome = Rule9Outcome()
                yield ("status", ChatStreamStatusEvent(message=STATUS_CROSS_CHECKING))
                async for event in _rule9_guard(answer_text, grounding, regenerate, settings, qdrant_client, outcome,
                                                source=RULE9_SOURCE_PREVIOUS_ANSWER, supplement=False):
                    yield event
                _log_rule9_outcome(intent, outcome)
                rule9_numbers = outcome.first_hard_dieu_numbers()
                answer_text = original_answer if outcome.failed else outcome.answer
                if outcome.failed:
                    telemetry.set_answer_flags(guard_tripped=f"rule9_{intent}")
            citations = _previous_citations_cited(answer_text, previous_citations)
        result.answer = answer_text
        result.citations = citations
        result.related_articles = []
        result.suggested_followups = []
        result.is_fallback = False
        result.used_academic_reference = False
        result.retrieved_chunks = []
        result.rule9_ungrounded_dieu_numbers = rule9_numbers
        yield ("citations", ChatStreamCitationsEvent(
            citations=citations, related_articles=[], conversation_id=conversation_id, rewritten_question=question
        ))
        yield ("answer_delta", ChatStreamAnswerDeltaEvent(delta=answer_text))
        yield ("suggested_followups", ChatStreamSuggestedFollowupsEvent(suggested_followups=[]))
        yield ("done", ChatStreamDoneEvent())
        return

    if intent == "request_scenario":
        scenario_key_points: list[str] | None = None
        rule9_numbers = None
        if not recent_turns:
            answer_text = NO_SCENARIO_CONTEXT_MESSAGE
        else:
            try:
                scenario_result = await asyncio.to_thread(generate_scenario, recent_turns, question, settings)
            except Exception:
                logger.exception("request_scenario call failed - falling back to no-context message")
                scenario_result = None
            if scenario_result is None or not scenario_result.scenario:
                answer_text = NO_SCENARIO_CONTEXT_MESSAGE
            else:
                # The key points are shown later too (answer_evaluation's missing points), so they
                # are checked together with the scenario.
                grounding = guard.Grounding()
                for turn in recent_turns:
                    grounding.extend_text(turn.get("answer") or "")
                latest = {"result": scenario_result}

                async def regenerate(_extra: list[RetrievedChunk], addendum: str) -> str:
                    retry = await asyncio.to_thread(generate_scenario, recent_turns, question, settings, addendum)
                    if not retry.scenario:
                        return ""
                    latest["result"] = retry
                    return _scenario_text_for_rule9(retry.scenario, retry.key_points)

                outcome = Rule9Outcome()
                yield ("status", ChatStreamStatusEvent(message=STATUS_CROSS_CHECKING))
                async for event in _rule9_guard(
                    _scenario_text_for_rule9(scenario_result.scenario, scenario_result.key_points), grounding,
                    regenerate, settings, qdrant_client, outcome, source=RULE9_SOURCE_CONVERSATION, supplement=False,
                ):
                    yield event
                _log_rule9_outcome(intent, outcome)
                rule9_numbers = outcome.first_hard_dieu_numbers()
                if outcome.failed:
                    telemetry.set_answer_flags(guard_tripped="rule9_request_scenario")
                    answer_text = NO_SCENARIO_CONTEXT_MESSAGE
                else:
                    answer_text = latest["result"].scenario
                    scenario_key_points = latest["result"].key_points
        result.answer = answer_text
        result.citations = []
        result.related_articles = []
        result.suggested_followups = []
        result.is_fallback = scenario_key_points is None
        result.used_academic_reference = False
        result.retrieved_chunks = []
        result.scenario_key_points = scenario_key_points
        result.rule9_ungrounded_dieu_numbers = rule9_numbers
        yield ("citations", ChatStreamCitationsEvent(
            citations=[], related_articles=[], conversation_id=conversation_id, rewritten_question=question
        ))
        yield ("answer_delta", ChatStreamAnswerDeltaEvent(delta=answer_text))
        yield ("suggested_followups", ChatStreamSuggestedFollowupsEvent(suggested_followups=[]))
        yield ("done", ChatStreamDoneEvent())
        return

    if intent == "answer_evaluation":
        key_points: list[str] = (last_turn or {}).get("scenario_key_points") or []
        scenario_text: str = (last_turn or {}).get("answer") or ""
        grading = None
        rule9_numbers = None
        if key_points and scenario_text:
            try:
                grading = await asyncio.to_thread(grade_scenario_answer, scenario_text, key_points, question, settings)
            except Exception:
                logger.exception("answer_evaluation call failed - falling back to no-context message")
        if grading is None:
            answer_text = NO_SCENARIO_TO_GRADE_MESSAGE
            matched_points: list[str] = []
            missing_points: list[str] = []
            missing_points_display: list[str] | None = None
        else:
            # What the grader writes itself (feedback, merged display sentences) may only cite what
            # the scenario, its rubric and the conversation cite. The rubric points themselves are
            # shown as they are.
            grounding = guard.Grounding().extend_text(scenario_text).extend_text("\n".join(key_points))
            for turn in recent_turns or []:
                grounding.extend_text(turn.get("answer") or "")
            latest = {"grading": grading}

            async def regenerate(_extra: list[RetrievedChunk], addendum: str) -> str:
                retry = await asyncio.to_thread(grade_scenario_answer, scenario_text, key_points, question,
                                                settings, addendum)
                latest["grading"] = retry
                return _grading_text_for_rule9(retry.feedback, retry.missing_points_display)

            outcome = Rule9Outcome()
            async for event in _rule9_guard(
                _grading_text_for_rule9(grading.feedback, grading.missing_points_display), grounding, regenerate,
                settings, qdrant_client, outcome, source=RULE9_SOURCE_CONVERSATION, supplement=False,
            ):
                yield event
            _log_rule9_outcome(intent, outcome)
            rule9_numbers = outcome.first_hard_dieu_numbers()
            graded = latest["grading"]
            matched_points = graded.matched
            missing_points = graded.missing
            if outcome.failed:
                telemetry.set_answer_flags(guard_tripped="rule9_answer_evaluation")
                answer_text = RULE9_GRADING_FEEDBACK_FALLBACK
                missing_points_display = None
            else:
                answer_text = graded.feedback
                missing_points_display = graded.missing_points_display
        result.answer = answer_text
        result.citations = []
        result.related_articles = []
        result.suggested_followups = []
        result.is_fallback = grading is None
        result.used_academic_reference = False
        result.retrieved_chunks = []
        result.scenario_key_points = None
        result.rule9_ungrounded_dieu_numbers = rule9_numbers
        yield ("citations", ChatStreamCitationsEvent(
            citations=[], related_articles=[], conversation_id=conversation_id, rewritten_question=question
        ))
        yield ("answer_delta", ChatStreamAnswerDeltaEvent(delta=answer_text))
        yield ("grading_result", ChatStreamGradingEvent(
            matched_points=matched_points, missing_points=missing_points,
            missing_points_display=missing_points_display
        ))
        yield ("suggested_followups", ChatStreamSuggestedFollowupsEvent(suggested_followups=[]))
        yield ("done", ChatStreamDoneEvent())
        return

    # requirements.md "Viec 3" Buoc 3: sub_questions + needs_anonymization together is deliberately
    # NOT supported yet - muc C's absolute "never repeat the real name" guarantee (leak-check +
    # buffered generation, see the needs_anonymization branch below) is only verified for the
    # single-question path. Rather than extend that safety-critical logic to an unverified
    # per-part path, a message that triggers both falls through to the normal single-question path
    # below (anonymization still applied correctly, just without the multi-part retrieval
    # improvement for that one message - a deliberate, documented trade-off, not an oversight).
    if sub_questions and len(sub_questions) >= 2 and not needs_anonymization:
        telemetry.set_path("buffer_multipart")
        yield ("status", ChatStreamStatusEvent(message=STATUS_RETRIEVING))
        with telemetry.stage("retrieval"):
            retrieval_results = await retrieve_context_for_subquestions(
                sub_questions, settings, qdrant_client
            )
        result.retrieved_chunks = [chunk for r in retrieval_results for chunk in r.all_retrieved]

        if not any(r.context_blocks for r in retrieval_results):
            logger.info("No context passed threshold for any sub-question, returning fallback answer")
            telemetry.set_path("short_circuit:no_context_multipart")
            telemetry.set_answer_flags(is_fallback=True)
            result.answer = FALLBACK_ANSWER
            result.is_fallback = True
            result.used_academic_reference = False
            yield ("citations", ChatStreamCitationsEvent(
                citations=[], related_articles=[], conversation_id=conversation_id, rewritten_question=question
            ))
            yield ("answer_delta", ChatStreamAnswerDeltaEvent(delta=FALLBACK_ANSWER))
            yield ("suggested_followups", ChatStreamSuggestedFollowupsEvent(suggested_followups=[]))
            yield ("done", ChatStreamDoneEvent())
            return

        user_prompt = build_multi_part_user_prompt(
            sub_questions, [r.context_blocks for r in retrieval_results], recent_turns
        )
        is_long_question = len(question) > LONG_QUESTION_CHAR_THRESHOLD
        system_prompt = build_system_prompt(is_long_question, multi_part=True)
        generation_model = settings.resolved_complex_chat_model if is_long_question else settings.gemini_chat_model
        fallback_model = settings.gemini_chat_model if is_long_question else None
        first_token_timeout = LONG_QUESTION_FIRST_TOKEN_TIMEOUT_SECONDS if is_long_question else None

        all_legal_primary = [chunk for r in retrieval_results for chunk in r.legal_primary]
        all_legal_related = [chunk for r in retrieval_results for chunk in r.legal_related]

        # Buffered like every legal answer; rule 9 is checked against the UNION of every
        # sub-question's own legal_primary, then the answer is sent once.
        yield ("status", ChatStreamStatusEvent(message=STATUS_CROSS_CHECKING))
        answer_parts: list[str] = []
        with telemetry.stage("generation"):
            async for text_chunk in stream_generate_answer(
                system_prompt, user_prompt, settings, model=generation_model,
                fallback_model=fallback_model, first_token_timeout=first_token_timeout
            ):
                answer_parts.append(text_chunk)

        answer_text = "".join(answer_parts)
        rule9_fail_closed = False
        rule9_ungrounded: list[str] = []
        rule9_extra_chunks: list[RetrievedChunk] = []
        # Checked whenever there is text, even if it contains the refusal phrase: a partial
        # refusal can still cite law (measured 2026-12-02, it used to skip the check entirely).
        if answer_text.strip() and answer_text.strip() != FALLBACK_ANSWER:
            # Grounded against the UNION of every sub-question's own legal_primary; a supplemented
            # Điều is added to every PHAN's context for the one regeneration.
            async def regenerate(extra: list[RetrievedChunk], addendum: str) -> str:
                extra_blocks = [_legal_context_block(c.payload) for c in extra]
                retry_prompt = build_multi_part_user_prompt(
                    sub_questions, [r.context_blocks + extra_blocks for r in retrieval_results], recent_turns
                )
                return await _generate_buffered(
                    system_prompt + addendum, retry_prompt, settings, model=generation_model,
                    fallback_model=fallback_model, first_token_timeout=first_token_timeout
                )

            outcome = Rule9Outcome()
            async for event in _rule9_guard(
                answer_text, guard.grounding_from_payloads(_payloads(all_legal_primary)), regenerate,
                settings, qdrant_client, outcome, source=RULE9_SOURCE_CONTEXT,
            ):
                yield event
            _log_rule9_outcome("multipart", outcome)
            rule9_ungrounded = outcome.first_hard_dieu_numbers()
            if outcome.failed:
                answer_text = RULE9_VIOLATION_FALLBACK_ANSWER
                rule9_fail_closed = True
                telemetry.set_answer_flags(guard_tripped="rule9_multipart")
            else:
                answer_text = outcome.answer
                rule9_extra_chunks = outcome.extra_chunks

        # requirements.md "Viec 3" Buoc 3 completeness guard - only meaningful if rule 9 hasn't
        # already replaced answer_text wholesale (a replaced answer has no PHAN labels by design,
        # checking it would always report every PHAN missing). See _multipart_missing_parts's
        # docstring. Runs on the final text, so a regenerated answer is checked too.
        multipart_missing_parts: list[int] = []
        if not rule9_fail_closed and answer_text and not _is_fallback_answer(answer_text):
            multipart_missing_parts = _multipart_missing_parts(answer_text, len(sub_questions))
            if multipart_missing_parts:
                logger.warning(
                    "Multi-part completeness guard caught pre-send: answer is missing %d of %d PHAN - "
                    "failing closed to the generic safe-answer fallback",
                    len(multipart_missing_parts), len(sub_questions)
                )
                answer_text = RULE9_VIOLATION_FALLBACK_ANSWER
                telemetry.set_answer_flags(guard_tripped="multipart_completeness")

        completeness_fail_closed = bool(multipart_missing_parts)

        # Whole-text substring check, same as the single-question path - a genuinely mixed
        # answer (some PHAN answered, one PHAN fell back) still reports is_fallback=True here,
        # but requirements.md "Viec 1"'s fix already means that no longer wipes citations for the
        # PHAN that DID cite something real (see actually_cited_primary below). A rule 9 or
        # completeness fail-closed replacement counts as a fallback too.
        is_fallback = rule9_fail_closed or completeness_fail_closed or _is_fallback_answer(answer_text)

        actually_cited_primary = _cited_chunks(answer_text, all_legal_primary + rule9_extra_chunks)
        citations = _build_citations(actually_cited_primary)
        related_articles = [] if is_fallback else _build_related_articles(all_legal_related)

        yield ("citations", ChatStreamCitationsEvent(
            citations=citations, related_articles=related_articles,
            conversation_id=conversation_id, rewritten_question=question
        ))
        yield ("answer_delta", ChatStreamAnswerDeltaEvent(delta=answer_text))

        suggested_followups: list[SuggestedFollowup] = []
        if not is_fallback and actually_cited_primary:
            cited_keys = {(c.dieu_number, c.law_version) for c in citations}
            suggested_followups = _build_suggested_followups(
                qdrant_client, settings.qdrant_collection, actually_cited_primary[0], cited_keys
            )

        result.answer = answer_text
        result.citations = citations
        result.related_articles = related_articles
        result.suggested_followups = suggested_followups
        result.is_fallback = is_fallback
        result.used_academic_reference = (
            not is_fallback and any(r.used_academic_reference for r in retrieval_results)
        )
        result.rule9_ungrounded_dieu_numbers = rule9_ungrounded
        result.multipart_missing_parts = multipart_missing_parts

        yield ("suggested_followups", ChatStreamSuggestedFollowupsEvent(suggested_followups=suggested_followups))
        yield ("done", ChatStreamDoneEvent())
        return

    if is_aggregate_structure_question(question):
        source_document = detect_source_document(question)
        if source_document:
            chuong_count, dieu_count, law_version = count_chuong_and_dieu(
                qdrant_client, settings.qdrant_collection, source_document
            )
            if dieu_count > 0:
                answer_text = build_aggregate_structure_answer(source_document, law_version, chuong_count, dieu_count)
                result.answer = answer_text
                result.citations = []
                result.related_articles = []
                result.suggested_followups = []
                result.is_fallback = False
                result.used_academic_reference = False
                result.retrieved_chunks = []
                yield ("citations", ChatStreamCitationsEvent(
                    citations=[], related_articles=[], conversation_id=conversation_id, rewritten_question=question
                ))
                yield ("answer_delta", ChatStreamAnswerDeltaEvent(delta=answer_text))
                yield ("suggested_followups", ChatStreamSuggestedFollowupsEvent(suggested_followups=[]))
                yield ("done", ChatStreamDoneEvent())
                return
            # dieu_count == 0: named document has no legal_text data under that name (unexpected -
            # e.g. a stale/mistyped source_document match) - fall through to normal retrieval
            # rather than surfacing a hard "0 dieu" answer that's more likely a bug than a fact.

    # requirements.md muc C: a question naming a Dieu that mục C's audit confirmed is fully
    # repealed (is_repealed=True) short-circuits straight to an explicit "bãi bỏ" notice instead of
    # falling through to retrieve_context - _retrieve_legal_exact/_retrieve_semantic already
    # exclude these chunks via REPEALED_FILTER_CONDITION so retrieval would just silently miss the
    # Dieu (or worse, surface an unrelated but topically-similar one from semantic search); a
    # direct question deserves a direct "this was abolished" answer, not a generic not-found.
    direct_dieu_number = detect_dieu_number(question)
    if direct_dieu_number:
        repealed_chunk = await asyncio.to_thread(
            _retrieve_repealed_dieu, qdrant_client, settings.qdrant_collection,
            direct_dieu_number, detect_source_document(question)
        )
        if repealed_chunk is not None:
            answer_text = build_repealed_dieu_answer(
                direct_dieu_number, repealed_chunk.payload["source_document"],
                repealed_chunk.payload.get("repealed_note")
            )
            result.answer = answer_text
            result.citations = []
            result.related_articles = []
            result.suggested_followups = []
            result.is_fallback = False
            result.used_academic_reference = False
            result.retrieved_chunks = [repealed_chunk]
            yield ("citations", ChatStreamCitationsEvent(
                citations=[], related_articles=[], conversation_id=conversation_id, rewritten_question=question
            ))
            yield ("answer_delta", ChatStreamAnswerDeltaEvent(delta=answer_text))
            yield ("suggested_followups", ChatStreamSuggestedFollowupsEvent(suggested_followups=[]))
            yield ("done", ChatStreamDoneEvent())
            return

    yield ("status", ChatStreamStatusEvent(message=STATUS_RETRIEVING))
    with telemetry.stage("retrieval"):
        retrieval = await retrieve_context(question, settings, qdrant_client)
    result.retrieved_chunks = retrieval.all_retrieved

    if not retrieval.context_blocks:
        logger.info("No context passed threshold for question, returning fallback answer")
        telemetry.set_path("short_circuit:no_context")
        telemetry.set_answer_flags(is_fallback=True)
        result.answer = FALLBACK_ANSWER
        result.is_fallback = True
        result.used_academic_reference = False
        yield ("citations", ChatStreamCitationsEvent(
            citations=[], related_articles=[], conversation_id=conversation_id, rewritten_question=question
        ))
        yield ("answer_delta", ChatStreamAnswerDeltaEvent(delta=FALLBACK_ANSWER))
        yield ("suggested_followups", ChatStreamSuggestedFollowupsEvent(suggested_followups=[]))
        yield ("done", ChatStreamDoneEvent())
        return

    user_prompt = build_user_prompt(question, retrieval.context_blocks, recent_turns)

    # requirements.md "Tăng impact LLM cho câu hỏi dài/phức tạp": long/tình huống questions (same
    # threshold as Bước 1's retrieval widening, LONG_QUESTION_CHAR_THRESHOLD) get a stronger model
    # and an explicit chain-of-thought instruction for the final generation call only - retrieval
    # above is unaffected by this flag. fallback_model/first_token_timeout are only set for long
    # questions - if resolved_complex_chat_model is slow/unavailable, stream_generate_answer falls
    # back to gemini_chat_model (still with the CoT system_prompt) rather than making the student
    # wait indefinitely on a preview-tier model - see gemini_client.py's docstring for the exact
    # fallback contract.
    is_long_question = len(question) > LONG_QUESTION_CHAR_THRESHOLD
    system_prompt = build_system_prompt(is_long_question, needs_anonymization=needs_anonymization)
    generation_model = settings.resolved_complex_chat_model if is_long_question else settings.gemini_chat_model
    fallback_model = settings.gemini_chat_model if is_long_question else None
    first_token_timeout = LONG_QUESTION_FIRST_TOKEN_TIMEOUT_SECONDS if is_long_question else None

    # docs/rule9-stream/THIET-KE.md (pha 2, decision Q2 2026-12-02): every legal answer is
    # BUFFERED and checked before anything reaches the student. The old token-streamed path
    # (taken only when no academic_reference passed threshold) logged rule 9 misses after the
    # answer had already been shown; production measured 0 answers on it, so it was removed rather
    # than guarded. Sentence-level streaming of checked text is noted as option E in that doc.
    telemetry.set_path("buffer_anonymization" if needs_anonymization else "buffer")
    yield ("status", ChatStreamStatusEvent(message=STATUS_CROSS_CHECKING))

    async def generate(system: str, prompt: str) -> str:
        return await _generate_buffered(
            system, prompt, settings, model=generation_model,
            fallback_model=fallback_model, first_token_timeout=first_token_timeout
        )

    with telemetry.stage("generation"):
        answer_text = await generate(system_prompt, user_prompt)

    leaked_real_name = False
    rule9_fail_closed = False
    # None = rule 9 did not run on this answer (it was a refusal or was replaced for another
    # reason first); [] = it ran and the first answer was clean.
    rule9_ungrounded: list[str] | None = None
    rule9_extra_chunks: list[RetrievedChunk] = []
    names = anonymized_names or []

    # Both guards run whenever there is text other than the plain refusal: an answer that refuses
    # one part can still name a person or cite law in another (measured 2026-12-02 - such answers
    # used to skip both checks because they contain the refusal phrase).
    has_content = bool(answer_text.strip()) and answer_text.strip() != FALLBACK_ANSWER
    if needs_anonymization and has_content and _answer_leaks_real_name(answer_text, names):
        logger.warning(
            "Anonymized generation still named a real person from anonymized_names - "
            "failing closed to the generic safe-answer fallback"
        )
        answer_text = ANONYMIZATION_LEAK_FALLBACK_ANSWER
        leaked_real_name = True
        telemetry.set_answer_flags(guard_tripped="anonymization_leak")
    elif has_content:
        n_legal = len(retrieval.legal_primary)

        async def regenerate(extra: list[RetrievedChunk], addendum: str) -> str:
            # Supplemented Điều join the legal blocks, ahead of the academic ones.
            blocks = (retrieval.context_blocks[:n_legal] + [_legal_context_block(c.payload) for c in extra]
                      + retrieval.context_blocks[n_legal:])
            return await generate(system_prompt + addendum, build_user_prompt(question, blocks, recent_turns))

        def no_leak(text: str) -> bool:
            return not (needs_anonymization and _answer_leaks_real_name(text, names))

        outcome = Rule9Outcome()
        async for event in _rule9_guard(
            answer_text, guard.grounding_from_payloads(_payloads(retrieval.legal_primary)), regenerate,
            settings, qdrant_client, outcome, source=RULE9_SOURCE_CONTEXT, extra_check=no_leak,
        ):
            yield event
        _log_rule9_outcome("anonymization" if needs_anonymization else "single", outcome)
        rule9_ungrounded = outcome.first_hard_dieu_numbers()
        if outcome.failed:
            answer_text = RULE9_VIOLATION_FALLBACK_ANSWER
            rule9_fail_closed = True
            telemetry.set_answer_flags(guard_tripped="rule9")
        else:
            answer_text = outcome.answer
            rule9_extra_chunks = outcome.extra_chunks
        if needs_anonymization and not rule9_fail_closed and not _is_fallback_answer(answer_text):
            answer_text = f"{answer_text.rstrip()}\n\n{ANONYMIZATION_DISCLAIMER}"

    yield ("answer_delta", ChatStreamAnswerDeltaEvent(delta=answer_text))
    # Same trust-the-model's-own-refusal reasoning as the old answer_question: the retrieval
    # threshold is intentionally lenient (see LEGAL_SCORE_THRESHOLD), so weakly-related chunks
    # sometimes get passed as context even though none of them actually answer the question -
    # when the model refuses anyway, clear related_articles so the final logged/served answer
    # never shows "sources" for a response that admits it found nothing relevant. A leaked-name
    # safety fallback or a rule 9 fail-closed replacement counts as a fallback too.
    is_fallback = leaked_real_name or rule9_fail_closed or _is_fallback_answer(answer_text)

    # Chips: the legal chunks (retrieved or supplemented) the final answer cites, by (văn bản,
    # Điều) pair. Intentionally NOT gated on is_fallback (requirements.md muc B: a compound answer
    # can cite a Dieu for one part while another part refuses with the fallback phrase).
    actually_cited_primary = _cited_chunks(answer_text, retrieval.legal_primary + rule9_extra_chunks)
    citations = _build_citations(actually_cited_primary)
    related_articles = [] if is_fallback else _build_related_articles(retrieval.legal_related)

    yield ("citations", ChatStreamCitationsEvent(
        citations=citations, related_articles=related_articles,
        conversation_id=conversation_id, rewritten_question=question
    ))

    suggested_followups: list[SuggestedFollowup] = []
    if not is_fallback and actually_cited_primary:
        cited_keys = {(c.dieu_number, c.law_version) for c in citations}
        suggested_followups = _build_suggested_followups(
            qdrant_client, settings.qdrant_collection, actually_cited_primary[0], cited_keys
        )

    result.answer = answer_text
    result.citations = citations
    result.related_articles = related_articles
    result.suggested_followups = suggested_followups
    result.is_fallback = is_fallback
    result.used_academic_reference = (not is_fallback) and retrieval.used_academic_reference
    result.rule9_ungrounded_dieu_numbers = rule9_ungrounded
    telemetry.set_answer_flags(is_fallback=is_fallback)

    yield ("suggested_followups", ChatStreamSuggestedFollowupsEvent(suggested_followups=suggested_followups))
    yield ("done", ChatStreamDoneEvent())
