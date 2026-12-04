"""Vở ghi v2 - the BLTTHS chapter list and the Điều lookup behind `chapter`, `cited_articles` and
the chapter suggestion (docs/vo-ghi/API-CONTRACT.md).

Everything here comes from the corpus as it is in Qdrant (the same points ingestion/chunks.json
was upserted from), never from a hand-written list: one scroll per code over the legal_text points,
payload fields only (no chunk_text), built once per process and cached. Nothing here calls an LLM.

Corpus facts this module relies on (checked against ingestion/chunks.json on 2026-12-04):
- every BLTTHS / BLHS legal_text point has chuong_number (Roman numeral) and chuong_title, and every
  Điều sits in exactly one chương;
- BLTTHS has 35 chương in the corpus: chương XXVIII and Điều 413-430 are absent (a footnote that
  bled into chương XXIX's title says "Chương này được bãi bỏ theo quy định tại điểm i khoản 2 Điều
  177 của Luật Tư pháp chưa thành niên số 59/2024/QH15"). The list therefore has no XXVIII;
- some chuong_title values carry footnote text of Luật 99/2025/QH15 that the PDF extraction glued
  into the heading (XVIII, XXIX, XXXI, XXXIV). clean_chuong_title removes it - see there.
"""
from __future__ import annotations

import asyncio
import re
import threading
import time
from collections import Counter
from dataclasses import dataclass, field
from typing import Any, Iterable

from qdrant_client import QdrantClient
from qdrant_client.models import FieldCondition, Filter, MatchValue

from app.core.logging import get_logger, log_exception_without_message
from app.services.rag_citation_guard import CORE_DOCUMENTS, CORE_SHORT_NAMES, _resolve_bare_from_text
from app.services.trial_config import BLTTHS_DOCUMENT
from app.services.trial_rule9 import extract_citations

logger = get_logger(__name__)

Pair = tuple[str, str]

# A note names at most this many distinct Điều in cited_articles; the rest are dropped (a 20000-
# character note listing every Điều of a chương is a table of contents, not a set of citations).
MAX_CITED_ARTICLES = 60
# After a failed load, wait this long before asking Qdrant again, so an outage does not turn every
# note save into a slow Qdrant timeout.
_RETRY_AFTER_FAILURE_SECONDS = 30.0
_SCROLL_PAGE = 512
_PAYLOAD_FIELDS = ["source_document", "law_version", "dieu_number", "dieu_title", "chuong_number",
                   "chuong_title", "is_repealed"]
_ROMAN = re.compile(r"^[IVXLC]{1,8}$")
_DIGITS_ONLY = re.compile(r"^\d+$")


@dataclass(frozen=True)
class Chapter:
    number: str          # Roman numeral as in the corpus ("VII")
    title: str
    dieu_from: str
    dieu_to: str
    dieu_count: int


@dataclass(frozen=True)
class ArticleInfo:
    document: str        # source_document
    dieu_number: str
    dieu_title: str | None
    law_version: str | None
    chapter: str | None  # BLTTHS chương; None for BLHS (the chapter field is BLTTHS-only)

    def as_cited(self) -> dict[str, Any]:
        return {"document": CORE_SHORT_NAMES[self.document], "law_version": self.law_version,
                "dieu_number": self.dieu_number, "dieu_title": self.dieu_title, "chapter": self.chapter}


@dataclass
class NotesCatalog:
    chapters: list[Chapter] = field(default_factory=list)
    articles: dict[Pair, ArticleInfo] = field(default_factory=dict)

    def chapter_numbers(self) -> set[str]:
        return {c.number for c in self.chapters}


def _dieu_sort_key(dieu: str) -> tuple[int, str]:
    match = re.match(r"\d+", dieu)
    return (int(match.group()) if match else 10**6, dieu)


def _is_heading_word(token: str) -> bool:
    return (any(ch.isalpha() for ch in token) and not any(ch.isdigit() for ch in token)
            and token == token.upper())


def clean_chuong_title(raw: str | None) -> str:
    """Drops footnote text glued into a chương heading. Headings are upper case in the corpus; the
    glued footnotes are sentence case and carry numbers ("134 Cụm từ “Viện kiểm sát cùng cấp” được
    thay thế ... năm 2025."). A word is kept when it has letters, no digit and no lower-case letter;
    a number is kept only between two such words ("NGƯỜI DƯỚI 18 TUỔI", BLHS chương XII). For every
    heading without a footnote this returns the heading unchanged (test_notes_v2 checks all of them
    against chunks.json)."""
    tokens = (raw or "").split()
    kept = []
    for index, token in enumerate(tokens):
        if _is_heading_word(token):
            kept.append(token)
        elif (_DIGITS_ONLY.match(token) and 0 < index < len(tokens) - 1
              and _is_heading_word(tokens[index - 1]) and _is_heading_word(tokens[index + 1])):
            kept.append(token)
    return " ".join(kept)


def build_catalog(payloads: Iterable[dict[str, Any]]) -> NotesCatalog:
    """Pure: BLTTHS/BLHS legal_text payloads -> chapter list (BLTTHS) and the article table. A Điều
    whose every point is is_repealed is left out of the article table, as the trial pack and the
    rule 9 lookup leave it out."""
    grouped: dict[Pair, list[dict[str, Any]]] = {}
    for payload in payloads:
        document, dieu = payload.get("source_document"), payload.get("dieu_number")
        if document not in CORE_DOCUMENTS or not dieu:
            continue
        grouped.setdefault((document, dieu), []).append(payload)

    articles: dict[Pair, ArticleInfo] = {}
    chapter_dieu: dict[str, list[str]] = {}
    chapter_titles: dict[str, Counter[str]] = {}
    for (document, dieu), points in grouped.items():
        first = points[0]
        chuong = next((p.get("chuong_number") for p in points if p.get("chuong_number")), None)
        if document == BLTTHS_DOCUMENT and chuong:
            chapter_dieu.setdefault(chuong, []).append(dieu)
            for p in points:
                if p.get("chuong_title"):
                    chapter_titles.setdefault(chuong, Counter())[clean_chuong_title(p["chuong_title"])] += 1
        if all(p.get("is_repealed") for p in points):
            continue
        title = next((p.get("dieu_title") for p in points if p.get("dieu_title")), None)
        articles[(document, dieu)] = ArticleInfo(
            document=document, dieu_number=dieu, dieu_title=title, law_version=first.get("law_version"),
            chapter=chuong if document == BLTTHS_DOCUMENT else None)

    chapters = []
    for number, dieu_list in chapter_dieu.items():
        ordered = sorted(dieu_list, key=_dieu_sort_key)
        title = chapter_titles.get(number, Counter()).most_common(1)
        chapters.append(Chapter(number=number, title=title[0][0] if title else "", dieu_from=ordered[0],
                                dieu_to=ordered[-1], dieu_count=len(ordered)))
    chapters.sort(key=lambda c: _dieu_sort_key(c.dieu_from))
    return NotesCatalog(chapters=chapters, articles=articles)


def fetch_catalog_payloads(client: QdrantClient, collection: str) -> list[dict[str, Any]]:
    """Blocking: every BLTTHS/BLHS legal_text point, payload fields only (~1.2k points)."""
    payloads: list[dict[str, Any]] = []
    for document in CORE_DOCUMENTS:
        offset = None
        while True:
            points, offset = client.scroll(
                collection_name=collection,
                scroll_filter=Filter(must=[
                    FieldCondition(key="source_type", match=MatchValue(value="legal_text")),
                    FieldCondition(key="source_document", match=MatchValue(value=document)),
                ]),
                limit=_SCROLL_PAGE, offset=offset, with_payload=_PAYLOAD_FIELDS, with_vectors=False,
            )
            payloads.extend(p.payload for p in points)
            if offset is None:
                break
    return payloads


class CatalogUnavailable(Exception):
    """Qdrant could not be read; callers degrade (no chapter list, cited_articles left null)."""


class _CatalogCache:
    def __init__(self) -> None:
        self._catalog: NotesCatalog | None = None
        self._failed_at: float | None = None
        self._lock = threading.Lock()

    def get(self, client: QdrantClient | None, collection: str) -> NotesCatalog:
        if self._catalog is not None:
            return self._catalog
        with self._lock:
            if self._catalog is not None:
                return self._catalog
            if self._failed_at is not None and time.monotonic() - self._failed_at < _RETRY_AFTER_FAILURE_SECONDS:
                raise CatalogUnavailable()
            try:
                if client is None:
                    raise RuntimeError("no Qdrant client")
                catalog = build_catalog(fetch_catalog_payloads(client, collection))
                if not catalog.chapters:
                    raise RuntimeError("empty catalog")
            except Exception as error:
                self._failed_at = time.monotonic()
                log_exception_without_message(logger, "Notes catalog could not be loaded from Qdrant")
                raise CatalogUnavailable() from error
            self._catalog = catalog
            self._failed_at = None
            logger.info("Notes catalog loaded: %d BLTTHS chapters, %d articles",
                        len(catalog.chapters), len(catalog.articles))
            return catalog

    def set_for_tests(self, catalog: NotesCatalog | None) -> None:
        self._catalog, self._failed_at = catalog, None


catalog_cache = _CatalogCache()


def get_catalog(client: QdrantClient | None, collection: str) -> NotesCatalog:
    return catalog_cache.get(client, collection)


async def get_catalog_async(client: QdrantClient | None, collection: str) -> NotesCatalog | None:
    """None when the catalog cannot be loaded (the caller degrades)."""
    try:
        return await asyncio.to_thread(get_catalog, client, collection)
    except CatalogUnavailable:
        return None


def cited_articles(note_text: str, catalog: NotesCatalog) -> list[dict[str, Any]]:
    """The BLTTHS/BLHS Điều a note mentions, parsed with the shared citation parser
    (trial_rule9.extract_citations, as Rule 9 does), in order of first mention, deduplicated by
    (văn bản, Điều) pair.

    - "Điều N" with no law name takes the law the same note names for N elsewhere (the guard's
      _resolve_bare_from_text), otherwise BLTTHS (this is a BLTTHS notebook).
    - "Điều N" of another document (Thông tư, Nghị định, Luật ...) is not listed.
    - A pair the corpus does not have (or has only as a repealed Điều) is not listed: a made-up
      "Điều 999" never becomes a chip."""
    seen: set[Pair] = set()
    out: list[dict[str, Any]] = []
    for citation in _resolve_bare_from_text(extract_citations(note_text)):
        if citation.law is None:
            document = BLTTHS_DOCUMENT
        elif citation.law in CORE_DOCUMENTS:
            document = citation.law
        else:
            continue
        pair = (document, citation.dieu)
        if pair in seen:
            continue
        seen.add(pair)
        info = catalog.articles.get(pair)
        if info is None:
            continue
        out.append(info.as_cited())
        if len(out) >= MAX_CITED_ARTICLES:
            break
    return out


def suggest_chapter(cited: list[dict[str, Any]] | None) -> str | None:
    """The BLTTHS chương most of the note's BLTTHS Điều belong to; a tie goes to the chương
    mentioned first. None when the note names no BLTTHS Điều. A suggestion only - never written to
    the note's `chapter`."""
    chapters = [c.get("chapter") for c in cited or [] if c.get("document") == "BLTTHS" and c.get("chapter")]
    if not chapters:
        return None
    counts = Counter(chapters)
    best = max(counts.values())
    return next(c for c in chapters if counts[c] == best)


def is_valid_chapter(value: str, catalog: NotesCatalog | None) -> bool:
    """With the catalog loaded: one of its chương. Without it (Qdrant down): a Roman numeral, so a
    save is not refused because of an outage elsewhere."""
    if catalog is not None:
        return value in catalog.chapter_numbers()
    return bool(_ROMAN.match(value))
