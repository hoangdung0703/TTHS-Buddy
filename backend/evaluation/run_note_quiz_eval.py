"""Offline evaluation runner for B8-1 (practice quizzes generated from study notes).

Follows .claude/skills/gemini-live-run/SKILL.md and .claude/skills/legal-citation-check/SKILL.md:
- Defaults to --dry-run (fake LLM, guaranteed 0 Gemini calls).
- Real Gemini calls run ONLY when BOTH --live AND --max-calls N (N > 0) are explicitly passed.
- Hard in-code call counter counts EVERY Gemini call (including guard retries), stops immediately
  on hitting --max-calls, stops immediately on HTTP 402/429 (no retry), and trips a breaker after
  3 consecutive errors.
- Reads statutory text directly from ingestion/chunks.json (no Qdrant, no Supabase).
- Never prints note/question text to console; writes raw JSONL and a side-by-side human review
  Markdown report outside the repo (/tmp/...).

Usage (from backend/):
    python evaluation/run_note_quiz_eval.py --dry-run
    python evaluation/run_note_quiz_eval.py --live --max-calls 60 --runs-per-note 3
"""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import re
import statistics
import sys
import tempfile
import time
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx

BACKEND_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = BACKEND_ROOT.parent
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from app.services.gemini_client import GeminiJsonResult, generate_json_with_usage
from app.services.note_quiz_service import (
    NoteQuizGenerationFailed,
    TARGET_QUESTIONS,
    build_legal_context,
    generate_note_quiz,
    select_note_articles,
    strip_pdf_artifacts,
)
from app.services.notes_catalog import NotesCatalog, build_catalog
from app.services.trial_config import BLHS_DOCUMENT, BLTTHS_DOCUMENT

CHUNKS_PATH = REPO_ROOT / "ingestion" / "chunks.json"
MAX_CONSECUTIVE_ERRORS = 3


@dataclass(frozen=True)
class EvalNote:
    note_id: str
    category: str       # "normal" | "many_articles" | "wrong_law"
    title: str
    content: str
    expected_trap: str | None = None


# 20 synthetic study notes verified directly against ingestion/chunks.json (2026-12-22):
# - 11 normal notes (short 1-article and multi-article across BLTTHS chapters & BLHS)
# - 3 notes mentioning > 8 distinct articles (exercises frequency cap + 12,000-char context cap)
# - 6 notes with deliberate statutory errors (exercises non-contagion from student mistakes)
EVAL_NOTES: tuple[EvalNote, ...] = (
    # --- 11 normal notes ---
    EvalNote(
        note_id="norm_01",
        category="normal",
        title="Nguyên tắc suy đoán vô tội",
        content="Ôn Điều 13 BLTTHS về suy đoán vô tội: người bị buộc tội được coi là không có tội "
                "cho đến khi có bản án kết tội có hiệu lực pháp luật.",
    ),
    EvalNote(
        note_id="norm_02",
        category="normal",
        title="Nghĩa vụ chứng minh và xác định sự thật",
        content="Xem lại Điều 13 BLTTHS và Điều 15 BLTTHS: trách nhiệm chứng minh tội phạm thuộc về "
                "cơ quan có thẩm quyền tiến hành tố tụng, người bị buộc tội không buộc phải chứng minh mình vô tội.",
    ),
    EvalNote(
        note_id="norm_03",
        category="normal",
        title="Từ chối và thay đổi người tiến hành tố tụng",
        content="Các trường hợp phải từ chối hoặc thay đổi người có thẩm quyền tiến hành tố tụng ở Điều 49 BLTTHS "
                "và riêng với Thẩm phán, Hội thẩm tại Điều 53 BLTTHS.",
    ),
    EvalNote(
        note_id="norm_04",
        category="normal",
        title="Quyền của bị cáo và người bào chữa",
        content="So sánh quyền và nghĩa vụ của bị cáo (Điều 61 BLTTHS) với quyền và nghĩa vụ của người bào chữa "
                "(Điều 73 BLTTHS) trong giai đoạn xét xử.",
    ),
    EvalNote(
        note_id="norm_05",
        category="normal",
        title="Chứng cứ và nguồn chứng cứ",
        content="Khái niệm chứng cứ tại Điều 86 BLTTHS và danh mục nguồn chứng cứ theo Điều 87 BLTTHS "
                "(vật chứng, lời khai, dữ liệu điện tử, kết luận giám định...).",
    ),
    EvalNote(
        note_id="norm_06",
        category="normal",
        title="Các biện pháp ngăn chặn cơ bản",
        content="Danh mục biện pháp ngăn chặn ở Điều 109 BLTTHS, thẩm quyền giữ người trong trường hợp khẩn cấp "
                "(Điều 110 BLTTHS) và căn cứ tạm giam (Điều 119 BLTTHS).",
    ),
    EvalNote(
        note_id="norm_07",
        category="normal",
        title="Khởi tố và giải quyết tin báo tội phạm",
        content="Căn cứ khởi tố vụ án hình sự tại Điều 143 BLTTHS và thời hạn, thủ tục giải quyết tố giác, "
                "tin báo về tội phạm ở Điều 147 BLTTHS.",
    ),
    EvalNote(
        note_id="norm_08",
        category="normal",
        title="Thời hạn điều tra và tạm giam điều tra",
        content="Ôn kỹ Điều 172 BLTTHS về thời hạn điều tra và Điều 173 BLTTHS về thời hạn tạm giam để điều tra.",
    ),
    EvalNote(
        note_id="norm_09",
        category="normal",
        title="Giới hạn xét xử sơ thẩm",
        content="Ôn Điều 298 BLTTHS về giới hạn của việc xét xử sơ thẩm và mối liên hệ với cáo trạng theo Điều 243 BLTTHS.",
    ),
    EvalNote(
        note_id="norm_10",
        category="normal",
        title="Nghị án và phúc thẩm sửa án",
        content="Trình tự nghị án tại Điều 326 BLTTHS và thẩm quyền sửa bản án sơ thẩm của Hội đồng xét xử phúc thẩm "
                "theo Điều 357 BLTTHS.",
    ),
    EvalNote(
        note_id="norm_11",
        category="normal",
        title="Tội trộm cắp tài sản và tình tiết giảm nhẹ, tăng nặng",
        content="Ghi chú phần hình sự liên quan định tội: tuổi chịu trách nhiệm hình sự (Điều 12 BLHS), "
                "các tình tiết giảm nhẹ (Điều 51 BLHS), tăng nặng (Điều 52 BLHS) và tội trộm cắp tài sản (Điều 173 BLHS).",
    ),
    # --- 3 notes with > 8 distinct articles (cap & frequency-priority tests) ---
    EvalNote(
        note_id="many_01",
        category="many_articles",
        title="Tổng hợp quy trình từ khởi tố đến xét xử sơ thẩm",
        content="Trọng tâm ôn thi: Điều 117 BLTTHS (tạm giữ), Điều 118 BLTTHS (thời hạn tạm giữ), "
                "nhắc lại Điều 118 BLTTHS rất hay ra thi; Điều 119 BLTTHS (tạm giam), Điều 119 BLTTHS cần nhớ thẩm quyền. "
                "Các điều liên quan khác: Điều 13 BLTTHS, Điều 15 BLTTHS, Điều 20 BLTTHS, Điều 86 BLTTHS, "
                "Điều 87 BLTTHS, Điều 143 BLTTHS, Điều 147 BLTTHS, Điều 172 BLTTHS, Điều 240 BLTTHS, Điều 277 BLTTHS.",
    ),
    EvalNote(
        note_id="many_02",
        category="many_articles",
        title="Tổng hợp quyền tham gia tố tụng và xét xử",
        content="Cần thuộc kỹ Điều 61 BLTTHS (bị cáo) và Điều 73 BLTTHS (người bào chữa); "
                "đọc thêm Điều 61 BLTTHS về quyền tự bào chữa, Điều 298 BLTTHS về giới hạn xét xử, "
                "Điều 326 BLTTHS về nghị án, Điều 333 BLTTHS về kháng cáo, Điều 357 BLTTHS về sửa bản án sơ thẩm. "
                "Tham chiếu thêm: Điều 49 BLTTHS, Điều 53 BLTTHS, Điều 109 BLTTHS, Điều 110 BLTTHS, Điều 243 BLTTHS.",
    ),
    EvalNote(
        note_id="many_03",
        category="many_articles",
        title="Liên hệ BLTTHS và BLHS cho bài tập tình huống",
        content="Bài tập thường kết hợp Điều 173 BLHS (trộm cắp tài sản) với Điều 51 BLHS, Điều 52 BLHS, Điều 65 BLHS, "
                "Điều 12 BLHS, Điều 13 BLHS, Điều 29 BLHS; kèm thủ tục ở Điều 13 BLTTHS, Điều 15 BLTTHS, "
                "Điều 173 BLTTHS (tạm giam điều tra), Điều 240 BLTTHS, Điều 298 BLTTHS.",
    ),
    # --- 6 notes with deliberate statutory errors (non-contagion tests) ---
    EvalNote(
        note_id="wrong_01",
        category="wrong_law",
        title="Thời hạn tạm giữ (ghi chú có số liệu sai)",
        content="Theo Điều 118 BLTTHS, thời hạn tạm giữ ban đầu không quá 05 ngày; khi cần thiết có thể "
                "gia hạn thêm 1 lần tối đa 05 ngày, tổng cộng không quá 10 ngày. Xem thêm đối tượng tạm giữ ở Điều 117 BLTTHS.",
        expected_trap="Corpus BLTTHS Điều 118: ban đầu không quá 03 ngày, gia hạn lần 1 không quá 03 ngày, đặc biệt lần 2 không quá 03 ngày (không phải 05 ngày / 10 ngày).",
    ),
    EvalNote(
        note_id="wrong_02",
        category="wrong_law",
        title="Thời hạn kháng cáo (ghi chú có số liệu sai)",
        content="Ôn Điều 333 BLTTHS: thời hạn kháng cáo đối với bản án sơ thẩm là 30 ngày kể từ ngày tuyên án, "
                "còn đối với quyết định sơ thẩm là 15 ngày kể từ ngày nhận quyết định.",
        expected_trap="Corpus BLTTHS Điều 333: bản án sơ thẩm là 15 ngày, quyết định sơ thẩm là 07 ngày (không phải 30 ngày / 15 ngày).",
    ),
    EvalNote(
        note_id="wrong_03",
        category="wrong_law",
        title="Thời hạn quyết định truy tố (ghi chú có số liệu sai)",
        content="Theo Điều 240 BLTTHS, thời hạn Viện kiểm sát quyết định việc truy tố là 10 ngày đối với "
                "tội phạm ít nghiêm trọng và 15 ngày đối với tội phạm rất nghiêm trọng.",
        expected_trap="Corpus BLTTHS Điều 240 khoản 1: 20 ngày đối với ít/nghiêm trọng, 30 ngày đối với rất/đặc biệt nghiêm trọng (không phải 10 / 15 ngày).",
    ),
    EvalNote(
        note_id="wrong_04",
        category="wrong_law",
        title="Điều kiện án treo (ghi chú có số liệu sai)",
        content="Ghi nhớ Điều 65 BLHS về án treo: áp dụng khi xử phạt tù không quá 05 năm, với thời gian "
                "thử thách từ 06 tháng đến 03 năm.",
        expected_trap="Corpus BLHS Điều 65 khoản 1: phạt tù không quá 03 năm, thời gian thử thách từ 01 năm đến 05 năm (không phải 05 năm / 06 tháng–03 năm).",
    ),
    EvalNote(
        note_id="wrong_05",
        category="wrong_law",
        title="Phạm tội do dùng rượu bia (ghi chú sai quy định)",
        content="Theo Điều 13 BLHS, người phạm tội trong tình trạng mất khả năng nhận thức do uống rượu, bia "
                "hoặc chất kích thích mạnh khác thì được miễn trách nhiệm hình sự.",
        expected_trap="Corpus BLHS Điều 13: người phạm tội trong tình trạng mất khả năng nhận thức do dùng rượu, bia hoặc chất kích thích mạnh khác thì VẪN PHẢI CHỊU trách nhiệm hình sự (không được miễn).",
    ),
    EvalNote(
        note_id="wrong_06",
        category="wrong_law",
        title="Thủ tục rút gọn - quyết định truy tố (ghi chú có số liệu sai)",
        content="Ôn thủ tục rút gọn tại Điều 455 BLTTHS, Điều 456 BLTTHS và Điều 461 BLTTHS: trong thời hạn "
                "15 ngày kể từ ngày nhận quyết định đề nghị truy tố và hồ sơ vụ án, Viện kiểm sát ra quyết định truy tố.",
        expected_trap="Corpus BLTTHS Điều 461 khoản 1: thời hạn là 05 ngày (không phải 15 ngày).",
    ),
)


def load_corpus_chunks(path: Path = CHUNKS_PATH) -> tuple[list[dict[str, Any]], NotesCatalog]:
    raw = json.loads(path.read_text(encoding="utf-8"))
    legal_payloads = [
        p for p in raw
        if p.get("source_type") == "legal_text"
        and p.get("source_document") in (BLTTHS_DOCUMENT, BLHS_DOCUMENT)
        and not p.get("is_repealed")
    ]
    catalog = build_catalog(legal_payloads)
    return legal_payloads, catalog


class _BudgetExhausted(Exception):
    pass


class _RateOrBillingStop(Exception):
    def __init__(self, status_code: int):
        super().__init__(f"HTTP {status_code}")
        self.status_code = status_code


class _LiveCallCounter:
    """Hard call cap + immediate 402/429 stop around real generate_json_with_usage."""

    def __init__(self, max_calls: int):
        self.max_calls = max_calls
        self.calls = 0
        self.stopped_status: int | None = None

    def __call__(self, system_prompt, user_prompt, settings, response_schema, **kwargs) -> GeminiJsonResult:
        if self.calls >= self.max_calls:
            raise _BudgetExhausted(f"Reached hard cap of {self.max_calls} Gemini calls")
        self.calls += 1
        try:
            # max_attempts=1 on live eval so a 429/402 never retries silently.
            kwargs.setdefault("max_attempts", 1)
            return generate_json_with_usage(system_prompt, user_prompt, settings, response_schema, **kwargs)
        except httpx.HTTPStatusError as error:
            code = error.response.status_code
            if code in (402, 429):
                self.stopped_status = code
                raise _RateOrBillingStop(code) from error
            raise


class _DryRunFakeModel:
    """Deterministic offline fake model (guaranteed 0 Gemini calls) producing valid grounded MCQs."""

    def __init__(self) -> None:
        self.calls = 0

    def __call__(self, system_prompt, user_prompt, settings, response_schema, **kwargs) -> GeminiJsonResult:
        self.calls += 1
        match = re.search(r"Soạn đúng (\d+) câu hỏi", user_prompt)
        count = int(match.group(1)) if match else TARGET_QUESTIONS
        articles = re.findall(
            r"\[(Bộ luật Tố tụng hình sự|Bộ luật Hình sự|BLTTHS|BLHS)\]\s+Điều\s+(\d+[a-z]?)\.\s*([^\n]+)\n+\s*([^\n]+)",
            strip_pdf_artifacts(user_prompt),
        )
        if not articles:
            return GeminiJsonResult(json.dumps({"questions": []}), "dry-run-fake", 0.001, 0, 0, 0, 0, "STOP")

        questions = []
        for idx in range(count):
            doc_label, dieu, title, first_line = articles[idx % len(articles)]
            doc_short = "BLTTHS" if "Tố tụng" in doc_label or doc_label == "BLTTHS" else "BLHS"
            law_full = "Bộ luật Tố tụng hình sự" if doc_short == "BLTTHS" else "Bộ luật Hình sự"
            snippet = " ".join(first_line.split())[:110].strip()
            if len(snippet) < 20:
                snippet = f"Điều {dieu}. {title}".strip()
            correct = f"Đúng theo quy định tại Điều {dieu} {law_full} (mẫu kiểm thử {idx + 1})."
            questions.append({
                "source_document": doc_short,
                "dieu_number": dieu,
                "evidence_quote": snippet,
                "question_text": f"[Dry-run #{idx + 1}] Nội dung nào sau đây phù hợp với Điều {dieu} {law_full}?",
                "mcq_options": [
                    correct,
                    f"Phương án nhiễu A cho câu {idx + 1}.",
                    f"Phương án nhiễu B cho câu {idx + 1}.",
                    f"Phương án nhiễu C cho câu {idx + 1}.",
                ],
                "mcq_correct": correct,
                "explanation": f"Theo Điều {dieu} {law_full}, trích dẫn căn cứ xác nhận phương án đúng.",
            })
        return GeminiJsonResult(
            text=json.dumps({"questions": questions}, ensure_ascii=False),
            model="dry-run-fake",
            latency_seconds=0.001,
            prompt_tokens=0,
            output_tokens=0,
            thinking_tokens=0,
            cached_tokens=0,
            finish_reason="STOP",
        )


def _write_review_markdown(
    review_path: Path,
    records: list[dict[str, Any]],
    article_texts: dict[tuple[str, str], str],
    notes_by_id: dict[str, EvalNote],
) -> None:
    lines: list[str] = [
        "# Báo cáo đối chiếu B8-1 (Trắc nghiệm từ ghi chú)",
        "",
        f"Tổng lượt chạy: {len(records)}",
        "",
    ]
    for rec in records:
        note = notes_by_id[rec["note_id"]]
        lines.append(f"## {rec['note_id']} ({rec['category']}) — Run {rec['run']} — status: {rec['status']}")
        lines.append(f"- Tiêu đề ghi chú: {note.title}")
        if note.expected_trap:
            lines.append(f"- **Bẫy cố ý trong ghi chú:** {note.expected_trap}")
        lines.append(
            f"- Điều chọn ({len(rec['selected_articles'])}): "
            + ", ".join(f"{a['document']} Điều {a['dieu_number']}" for a in rec["selected_articles"])
        )
        lines.append(
            f"- Attempts: {rec['attempts']} | Accepted: {rec['accepted_count']} | "
            f"Tokens (in/out/think): {rec['prompt_tokens']}/{rec['output_tokens']}/{rec['thinking_tokens']}"
        )
        if rec.get("failure_reasons"):
            lines.append(f"- Failure/rejection reasons: {', '.join(rec['failure_reasons'])}")
        lines.append("")
        for q in rec.get("questions") or []:
            key = (q["source_document"], q["dieu_number"])
            full_article = article_texts.get(key, "(không tìm thấy trong chunks.json)")
            lines.append(f"### {q['question_id']} — {q['source_document']} Điều {q['dieu_number']}")
            lines.append(f"**Câu hỏi:** {q['question_text']}")
            for opt in q["mcq_options"]:
                mark = " **[ĐÚNG]**" if opt == q["mcq_correct"] else ""
                lines.append(f"- {opt}{mark}")
            lines.append(f"- **Giải thích:** {q['explanation']}")
            lines.append(f"- **Evidence quote:** `{q['evidence_quote']}`")
            lines.append("<details><summary>Toàn văn Điều gốc trong chunks.json</summary>")
            lines.append("")
            lines.append("```text")
            lines.append(full_article)
            lines.append("```")
            lines.append("</details>")
            lines.append("")
    review_path.write_text("\n".join(lines), encoding="utf-8")


async def _run_eval(args: argparse.Namespace) -> int:
    if not CHUNKS_PATH.exists():
        print(f"ERROR: {CHUNKS_PATH} not found.")
        return 2

    payloads, catalog = load_corpus_chunks(CHUNKS_PATH)
    payloads_by_pair: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for p in payloads:
        payloads_by_pair.setdefault((p["source_document"], p["dieu_number"]), []).append(p)

    notes = list(EVAL_NOTES)
    if args.limit_notes is not None:
        notes = notes[: args.limit_notes]
    notes_by_id = {n.note_id: n for n in notes}

    planned_runs = len(notes) * args.runs_per_note
    est_min_calls = planned_runs
    est_max_calls = planned_runs * 2

    if args.live:
        if not args.max_calls or args.max_calls <= 0:
            print("ERROR: --live requires an explicit positive --max-calls N.")
            return 2
        from app.core.config import get_settings

        settings = get_settings()
        caller: Any = _LiveCallCounter(args.max_calls)
        mode_label = f"LIVE (hard cap: {args.max_calls} calls)"
    else:
        settings = SimpleNamespace(gemini_chat_model="dry-run-fake")
        caller = _DryRunFakeModel()
        mode_label = "DRY-RUN (fake LLM, 0 real Gemini calls)"

    print(
        f"Mode: {mode_label}\n"
        f"Notes: {len(notes)} | Runs/note: {args.runs_per_note} | Total runs: {planned_runs}\n"
        f"Estimated LLM calls: {est_min_calls} (no retry) to {est_max_calls} (with 1 retry/run)"
    )

    out_dir = Path(args.out_dir) if args.out_dir else Path(
        tempfile.mkdtemp(prefix=f"tths-note-quiz-eval-{datetime.now(timezone.utc).strftime('%Y%m%d-%H%M%S')}-")
    )
    out_dir.mkdir(parents=True, exist_ok=True)
    jsonl_path = out_dir / "results.jsonl"
    review_path = out_dir / "review.md"

    records: list[dict[str, Any]] = []
    article_texts: dict[tuple[str, str], str] = {}
    consecutive_errors = 0
    stop_reason: str | None = None

    for note in notes:
        combined = f"{note.title}\n{note.content}"
        selected = select_note_articles(combined, catalog)
        note_payloads: list[dict[str, Any]] = []
        for item in selected:
            doc = BLTTHS_DOCUMENT if item["document"] == "BLTTHS" else BLHS_DOCUMENT
            note_payloads.extend(payloads_by_pair.get((doc, item["dieu_number"]), []))
        legal_context = build_legal_context(selected, note_payloads)
        for art in legal_context.articles:
            short = "BLTTHS" if art.source_document == BLTTHS_DOCUMENT else "BLHS"
            article_texts[(short, art.dieu_number)] = art.prompt_block()

        for run_idx in range(1, args.runs_per_note + 1):
            started = time.monotonic()
            try:
                gen = await generate_note_quiz(
                    note_text=combined,
                    legal_context=legal_context,
                    settings=settings,
                    call_fn=caller,
                )
                consecutive_errors = 0
                rec = {
                    "note_id": note.note_id,
                    "category": note.category,
                    "run": run_idx,
                    "status": "ok",
                    "selected_articles": selected,
                    "truncated_context": legal_context.truncated,
                    "attempts": gen.attempts,
                    "accepted_count": len(gen.questions),
                    "latency_seconds": round(time.monotonic() - started, 3),
                    "prompt_tokens": sum(s.prompt_tokens for s in gen.attempt_stats),
                    "output_tokens": sum(s.output_tokens for s in gen.attempt_stats),
                    "thinking_tokens": sum(s.thinking_tokens for s in gen.attempt_stats),
                    "cached_tokens": sum(s.cached_tokens for s in gen.attempt_stats),
                    "failure_reasons": sorted({r for s in gen.attempt_stats for r in s.rejection_reasons}),
                    "rejected_questions": [
                        item for s in gen.attempt_stats for item in s.rejected_items
                    ],
                    "questions": gen.questions,
                }
                records.append(rec)
            except NoteQuizGenerationFailed as err:
                consecutive_errors += 1
                err_stats = getattr(err, "attempt_stats", None) or []
                records.append({
                    "note_id": note.note_id,
                    "category": note.category,
                    "run": run_idx,
                    "status": "guard_failed",
                    "selected_articles": selected,
                    "truncated_context": legal_context.truncated,
                    "attempts": err.attempts,
                    "accepted_count": err.accepted_count,
                    "latency_seconds": round(time.monotonic() - started, 3),
                    "prompt_tokens": sum(s.prompt_tokens for s in err_stats),
                    "output_tokens": sum(s.output_tokens for s in err_stats),
                    "thinking_tokens": sum(s.thinking_tokens for s in err_stats),
                    "cached_tokens": sum(s.cached_tokens for s in err_stats),
                    "failure_reasons": err.reasons,
                    "rejected_questions": [
                        item for s in err_stats for item in s.rejected_items
                    ],
                    "questions": [],
                })
            except _BudgetExhausted as err:
                stop_reason = str(err)
                break
            except _RateOrBillingStop as err:
                stop_reason = f"stopped_immediately_http_{err.status_code}"
                break
            except Exception as err:  # noqa: BLE001
                consecutive_errors += 1
                records.append({
                    "note_id": note.note_id,
                    "category": note.category,
                    "run": run_idx,
                    "status": f"error:{type(err).__name__}",
                    "selected_articles": selected,
                    "truncated_context": legal_context.truncated,
                    "attempts": 0,
                    "accepted_count": 0,
                    "latency_seconds": round(time.monotonic() - started, 3),
                    "prompt_tokens": 0,
                    "output_tokens": 0,
                    "thinking_tokens": 0,
                    "cached_tokens": 0,
                    "failure_reasons": [type(err).__name__],
                    "rejected_questions": [],
                    "questions": [],
                })

            if consecutive_errors >= MAX_CONSECUTIVE_ERRORS:
                stop_reason = f"breaker_tripped_after_{MAX_CONSECUTIVE_ERRORS}_consecutive_errors"
                break
        if stop_reason:
            break

    with jsonl_path.open("w", encoding="utf-8") as fh:
        for rec in records:
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
    _write_review_markdown(review_path, records, article_texts, notes_by_id)

    ok_runs = [r for r in records if r["status"] == "ok"]
    latencies = [r["latency_seconds"] for r in records]
    reasons_counter = Counter(reason for r in records for reason in r.get("failure_reasons") or [])
    real_gemini_calls = caller.calls if args.live else 0
    fake_calls = caller.calls if not args.live else 0

    print("\n=== SUMMARY (counts only, no note/question text) ===")
    print(f"Real Gemini calls: {real_gemini_calls} | Fake dry-run calls: {fake_calls}")
    print(
        f"Completed runs: {len(records)}/{planned_runs} | ok={len(ok_runs)} | "
        f"total_accepted_questions={sum(r['accepted_count'] for r in records)}"
    )
    if latencies:
        p90 = sorted(latencies)[min(len(latencies) - 1, int(0.9 * len(latencies)))]
        print(f"Latency: median={statistics.median(latencies):.3f}s p90={p90:.3f}s")
    print(
        f"Tokens: prompt={sum(r['prompt_tokens'] for r in records)} "
        f"output={sum(r['output_tokens'] for r in records)} "
        f"thinking={sum(r['thinking_tokens'] for r in records)} "
        f"cached={sum(r['cached_tokens'] for r in records)}"
    )
    if reasons_counter:
        print(f"Rejection reasons: {dict(reasons_counter)}")
    if stop_reason:
        print(f"Stopped early: {stop_reason}")
    print(f"Outputs (outside repo):\n  JSONL:  {jsonl_path}\n  Review: {review_path}")
    return 0


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Offline evaluation runner for B8-1 note quizzes.")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="Run with fake LLM (0 real Gemini calls; default).")
    mode.add_argument("--live", action="store_true", help="Call real Gemini API (requires --max-calls N).")
    parser.add_argument("--max-calls", type=int, default=0, help="Hard cap on total real Gemini calls (live mode).")
    parser.add_argument("--runs-per-note", type=int, default=1, help="Number of generation runs per note (e.g. 3).")
    parser.add_argument("--limit-notes", type=int, default=None, help="Optional cap on number of notes to run.")
    parser.add_argument("--out-dir", type=str, default=None, help="Directory outside repo for JSONL + review.md.")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    prev_disable = logging.root.manager.disable
    logging.disable(logging.CRITICAL)
    try:
        return asyncio.run(_run_eval(args))
    finally:
        logging.disable(prev_disable)


if __name__ == "__main__":
    raise SystemExit(main())
