"""B8-1: Generate and grade 4-choice practice quizzes from a student's study note.

All questions are grounded exclusively in the statutory text of the BLTTHS/BLHS articles cited by
the note (loaded deterministically via trial_legal_pack - 0 embeddings, 0 HyDE, 0 re-rank).
Every generated question must pass:
  1. MCQ structural validity (quiz_service.is_valid_mcq_question: 4 distinct options, exact match);
  2. (source_document, dieu_number) present in the loaded legal pack;
  3. Verbatim evidence_quote (>= 15 normalised chars) found inside that exact loaded article;
  4. Pair-level Rule 9 check (rag_citation_guard.check) on question_text, all 4 options, and explanation.

At most ONE retry is made when any question fails the guard; after the retry, >= 3 valid questions
succeed and < 3 fails closed. Token usage flows automatically through gemini_client ->
request_telemetry -> llm_usage_events.
"""
from __future__ import annotations

import asyncio
import json
import random
import re
import unicodedata
from collections import Counter
from dataclasses import dataclass, field
from typing import Any

from qdrant_client import QdrantClient

from app.core.config import Settings
from app.core.logging import get_logger
from app.prompts.note_quiz_prompts import (
    NOTE_QUIZ_RESPONSE_SCHEMA,
    NOTE_QUIZ_SYSTEM_PROMPT,
    build_note_quiz_user_prompt,
)
from app.services import rag_citation_guard as guard
from app.services.gemini_client import GeminiJsonResult, generate_json_with_usage
from app.services.notes_catalog import NotesCatalog, cited_articles
from app.services.quiz_service import grade_mcq_answer, is_valid_mcq_question
from app.services.trial_config import BLHS_DOCUMENT, BLTTHS_DOCUMENT
from app.services.trial_legal_pack import LegalArticle, LegalPack, build_pack, fetch_payloads
from app.services.trial_rule9 import extract_citations

logger = get_logger(__name__)

TARGET_QUESTIONS = 5
MIN_ACCEPTED_QUESTIONS = 3
MAX_ARTICLES_PER_QUIZ = 8
MAX_LEGAL_CONTEXT_CHARS = 12_000
MAX_NOTE_EXCERPT_CHARS = 2_500
MIN_EVIDENCE_QUOTE_CHARS = 15
QUIZ_THINKING_LEVEL = "low"
QUIZ_TEMPERATURE = 0.3
TRUNCATION_MARKER = "\n[... nội dung Điều luật đã được cắt gọn do vượt giới hạn 12.000 ký tự ...]"
UNVERIFIED_NOTE_DIEU_PLACEHOLDER = "[Điều chưa xác thực]"

_SHORT_TO_DOC = {"BLTTHS": BLTTHS_DOCUMENT, "BLHS": BLHS_DOCUMENT}
_DOC_TO_SHORT = {BLTTHS_DOCUMENT: "BLTTHS", BLHS_DOCUMENT: "BLHS"}
_WHITESPACE = re.compile(r"\s+")
# Lowercase Latin + Vietnamese letters (NFC) for stripping glued PDF footnote digits
# (e.g. "cho44" -> "cho", "quyền46" -> "quyền") without touching uppercase codes (QH15, NĐ-CP).
_VI_LOWER_CHARS = "".join(
    chr(cp)
    for cp in range(0x0061, 0x1F00)
    if chr(cp).isalpha() and chr(cp).islower()
)
_PDF_PAGE_NUMBER_LINE = re.compile(r"(?m)^[ \t]*\d{1,4}[ \t]*$")
# Multi-line consolidated-law editorial footnotes embedded mid-sentence by PDF extraction
# (e.g. "149 Cụm từ ... được thay thế ... có hiệu lực kể từ ngày 01 tháng 7 năm 2025.").
# Bounded negative lookahead prevents crossing any real statutory clause ("1. ...") or article header.
_PDF_EDITORIAL_FOOTNOTE_BLOCK = re.compile(
    r"(?m)^[ \t]*\d{1,3}[ \t]+"
    r"(?:Cụm từ|Khoản này|Điểm này|Điều này|Chương này|Mục này|Tên [^\n]{1,40}|Đoạn [^\n]{1,30}|Phần [^\n]{1,30}|Từ )"
    r"(?:(?!\n[ \t]*(?:\d{1,2}\.[ \t]+|Điều\s+\d+)).){0,450}?"
    r"(?:được\s+(?:sửa\s+đổi|bổ\s+sung|thay\s+thế|bãi\s+bỏ|bỏ)|bị\s+bãi\s+bỏ)"
    r"(?:(?!\n[ \t]*(?:\d{1,2}\.[ \t]+|Điều\s+\d+)).){10,450}?"
    r"có\s+hiệu\s+lực(?:\s+thi\s+hành)?\s+kể\s+từ\s+ngày\s+\d{1,2}\s+tháng\s+\d{1,2}\s+năm\s+\d{4}\.[ \t]*$",
    flags=re.DOTALL,
)
_PDF_GLUED_FOOTNOTE = re.compile(
    rf"(?<![\w\-/])([{re.escape(_VI_LOWER_CHARS)}]{{2,}})(\d{{1,3}})(?![\w\-/])"
)


class NoteQuizGenerationFailed(Exception):
    """Raised when fewer than MIN_ACCEPTED_QUESTIONS pass the guards after retry."""

    def __init__(
        self,
        reasons: list[str],
        accepted_count: int,
        attempts: int,
        attempt_stats: list["AttemptStats"] | None = None,
    ):
        super().__init__(f"note quiz generation failed: {accepted_count} accepted after {attempts} attempts")
        self.reasons = reasons
        self.accepted_count = accepted_count
        self.attempts = attempts
        self.attempt_stats = list(attempt_stats) if attempt_stats else []


@dataclass(frozen=True)
class LegalContext:
    articles: list[LegalArticle]
    articles_by_key: dict[tuple[str, str], LegalArticle]
    cited_articles: list[dict[str, Any]]
    grounding: guard.Grounding
    prompt_text: str
    truncated: bool = False
    dropped_articles: int = 0


@dataclass
class AttemptStats:
    attempt: int
    requested: int
    returned: int
    accepted: int
    rejected: int
    rejection_reasons: list[str]
    model: str
    latency_seconds: float
    prompt_tokens: int
    output_tokens: int
    thinking_tokens: int
    cached_tokens: int
    rejected_items: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class NoteQuizGenerationResult:
    questions: list[dict[str, Any]]
    cited_articles: list[dict[str, Any]]
    attempts: int
    attempt_stats: list[AttemptStats] = field(default_factory=list)
    truncated_context: bool = False


def strip_pdf_artifacts(value: str) -> str:
    """Strips confirmed PDF extraction noise from statutory text before quote matching.

    Removes only:
      1. Consolidated-law editorial footnote blocks (e.g. `149 Cụm từ ... có hiệu lực kể từ ngày ...`)
         that PDF extraction inserts mid-sentence between lines of an article.
      2. Standalone page-number lines (digits + whitespace on their own line; preserves `1. ` clauses).
      3. Footnote digits glued to the end of a >=2-char lowercase Vietnamese word (e.g. `cho44`,
         `được45`, `quyền46`), while preserving uppercase codes (`QH15`, `22-HS`, `NĐ-CP`),
         standalone numbers (`03 ngày`, `36 tháng`, `Điều 118`), and 1-letter units (`m2`, `m3`).
    """
    text = unicodedata.normalize("NFC", value or "")
    text = _PDF_EDITORIAL_FOOTNOTE_BLOCK.sub(" ", text)
    text = _PDF_PAGE_NUMBER_LINE.sub(" ", text)
    text = _PDF_GLUED_FOOTNOTE.sub(r"\1", text)
    return text


def normalize_for_match(value: str, *, strip_pdf_noise: bool = False) -> str:
    """NFC + optional PDF artifact cleanup + collapsed whitespace + casefold."""
    text = strip_pdf_artifacts(value) if strip_pdf_noise else unicodedata.normalize("NFC", value or "")
    return _WHITESPACE.sub(" ", text).strip().casefold()


def shuffle_mcq_options(
    question: dict[str, Any],
    rng: random.Random | None = None,
) -> dict[str, Any]:
    """Returns a copy of `question` with `mcq_options` shuffled and `mcq_correct` preserved."""
    options = list(question["mcq_options"])
    shuffler = rng if rng is not None else random.SystemRandom()
    shuffler.shuffle(options)
    return {**question, "mcq_options": options}


def select_note_articles(
    note_text: str,
    catalog: NotesCatalog,
    *,
    max_articles: int = MAX_ARTICLES_PER_QUIZ,
) -> list[dict[str, Any]]:
    """Extracts verified BLTTHS/BLHS articles from note_text and caps to at most `max_articles`.

    When a note mentions more than `max_articles` distinct articles, keeps the most frequently
    mentioned ones (breaking ties by first-mention order).
    """
    cited = cited_articles(note_text, catalog)
    if len(cited) <= max_articles:
        return cited

    counts: Counter[tuple[str, str]] = Counter()
    for citation in guard._resolve_bare_from_text(extract_citations(note_text)):
        if citation.law is None:
            doc = BLTTHS_DOCUMENT
        elif citation.law in guard.CORE_DOCUMENTS:
            doc = citation.law
        else:
            continue
        counts[(doc, citation.dieu)] += 1

    indexed = list(enumerate(cited))
    indexed.sort(
        key=lambda item: (
            -counts.get((_SHORT_TO_DOC[item[1]["document"]], item[1]["dieu_number"]), 0),
            item[0],
        )
    )
    return [item[1] for item in indexed[:max_articles]]


def build_fetch_request(selected_articles: list[dict[str, Any]]) -> dict[str, list[str]]:
    """Groups selected cited_articles into {source_document: [dieu_number, ...]} for fetch_payloads."""
    request: dict[str, list[str]] = {}
    for item in selected_articles:
        doc = _SHORT_TO_DOC.get(item["document"])
        if doc is None:
            continue
        bucket = request.setdefault(doc, [])
        if item["dieu_number"] not in bucket:
            bucket.append(item["dieu_number"])
    return request


def build_legal_context(
    selected_articles: list[dict[str, Any]],
    payloads: list[dict[str, Any]],
    *,
    max_chars: int = MAX_LEGAL_CONTEXT_CHARS,
) -> LegalContext:
    """Builds a bounded statutory context from raw chunk payloads (Qdrant or chunks.json).

    Drops trailing articles when total length would exceed `max_chars`, always keeping at least
    one article (truncating that single article with an explicit marker if it alone exceeds cap).
    """
    pack: LegalPack = build_pack(payloads)
    ordered_articles: list[LegalArticle] = []
    ordered_cited: list[dict[str, Any]] = []
    for item in selected_articles:
        doc = _SHORT_TO_DOC.get(item["document"])
        if doc is None:
            continue
        article = pack.get(doc, item["dieu_number"])
        if article is None:
            continue
        ordered_articles.append(article)
        ordered_cited.append(item)

    kept_articles: list[LegalArticle] = []
    kept_cited: list[dict[str, Any]] = []
    blocks: list[str] = []
    total_chars = 0
    truncated = False

    for article, cited_item in zip(ordered_articles, ordered_cited):
        block = article.prompt_block()
        sep_len = 2 if blocks else 0
        if not blocks:
            if len(block) > max_chars:
                keep_len = max(0, max_chars - len(TRUNCATION_MARKER))
                block = block[:keep_len].rstrip() + TRUNCATION_MARKER
                truncated = True
            blocks.append(block)
            kept_articles.append(article)
            kept_cited.append(cited_item)
            total_chars = len(block)
            continue
        if total_chars + sep_len + len(block) > max_chars:
            truncated = True
            break
        blocks.append(block)
        kept_articles.append(article)
        kept_cited.append(cited_item)
        total_chars += sep_len + len(block)

    kept_keys = {a.key for a in kept_articles}
    kept_payloads = [p for p in payloads if (p.get("source_document"), p.get("dieu_number")) in kept_keys]
    grounding = guard.grounding_from_payloads(kept_payloads)
    return LegalContext(
        articles=kept_articles,
        articles_by_key={a.key: a for a in kept_articles},
        cited_articles=kept_cited,
        grounding=grounding,
        prompt_text="\n\n".join(blocks),
        truncated=truncated,
        dropped_articles=len(ordered_articles) - len(kept_articles),
    )


def validate_quiz_question(raw: Any, legal_context: LegalContext) -> tuple[dict[str, Any] | None, list[str]]:
    """Validates one LLM-generated question against MCQ rules, loaded pack, quote match, and Rule 9."""
    if not isinstance(raw, dict):
        return None, ["invalid_item_type"]

    reasons: list[str] = []
    source_short = str(raw.get("source_document") or "").strip().upper()
    dieu_number = str(raw.get("dieu_number") or "").strip()
    evidence_quote = str(raw.get("evidence_quote") or "").strip()
    question_text = str(raw.get("question_text") or "").strip()
    explanation = str(raw.get("explanation") or "").strip()
    mcq_correct = str(raw.get("mcq_correct") or "").strip()
    raw_options = raw.get("mcq_options")
    mcq_options = [str(o).strip() for o in raw_options] if isinstance(raw_options, list) else []

    if not question_text or not explanation or any(not o for o in mcq_options):
        reasons.append("empty_required_field")

    mcq_candidate = {
        "question_type": "mcq_4choice",
        "mcq_options": mcq_options,
        "mcq_correct": mcq_correct,
    }
    if not is_valid_mcq_question(mcq_candidate):
        reasons.append("invalid_mcq_format")

    doc_name = _SHORT_TO_DOC.get(source_short)
    article = legal_context.articles_by_key.get((doc_name, dieu_number)) if doc_name else None
    if article is None:
        reasons.append("article_not_in_pack")
    else:
        norm_quote = normalize_for_match(evidence_quote, strip_pdf_noise=True)
        if len(norm_quote) < MIN_EVIDENCE_QUOTE_CHARS:
            reasons.append("quote_too_short")
        else:
            article_norm = normalize_for_match(article.prompt_block(), strip_pdf_noise=True)
            if norm_quote not in article_norm:
                reasons.append("quote_not_in_article")

    # Pair-level Rule 9 check across question_text, all 4 options, and explanation.
    texts_to_check = [
        ("question", question_text),
        *((f"option_{idx}", opt) for idx, opt in enumerate(mcq_options, start=1)),
        ("explanation", explanation),
    ]
    for field_label, content in texts_to_check:
        if not content:
            continue
        check_res = guard.check(content, legal_context.grounding)
        if not check_res.ok:
            for finding in check_res.hard:
                reasons.append(f"rule9:{field_label}:{finding.kind}")

    if reasons:
        return None, sorted(set(reasons))

    cleaned = {
        "source_document": source_short,
        "dieu_number": dieu_number,
        "evidence_quote": evidence_quote,
        "question_text": question_text,
        "mcq_options": mcq_options,
        "mcq_correct": mcq_correct,
        "explanation": explanation,
    }
    return cleaned, []


def _parse_questions_json(raw_text: str) -> tuple[list[Any], list[str]]:
    try:
        parsed = json.loads(raw_text)
    except ValueError:
        return [], ["invalid_json"]
    if not isinstance(parsed, dict) or not isinstance(parsed.get("questions"), list):
        return [], ["invalid_schema"]
    return parsed["questions"], []


async def generate_note_quiz(
    *,
    note_text: str,
    legal_context: LegalContext,
    settings: Settings,
    call_fn=None,
    rng: random.Random | None = None,
) -> NoteQuizGenerationResult:
    """Generates up to 5 guarded questions from `legal_context`, with at most 1 retry.

    `call_fn`: optional injectable callable matching `generate_json_with_usage` for dry-runs/tests.
    `rng`: optional random.Random instance for deterministic option shuffling in tests.
    """
    invoke = call_fn or generate_json_with_usage
    masked_note, _ = guard.mask_unverified_citations(
        note_text[:MAX_NOTE_EXCERPT_CHARS],
        legal_context.grounding,
        UNVERIFIED_NOTE_DIEU_PLACEHOLDER,
    )

    accepted: list[dict[str, Any]] = []
    seen_questions: set[str] = set()
    attempt_stats: list[AttemptStats] = []
    last_reasons: list[str] = []

    async def _run_attempt(
        attempt_num: int,
        requested: int,
        retry_reasons: list[str] | None,
        existing: list[str] | None,
    ) -> tuple[list[dict[str, Any]], list[str]]:
        user_prompt = build_note_quiz_user_prompt(
            legal_context_text=legal_context.prompt_text,
            note_excerpt=masked_note,
            target_count=requested,
            retry_reasons=retry_reasons,
            existing_questions=existing,
        )
        res: GeminiJsonResult = await asyncio.to_thread(
            invoke,
            NOTE_QUIZ_SYSTEM_PROMPT,
            user_prompt,
            settings,
            NOTE_QUIZ_RESPONSE_SCHEMA,
            thinking_level=QUIZ_THINKING_LEVEL,
            temperature=QUIZ_TEMPERATURE,
        )
        raw_items, parse_errors = _parse_questions_json(res.text)
        valid_batch: list[dict[str, Any]] = []
        reasons: list[str] = list(parse_errors)
        rejected_items: list[dict[str, Any]] = []
        rejected = 0
        local_seen: set[str] = set()
        for item in raw_items:
            cleaned, item_reasons = validate_quiz_question(item, legal_context)
            if cleaned is None:
                rejected += 1
                reasons.extend(item_reasons)
                rejected_items.append({
                    "attempt": attempt_num,
                    "reason": ", ".join(item_reasons),
                    "reasons": item_reasons,
                    "source_document": str(item.get("source_document") or "").strip().upper()
                    if isinstance(item, dict) else "",
                    "dieu_number": str(item.get("dieu_number") or "").strip()
                    if isinstance(item, dict) else "",
                    "evidence_quote": str(item.get("evidence_quote") or "")
                    if isinstance(item, dict) else "",
                })
                continue
            q_key = normalize_for_match(cleaned["question_text"])
            if q_key in local_seen or (existing is not None and q_key in seen_questions):
                rejected += 1
                reasons.append("duplicate_question")
                rejected_items.append({
                    "attempt": attempt_num,
                    "reason": "duplicate_question",
                    "reasons": ["duplicate_question"],
                    "source_document": cleaned["source_document"],
                    "dieu_number": cleaned["dieu_number"],
                    "evidence_quote": cleaned["evidence_quote"],
                })
                continue
            local_seen.add(q_key)
            valid_batch.append(cleaned)

        attempt_stats.append(AttemptStats(
            attempt=attempt_num,
            requested=requested,
            returned=len(raw_items),
            accepted=len(valid_batch),
            rejected=rejected,
            rejection_reasons=sorted(set(reasons)),
            model=res.model,
            latency_seconds=round(res.latency_seconds, 3),
            prompt_tokens=res.prompt_tokens,
            output_tokens=res.output_tokens,
            thinking_tokens=res.thinking_tokens,
            cached_tokens=res.cached_tokens,
            rejected_items=rejected_items,
        ))
        return valid_batch, sorted(set(reasons))

    # Attempt 1: ask for full set of 5 questions.
    batch1, reasons1 = await _run_attempt(1, TARGET_QUESTIONS, None, None)
    for q in batch1[:TARGET_QUESTIONS]:
        seen_questions.add(normalize_for_match(q["question_text"]))
        accepted.append(q)
    last_reasons = reasons1

    # Attempt 2 (at most 1 retry): run when fewer than TARGET_QUESTIONS passed.
    if len(accepted) < TARGET_QUESTIONS:
        failed_count = TARGET_QUESTIONS - len(accepted)
        if failed_count >= 3:
            # >= 3 failed: regenerate full set of 5, then merge valid non-duplicates up to 5.
            retry_reasons = reasons1 or ["insufficient_valid_questions"]
            batch2, reasons2 = await _run_attempt(2, TARGET_QUESTIONS, retry_reasons, None)
            merged: list[dict[str, Any]] = []
            merged_seen: set[str] = set()
            for q in [*batch2, *accepted]:
                q_key = normalize_for_match(q["question_text"])
                if q_key in merged_seen:
                    continue
                merged_seen.add(q_key)
                merged.append(q)
                if len(merged) == TARGET_QUESTIONS:
                    break
            accepted = merged
            last_reasons = sorted(set([*reasons1, *reasons2]))
        else:
            # Only 1-2 failed: regenerate just the missing count while keeping already-valid ones.
            retry_reasons = reasons1 or ["insufficient_valid_questions"]
            batch2, reasons2 = await _run_attempt(
                2,
                failed_count,
                retry_reasons,
                [q["question_text"] for q in accepted],
            )
            for q in batch2:
                q_key = normalize_for_match(q["question_text"])
                if q_key not in seen_questions and len(accepted) < TARGET_QUESTIONS:
                    seen_questions.add(q_key)
                    accepted.append(q)
            last_reasons = sorted(set([*reasons1, *reasons2]))

    if len(accepted) < MIN_ACCEPTED_QUESTIONS:
        logger.warning(
            "Note quiz failed closed: accepted=%d attempts=%d reasons=%s",
            len(accepted), len(attempt_stats), last_reasons[:10],
        )
        raise NoteQuizGenerationFailed(
            last_reasons, len(accepted), len(attempt_stats), attempt_stats=attempt_stats
        )

    final_questions = [
        {"question_id": f"nq-{idx}", **shuffle_mcq_options(q, rng=rng)}
        for idx, q in enumerate(accepted[:TARGET_QUESTIONS], start=1)
    ]
    return NoteQuizGenerationResult(
        questions=final_questions,
        cited_articles=legal_context.cited_articles,
        attempts=len(attempt_stats),
        attempt_stats=attempt_stats,
        truncated_context=legal_context.truncated,
    )


async def load_legal_context_from_qdrant(
    selected_articles: list[dict[str, Any]],
    settings: Settings,
    qdrant_client: QdrantClient,
) -> LegalContext:
    """Fetches exact statutory payloads from Qdrant (0 LLM, 0 embedding) and builds LegalContext."""
    request = build_fetch_request(selected_articles)
    payloads = await asyncio.to_thread(fetch_payloads, qdrant_client, settings.qdrant_collection, request)
    return build_legal_context(selected_articles, payloads)


def strip_answer_key(questions: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Client-safe question list: strips mcq_correct, explanation, and evidence_quote."""
    return [
        {
            "question_id": q["question_id"],
            "question_text": q["question_text"],
            "mcq_options": list(q["mcq_options"]),
            "source_document": q["source_document"],
            "dieu_number": q["dieu_number"],
        }
        for q in questions
    ]


def grade_note_quiz(
    stored_questions: list[dict[str, Any]],
    submitted_answers: list[dict[str, str]],
) -> tuple[int, int, list[dict[str, Any]], list[dict[str, Any]]]:
    """Server-side grading against stored questions. Raises ValueError on unknown question_id."""
    by_id = {q["question_id"]: q for q in stored_questions}
    results: list[dict[str, Any]] = []
    stored_answers: list[dict[str, Any]] = []
    seen: set[str] = set()
    for ans in submitted_answers:
        qid = ans["question_id"]
        if qid not in by_id or qid in seen:
            raise ValueError(f"Unknown or duplicate question_id: {qid}")
        seen.add(qid)
        q = by_id[qid]
        selected = ans["selected_option"]
        is_correct = grade_mcq_answer(q, selected)
        results.append({
            "question_id": qid,
            "is_correct": is_correct,
            "mcq_correct": q["mcq_correct"],
            "source_document": q["source_document"],
            "dieu_number": q["dieu_number"],
            "evidence_quote": q["evidence_quote"],
            "explanation": q["explanation"],
        })
        stored_answers.append({
            "question_id": qid,
            "selected_option": selected,
            "is_correct": is_correct,
        })
    score = sum(1 for r in results if r["is_correct"])
    return score, len(results), results, stored_answers
