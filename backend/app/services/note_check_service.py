"""B7: Detect direct statutory contradictions in a student's study note.

Reuses B8-1's deterministic statutory context loader (notes_catalog.cited_articles +
trial_legal_pack - 0 embeddings, 0 HyDE, 0 re-rank) and calls Gemini once in structured JSON
mode with `thinking_level="low"` and `temperature=0.0` (proven in Vở ghi measurements to
eliminate false contradictions on derived deadline arithmetic).

Every candidate flag must pass fail-closed code guards:
  1. Valid schema fields (`source_document`, `dieu_number`, `category`, `confidence`, `brief_reason`).
  2. `(source_document, dieu_number)` present in the loaded `LegalContext`.
  3. Verbatim `note_excerpt` (>= 8 normalised chars) found inside the original note text.
  4. Verbatim `law_quote` (>= 15 normalised chars) found inside that exact loaded article
     after PDF artifact cleanup (`strip_pdf_noise=True`).
  5. Pair-level Rule 9 check (`rag_citation_guard.check`) on `brief_reason`.

Deduplicates kept flags by `(source_document, dieu_number, normalised note_excerpt)`.
Retries at most ONCE, and ONLY when JSON/schema parsing fails (never retries on `flags == []`).
Runtime API and DB cache persist only `confidence == "high"` flags; `medium_flags` and
`dropped_flags` are returned for offline/live evaluation diagnostics.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
from dataclasses import dataclass, field
from typing import Any

from app.core.config import Settings
from app.core.logging import get_logger
from app.prompts.note_check_prompts import (
    NOTE_CHECK_PROMPT_VERSION,
    NOTE_CHECK_RESPONSE_SCHEMA,
    NOTE_CHECK_SYSTEM_PROMPT,
    build_note_check_user_prompt,
)
from app.services import rag_citation_guard as guard
from app.services.gemini_client import GeminiJsonResult, generate_json_with_usage
from app.services.note_quiz_service import (
    LegalContext,
    _SHORT_TO_DOC,
    build_legal_context,
    load_legal_context_from_qdrant,
    normalize_for_match,
    select_note_articles,
    strip_pdf_artifacts,
)

logger = get_logger(__name__)

NOTE_CHECK_MAX_CHARS = 6_000
MAX_ARTICLES_PER_CHECK = 8
MAX_LEGAL_CONTEXT_CHARS = 12_000
MIN_NOTE_EXCERPT_CHARS = 8
MIN_LAW_QUOTE_CHARS = 15
MAX_BRIEF_REASON_CHARS = 180
CHECK_THINKING_LEVEL = "low"
CHECK_TEMPERATURE = 0.0
UNVERIFIED_NOTE_DIEU_PLACEHOLDER = "[Điều chưa xác thực]"

VALID_CATEGORIES = frozenset({
    "number_or_deadline",
    "authority_or_subject",
    "condition_or_effect",
    "calculation_error",
    "wrong_article",
})
VALID_CONFIDENCES = frozenset({"high", "medium"})

__all__ = [
    "CHECK_TEMPERATURE",
    "CHECK_THINKING_LEVEL",
    "CheckAttemptStats",
    "LegalContext",
    "MAX_ARTICLES_PER_CHECK",
    "MAX_BRIEF_REASON_CHARS",
    "MAX_LEGAL_CONTEXT_CHARS",
    "MIN_LAW_QUOTE_CHARS",
    "MIN_NOTE_EXCERPT_CHARS",
    "NOTE_CHECK_MAX_CHARS",
    "NOTE_CHECK_PROMPT_VERSION",
    "NoteCheckGenerationFailed",
    "NoteCheckResult",
    "build_legal_context",
    "check_note_contradictions",
    "compute_note_content_hash",
    "load_legal_context_from_qdrant",
    "normalize_for_match",
    "select_note_articles",
    "strip_pdf_artifacts",
    "validate_check_flag",
]


class NoteCheckGenerationFailed(Exception):
    """Raised when Gemini fails to return valid JSON/schema after retry."""

    def __init__(
        self,
        reasons: list[str],
        attempts: int,
        attempt_stats: list["CheckAttemptStats"] | None = None,
    ):
        super().__init__(f"note check generation failed after {attempts} attempts: {reasons}")
        self.reasons = reasons
        self.attempts = attempts
        self.attempt_stats = list(attempt_stats) if attempt_stats else []


@dataclass
class CheckAttemptStats:
    attempt: int
    raw_flag_count: int
    high_count: int
    medium_count: int
    dropped_count: int
    parse_errors: list[str]
    model: str
    latency_seconds: float
    prompt_tokens: int
    output_tokens: int
    thinking_tokens: int
    cached_tokens: int


@dataclass
class NoteCheckResult:
    flags: list[dict[str, Any]]           # confidence == "high" only (persisted & returned by API)
    medium_flags: list[dict[str, Any]]    # confidence == "medium" (eval diagnostics only)
    dropped_flags: list[dict[str, Any]]   # rejected by code guards with reasons
    cited_articles: list[dict[str, Any]]
    prompt_version: str = NOTE_CHECK_PROMPT_VERSION
    attempts: int = 1
    attempt_stats: list[CheckAttemptStats] = field(default_factory=list)
    truncated_context: bool = False
    analysis: str = ""                    # internal self-check scratchpad (eval only; never exposed/stored)


def compute_note_content_hash(note_text: str) -> str:
    """Deterministic SHA-256 hex digest of the full note text used for cache keys."""
    return hashlib.sha256((note_text or "").encode("utf-8")).hexdigest()


def _clamp_brief_reason(text: str) -> str:
    cleaned = " ".join(text.split()).strip()
    if len(cleaned) <= MAX_BRIEF_REASON_CHARS:
        return cleaned
    return cleaned[: MAX_BRIEF_REASON_CHARS - 1].rstrip() + "…"


def validate_check_flag(
    raw: Any,
    *,
    note_text_norm: str,
    legal_context: LegalContext,
) -> tuple[dict[str, Any] | None, list[str]]:
    """Fail-closed validation of one candidate contradiction flag (0 LLM)."""
    if not isinstance(raw, dict):
        return None, ["invalid_item_type"]

    reasons: list[str] = []
    source_short = str(raw.get("source_document") or "").strip().upper()
    dieu_number = str(raw.get("dieu_number") or "").strip()
    note_excerpt = str(raw.get("note_excerpt") or "").strip()
    law_quote = str(raw.get("law_quote") or "").strip()
    category = str(raw.get("category") or "").strip()
    confidence = str(raw.get("confidence") or "").strip().lower()
    brief_reason = _clamp_brief_reason(str(raw.get("brief_reason") or ""))

    if not brief_reason:
        reasons.append("empty_brief_reason")
    if category not in VALID_CATEGORIES:
        reasons.append("invalid_category")
    if confidence not in VALID_CONFIDENCES:
        reasons.append("invalid_confidence")

    norm_excerpt = normalize_for_match(note_excerpt)
    if len(norm_excerpt) < MIN_NOTE_EXCERPT_CHARS:
        reasons.append("note_excerpt_too_short")
    elif norm_excerpt not in note_text_norm:
        reasons.append("note_excerpt_not_in_note")

    doc_name = _SHORT_TO_DOC.get(source_short)
    article = legal_context.articles_by_key.get((doc_name, dieu_number)) if doc_name else None
    if article is None:
        reasons.append("article_not_in_pack")
    else:
        norm_quote = normalize_for_match(law_quote, strip_pdf_noise=True)
        if len(norm_quote) < MIN_LAW_QUOTE_CHARS:
            reasons.append("law_quote_too_short")
        else:
            article_norm = normalize_for_match(article.prompt_block(), strip_pdf_noise=True)
            if norm_quote not in article_norm:
                reasons.append("law_quote_not_in_article")

    if brief_reason:
        check_res = guard.check(brief_reason, legal_context.grounding)
        if not check_res.ok:
            for finding in check_res.hard:
                reasons.append(f"rule9:brief_reason:{finding.kind}")

    if reasons:
        return None, sorted(set(reasons))

    cleaned = {
        "source_document": source_short,
        "dieu_number": dieu_number,
        "note_excerpt": note_excerpt,
        "law_quote": law_quote,
        "category": category,
        "confidence": confidence,
        "brief_reason": brief_reason,
    }
    return cleaned, []


def _parse_flags_json(raw_text: str) -> tuple[list[Any], str, list[str]]:
    try:
        parsed = json.loads(raw_text)
    except ValueError:
        return [], "", ["invalid_json"]
    if not isinstance(parsed, dict) or not isinstance(parsed.get("flags"), list):
        return [], "", ["invalid_schema"]
    analysis = str(parsed.get("analysis") or "").strip()
    return parsed["flags"], analysis, []


def _deduplicate_flags(valid_flags: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Deduplicates flags by (source_document, dieu_number, normalised note_excerpt).

    When duplicates exist with different confidences, preserves the `high` confidence one.
    """
    best_by_key: dict[tuple[str, str, str], dict[str, Any]] = {}
    order: list[tuple[str, str, str]] = []
    dropped_dupes: list[dict[str, Any]] = []

    for flag in valid_flags:
        key = (
            flag["source_document"],
            flag["dieu_number"],
            normalize_for_match(flag["note_excerpt"]),
        )
        existing = best_by_key.get(key)
        if existing is None:
            best_by_key[key] = flag
            order.append(key)
            continue
        if existing["confidence"] != "high" and flag["confidence"] == "high":
            dropped_dupes.append({
                "reasons": ["duplicate_flag"],
                "source_document": existing["source_document"],
                "dieu_number": existing["dieu_number"],
                "confidence": existing["confidence"],
                "category": existing["category"],
                "note_excerpt": existing["note_excerpt"],
                "law_quote": existing["law_quote"],
            })
            best_by_key[key] = flag
        else:
            dropped_dupes.append({
                "reasons": ["duplicate_flag"],
                "source_document": flag["source_document"],
                "dieu_number": flag["dieu_number"],
                "confidence": flag["confidence"],
                "category": flag["category"],
                "note_excerpt": flag["note_excerpt"],
                "law_quote": flag["law_quote"],
            })

    return [best_by_key[k] for k in order], dropped_dupes


async def check_note_contradictions(
    *,
    note_text: str,
    legal_context: LegalContext,
    settings: Settings,
    call_fn=None,
) -> NoteCheckResult:
    """Runs B7 contradiction detection with fail-closed code guards and at most 1 JSON-parse retry.

    `call_fn`: optional injectable callable matching `generate_json_with_usage` for dry-runs/tests.
    """
    invoke = call_fn or generate_json_with_usage
    bounded_note = note_text[:NOTE_CHECK_MAX_CHARS]
    note_text_norm = normalize_for_match(bounded_note)
    masked_note, _ = guard.mask_unverified_citations(
        bounded_note,
        legal_context.grounding,
        UNVERIFIED_NOTE_DIEU_PLACEHOLDER,
    )

    attempt_stats: list[CheckAttemptStats] = []
    last_parse_errors: list[str] = []

    for attempt_num in (1, 2):
        retry_reason = "; ".join(last_parse_errors) if attempt_num == 2 else None
        user_prompt = build_note_check_user_prompt(
            legal_context_text=legal_context.prompt_text,
            note_text=masked_note,
            retry_reason=retry_reason,
        )
        res: GeminiJsonResult = await asyncio.to_thread(
            invoke,
            NOTE_CHECK_SYSTEM_PROMPT,
            user_prompt,
            settings,
            NOTE_CHECK_RESPONSE_SCHEMA,
            thinking_level=CHECK_THINKING_LEVEL,
            temperature=CHECK_TEMPERATURE,
        )
        raw_flags, analysis, parse_errors = _parse_flags_json(res.text)
        if parse_errors:
            last_parse_errors = parse_errors
            attempt_stats.append(CheckAttemptStats(
                attempt=attempt_num,
                raw_flag_count=0,
                high_count=0,
                medium_count=0,
                dropped_count=0,
                parse_errors=parse_errors,
                model=res.model,
                latency_seconds=round(res.latency_seconds, 3),
                prompt_tokens=res.prompt_tokens,
                output_tokens=res.output_tokens,
                thinking_tokens=res.thinking_tokens,
                cached_tokens=res.cached_tokens,
            ))
            continue

        valid_flags: list[dict[str, Any]] = []
        dropped_flags: list[dict[str, Any]] = []
        for item in raw_flags:
            cleaned, item_reasons = validate_check_flag(
                item,
                note_text_norm=note_text_norm,
                legal_context=legal_context,
            )
            if cleaned is None:
                dropped_flags.append({
                    "reasons": item_reasons,
                    "source_document": str(item.get("source_document") or "").strip().upper()
                    if isinstance(item, dict) else "",
                    "dieu_number": str(item.get("dieu_number") or "").strip()
                    if isinstance(item, dict) else "",
                    "confidence": str(item.get("confidence") or "").strip().lower()
                    if isinstance(item, dict) else "",
                    "category": str(item.get("category") or "").strip()
                    if isinstance(item, dict) else "",
                    "note_excerpt": str(item.get("note_excerpt") or "")
                    if isinstance(item, dict) else "",
                    "law_quote": str(item.get("law_quote") or "")
                    if isinstance(item, dict) else "",
                })
                continue
            valid_flags.append(cleaned)

        deduped, dupe_dropped = _deduplicate_flags(valid_flags)
        dropped_flags.extend(dupe_dropped)

        high_flags = [f for f in deduped if f["confidence"] == "high"]
        medium_flags = [f for f in deduped if f["confidence"] == "medium"]
        attempt_stats.append(CheckAttemptStats(
            attempt=attempt_num,
            raw_flag_count=len(raw_flags),
            high_count=len(high_flags),
            medium_count=len(medium_flags),
            dropped_count=len(dropped_flags),
            parse_errors=[],
            model=res.model,
            latency_seconds=round(res.latency_seconds, 3),
            prompt_tokens=res.prompt_tokens,
            output_tokens=res.output_tokens,
            thinking_tokens=res.thinking_tokens,
            cached_tokens=res.cached_tokens,
        ))
        return NoteCheckResult(
            flags=high_flags,
            medium_flags=medium_flags,
            dropped_flags=dropped_flags,
            cited_articles=legal_context.cited_articles,
            prompt_version=NOTE_CHECK_PROMPT_VERSION,
            attempts=attempt_num,
            attempt_stats=attempt_stats,
            truncated_context=legal_context.truncated,
            analysis=analysis,
        )

    logger.warning(
        "Note check failed closed after %d attempts: reasons=%s",
        len(attempt_stats), last_parse_errors,
    )
    raise NoteCheckGenerationFailed(
        last_parse_errors or ["invalid_json"],
        len(attempt_stats),
        attempt_stats=attempt_stats,
    )
