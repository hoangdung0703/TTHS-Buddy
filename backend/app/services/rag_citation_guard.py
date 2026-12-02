"""Rule 9 for Chat and Vở ghi, checked per (văn bản, Điều) PAIR - docs/rule9-stream/THIET-KE.md.

Citations are parsed with the mock trial's parser (trial_rule9.extract_citations), so Chat, Vở ghi
and the trial read "khoản 1 Điều 173 và điểm s khoản 1 Điều 51 Bộ luật Hình sự" the same way.

What the model may cite ("grounding") is every legal_text chunk it was given plus the Điều those
chunks themselves cross-reference. A cross-reference keeps the law named next to it inside the
chunk ("khoản 1 Điều 134 của Bộ luật Hình sự" inside a BLTTHS article is a BLHS pair); one with no
law name, or "Bộ luật này", belongs to the chunk's own document.

Each citation in an answer is classified:
- grounded: its pair is in the grounding;
- hard, triggers one regeneration (and the fallback if it survives):
  - "supplementable": a BLTTHS/BLHS pair outside the grounding that exists in the corpus. The
    caller looks it up (exact Qdrant lookup, no LLM call) and adds it to the context;
  - "supplementable_same_number": the same, but Điều N of the OTHER code was given - either the
    statute name is wrong or the answer really needs both codes' Điều N ("Điều 13 BLTTHS và Điều
    13 BLHS"). It is supplemented too, and the retry instruction names both titles so the model
    can tell them apart (measured 2026-12-02: forbidding it blocked a correct comparison);
  - "not_in_corpus": a BLTTHS/BLHS pair the corpus does not have (or only as a repealed Điều);
  - "wrong_law": "Điều N BLHS" that the corpus does not have while Điều N of BLTTHS was given (or
    the reverse) - the statute name is wrong;
  - "unknown_bare": "Điều N" with no law name anywhere in the answer and no N in the grounding;
- soft, logged only (the user's decision 2026-12-02, Q4: other documents are not hard-checked):
  - "other_law_ungrounded": a Thông tư/Nghị định/... citation whose number is not among the
    given chunks of documents other than BLTTHS/BLHS;
  - "ambiguous_law": "Điều N" with no law name where N belongs to several given documents.

Chips (cited_pairs) are built from the same parse, so a chip always matches the PAIR the answer
cited, never just the number.
"""
from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field
from typing import Any, Iterable

from app.services.trial_config import BLHS_DOCUMENT, BLTTHS_DOCUMENT
from app.services.trial_rule9 import OTHER_LAW, Citation, extract_citations

CORE_DOCUMENTS = (BLTTHS_DOCUMENT, BLHS_DOCUMENT)
CORE_SHORT_NAMES = {BLTTHS_DOCUMENT: "BLTTHS", BLHS_DOCUMENT: "BLHS"}

HARD_KINDS = ("supplementable", "supplementable_same_number", "not_in_corpus", "wrong_law", "unknown_bare")
SUPPLEMENTABLE_KINDS = ("supplementable", "supplementable_same_number")
SOFT_KINDS = ("other_law_ungrounded", "ambiguous_law")

# How far after "Điều N" to look for what identifies a non-core document ("02/2017", "Thông tư").
_OTHER_LAW_WINDOW = 90
_DOCUMENT_NUMBER = re.compile(r"\d+/\d{4}")
_DOCUMENT_KINDS = ("thông tư liên tịch", "thông tư", "nghị định", "nghị quyết", "quyết định", "luật tổ chức")

Pair = tuple[str, str]


def core_document_for_law_version(law_version: str | None) -> str | None:
    """Citation models (chips stored with a Chat turn) carry law_version only; both core codes'
    law_version strings in the corpus start with their short name."""
    version = (law_version or "").strip()
    if version.startswith("BLTTHS"):
        return BLTTHS_DOCUMENT
    if version.startswith("BLHS"):
        return BLHS_DOCUMENT
    return None


@dataclass
class Grounding:
    """Pairs the model was given. `other_numbers` holds the Điều numbers of chunks from documents
    other than BLTTHS/BLHS, which are checked softly by number."""
    pairs: set[Pair] = field(default_factory=set)
    cross_refs: set[Pair] = field(default_factory=set)
    other_numbers: set[str] = field(default_factory=set)

    def allows(self, pair: Pair) -> bool:
        return pair in self.pairs or pair in self.cross_refs

    def documents_with(self, dieu: str) -> set[str]:
        return {doc for doc, number in self.pairs | self.cross_refs if number == dieu}

    def extend_payloads(self, payloads: Iterable[dict[str, Any]]) -> "Grounding":
        for payload in payloads:
            document, dieu = payload["source_document"], payload["dieu_number"]
            if not dieu:
                continue
            self.pairs.add((document, dieu))
            if document not in CORE_DOCUMENTS:
                self.other_numbers.add(dieu)
            # Corpus text keeps the PDF's line wraps ("Điều 164 của Bộ luật\nnày"); the parser stops
            # at a newline, so the wrap is undone first (measured 2026-12-02: a false finding).
            for citation in extract_citations(" ".join((payload.get("chunk_text") or "").split())):
                if citation.law == OTHER_LAW:
                    continue
                ref_document = citation.law or document
                if (ref_document, citation.dieu) != (document, dieu):
                    self.cross_refs.add((ref_document, citation.dieu))
        return self

    def extend_text(self, text: str) -> "Grounding":
        """Grounding taken from an answer that already passed this check (the previous Chat turn,
        the conversation a scenario was built from): its resolved core pairs."""
        for citation in _resolve_bare_from_text(extract_citations(text)):
            if citation.law in CORE_DOCUMENTS:
                self.pairs.add((citation.law, citation.dieu))
        return self


def grounding_from_payloads(payloads: Iterable[dict[str, Any]]) -> Grounding:
    return Grounding().extend_payloads(payloads)


@dataclass(frozen=True)
class Finding:
    kind: str
    dieu: str
    document: str | None   # resolved core document, OTHER_LAW, or None

    def pair(self) -> Pair | None:
        return (self.document, self.dieu) if self.document in CORE_DOCUMENTS else None

    def label(self) -> str:
        name = CORE_SHORT_NAMES.get(self.document or "", "văn bản khác" if self.document == OTHER_LAW else "")
        return f"Điều {self.dieu} {name}".strip()


@dataclass
class CheckResult:
    hard: list[Finding] = field(default_factory=list)
    soft: list[Finding] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.hard

    def counts(self) -> dict[str, int]:
        return dict(Counter(f.kind for f in [*self.hard, *self.soft]))

    def hard_dieu_numbers(self) -> list[str]:
        """What chat_query_logs.rule9_ungrounded_dieu_numbers stores (unchanged shape: numbers)."""
        return sorted({f.dieu for f in self.hard})

    def supplementable_pairs(self) -> list[Pair]:
        return sorted({f.pair() for f in self.hard if f.kind in SUPPLEMENTABLE_KINDS and f.pair()})

    def same_number_pairs(self) -> list[Pair]:
        return sorted({f.pair() for f in self.hard if f.kind == "supplementable_same_number" and f.pair()})


def _resolve_bare_from_text(citations: list[Citation]) -> list[Citation]:
    """A bare "Điều N" takes the law the same answer names for N elsewhere, when that is one law:
    answers name the statute on first mention and write "(Điều 13)" afterwards."""
    named: dict[str, set[str]] = {}
    for citation in citations:
        if citation.law in CORE_DOCUMENTS:
            named.setdefault(citation.dieu, set()).add(citation.law)
    resolved = []
    for citation in citations:
        if citation.law is None and len(named.get(citation.dieu, ())) == 1:
            citation = Citation(citation.dieu, citation.khoan, citation.diem, next(iter(named[citation.dieu])),
                                citation.start, citation.end)
        resolved.append(citation)
    return resolved


def ungrounded_core_pairs(text: str, grounding: Grounding) -> list[Pair]:
    """BLTTHS/BLHS pairs the answer cites outside the grounding - what the caller must look up in
    the corpus before check() can tell "supplementable" from "not_in_corpus"."""
    pairs = set()
    for citation in _resolve_bare_from_text(extract_citations(text)):
        if citation.law in CORE_DOCUMENTS and not grounding.allows((citation.law, citation.dieu)):
            pairs.add((citation.law, citation.dieu))
    return sorted(pairs)


def check(text: str, grounding: Grounding, existing_pairs: set[Pair] | None = None) -> CheckResult:
    """`existing_pairs`: the ungrounded core pairs the corpus has (see ungrounded_core_pairs).
    None means "no lookup was made": every ungrounded core pair is then not_in_corpus-like hard."""
    existing = existing_pairs or set()
    result = CheckResult()
    seen: set[tuple[str, str | None, str]] = set()
    for citation in _resolve_bare_from_text(extract_citations(text)):
        document = citation.law
        finding: Finding | None = None
        if document == OTHER_LAW:
            if citation.dieu not in grounding.other_numbers:
                finding = Finding("other_law_ungrounded", citation.dieu, OTHER_LAW)
        elif document is None:
            candidates = grounding.documents_with(citation.dieu)
            if not candidates:
                finding = Finding("unknown_bare", citation.dieu, None)
            elif len(candidates) > 1:
                finding = Finding("ambiguous_law", citation.dieu, None)
        elif not grounding.allows((document, citation.dieu)):
            other_core = BLHS_DOCUMENT if document == BLTTHS_DOCUMENT else BLTTHS_DOCUMENT
            same_number_given = grounding.allows((other_core, citation.dieu))
            if (document, citation.dieu) in existing:
                kind = "supplementable_same_number" if same_number_given else "supplementable"
            else:
                kind = "wrong_law" if same_number_given else "not_in_corpus"
            finding = Finding(kind, citation.dieu, document)
        if finding is None:
            continue
        key = (finding.kind, finding.document, finding.dieu)
        if key in seen:
            continue
        seen.add(key)
        (result.hard if finding.kind in HARD_KINDS else result.soft).append(finding)
    return result


def _other_document_matches(window: str, payload: dict[str, Any]) -> bool:
    names = f"{payload.get('law_version') or ''} {payload['source_document']}".lower()
    numbers = _DOCUMENT_NUMBER.findall(window)
    if numbers:
        return any(number in names for number in numbers)
    lowered = window.lower()
    for kind in _DOCUMENT_KINDS:
        if kind in lowered:
            return kind in names
    return True


def cited_pairs(text: str, payloads: list[dict[str, Any]]) -> set[Pair]:
    """(source_document, dieu_number) of the given chunks that the answer actually cites, matched
    by pair: a core-law citation by its law, a bare one by the single given document that has its
    number, a non-core one by the document number or kind written after it."""
    by_number: dict[str, set[str]] = {}
    for payload in payloads:
        by_number.setdefault(payload["dieu_number"], set()).add(payload["source_document"])
    payload_by_pair = {(p["source_document"], p["dieu_number"]): p for p in payloads}
    cited: set[Pair] = set()
    for citation in _resolve_bare_from_text(extract_citations(text)):
        documents = by_number.get(citation.dieu, set())
        if citation.law in CORE_DOCUMENTS:
            if citation.law in documents:
                cited.add((citation.law, citation.dieu))
        elif citation.law is None:
            if len(documents) == 1:
                cited.add((next(iter(documents)), citation.dieu))
        else:
            window = text[citation.end:citation.end + _OTHER_LAW_WINDOW]
            window = re.split(r"(?i)điều\s+\d", window, maxsplit=1)[0]
            matches = {doc for doc in documents
                       if doc not in CORE_DOCUMENTS
                       and _other_document_matches(window, payload_by_pair[(doc, citation.dieu)])}
            if len(matches) == 1:
                cited.add((next(iter(matches)), citation.dieu))
    return cited


def mask_unverified_citations(text: str, grounding: Grounding, placeholder: str) -> tuple[str, int]:
    """For text the STUDENT wrote (Vở ghi passage): every citation that is not grounded by pair
    is replaced before the text reaches the prompt, so the model cannot echo it. Soft cases
    (another document, an ambiguous bare number) are masked too: nothing unverified reaches the
    model from a student's own text."""
    bad_spans = []
    citations = _resolve_bare_from_text(extract_citations(text))
    for citation in citations:
        if citation.law in CORE_DOCUMENTS:
            grounded = grounding.allows((citation.law, citation.dieu))
        elif citation.law is None:
            grounded = len(grounding.documents_with(citation.dieu)) == 1
        else:
            grounded = citation.dieu in grounding.other_numbers
        if not grounded:
            bad_spans.append((citation.start, citation.end))
    if not bad_spans:
        return text, 0
    out, cursor, masked = [], 0, 0
    for start, end in sorted(set(bad_spans)):
        if start < cursor:
            continue
        out.append(text[cursor:start])
        out.append(placeholder)
        cursor = end
        masked += 1
    out.append(text[cursor:])
    return "".join(out), masked
