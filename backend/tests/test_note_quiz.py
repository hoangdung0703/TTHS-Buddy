"""Unit tests for B8-1: Practice quizzes generated from study notes.

Covers:
1. Article selection (0 articles -> empty/422, frequency priority when > 8 articles, 12,000-char cap).
2. MCQ + quote + pair-level Rule 9 guards (question, options, explanation).
3. Single retry (targeted missing vs full set) and fail-closed when < 3 valid.
4. Feature flags (NOTE_QUIZ_ENABLED, NOTE_QUIZ_ALLOWED_EMAILS, GET /api/notes/config features.note_quiz).
5. Route CRUD + server-side grading + /api/notes/quizzes precedence over /{note_id} + answer key
   hidden before submit + telemetry/llm_usage_events recording.
6. Daily quota (user + global -> 429; delete does not reset quota) & missing migration 0017 (503 on
   note-quiz routes, 200 on pre-existing Vở ghi routes).
7. Eval fixture verification against ingestion/chunks.json + run_note_quiz_eval.py --dry-run (0 Gemini).
"""
from __future__ import annotations

import asyncio
import copy
import json
import random
import sys
import tempfile
import unittest
import uuid
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import httpx
from postgrest.exceptions import APIError

BACKEND_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = BACKEND_ROOT.parent
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from app.services import gemini_client, note_quiz_service
from app.services.gemini_client import GeminiJsonResult
from app.services.note_quiz_service import (
    MAX_LEGAL_CONTEXT_CHARS,
    NoteQuizGenerationFailed,
    TRUNCATION_MARKER,
    build_legal_context,
    generate_note_quiz,
    grade_note_quiz,
    select_note_articles,
    shuffle_mcq_options,
    strip_pdf_artifacts,
    strip_answer_key,
    validate_quiz_question,
)
from app.services.notes_catalog import build_catalog, catalog_cache, cited_articles
from app.services.trial_config import BLHS_DOCUMENT, BLTTHS_DOCUMENT
from evaluation import run_note_quiz_eval

CHUNKS_PATH = REPO_ROOT / "ingestion" / "chunks.json"
BLTTHS_VER = "BLTTHS 2015 (số 101/2015/QH13, sửa đổi bổ sung 2021)"
BLHS_VER = "BLHS - Văn bản hợp nhất năm 2025"


def _payload(doc: str, dieu: str, title: str, text: str, chuong: str = "VII") -> dict:
    return {
        "source_type": "legal_text",
        "source_document": doc,
        "law_version": BLTTHS_VER if doc == BLTTHS_DOCUMENT else BLHS_VER,
        "dieu_number": dieu,
        "dieu_title": title,
        "chuong_number": chuong,
        "chuong_title": "BIỆN PHÁP NGĂN CHẶN",
        "khoan_number": None,
        "chunk_text": f"Điều {dieu}. {title}\n{text}",
    }


SAMPLE_PAYLOADS = [
    _payload(
        BLTTHS_DOCUMENT, "117", "Tạm giữ",
        "1. Tạm giữ có thể áp dụng đối với người bị giữ trong trường hợp khẩn cấp, người bị bắt trong trường hợp phạm tội quả tang.",
    ),
    _payload(
        BLTTHS_DOCUMENT, "118", "Thời hạn tạm giữ",
        "1. Thời hạn tạm giữ không quá 03 ngày kể từ khi Cơ quan điều tra nhận người bị giữ. "
        "2. Trường hợp cần thiết, người ra quyết định tạm giữ có thể gia hạn tạm giữ nhưng không quá 03 ngày.",
    ),
    _payload(
        BLTTHS_DOCUMENT, "119", "Tạm giam",
        "1. Tạm giam có thể áp dụng đối với bị can, bị cáo về tội đặc biệt nghiêm trọng, tội rất nghiêm trọng.",
    ),
    _payload(
        BLHS_DOCUMENT, "173", "Tội trộm cắp tài sản",
        "1. Người nào trộm cắp tài sản của người khác trị giá từ 2.000.000 đồng đến dưới 50.000.000 đồng thì bị phạt cải tạo không giam giữ đến 03 năm.",
        chuong="XVI",
    ),
]
SAMPLE_CATALOG = build_catalog(SAMPLE_PAYLOADS)


def _valid_question(idx: int = 1, *, doc: str = "BLTTHS", dieu: str = "118",
                    quote: str = "Thời hạn tạm giữ không quá 03 ngày kể từ khi Cơ quan điều tra") -> dict:
    law = "Bộ luật Tố tụng hình sự" if doc == "BLTTHS" else "Bộ luật Hình sự"
    correct = f"Không quá 03 ngày (đáp án {idx})"
    return {
        "source_document": doc,
        "dieu_number": dieu,
        "evidence_quote": quote,
        "question_text": f"Câu {idx}: Theo Điều {dieu} {law}, thời hạn tạm giữ ban đầu là bao lâu?",
        "mcq_options": [correct, f"Không quá 05 ngày ({idx})", f"Không quá 07 ngày ({idx})", f"Không quá 10 ngày ({idx})"],
        "mcq_correct": correct,
        "explanation": f"Theo khoản 1 Điều {dieu} {law}, thời hạn tạm giữ không quá 03 ngày.",
    }


class ArticleSelectionAndContextTests(unittest.TestCase):
    def test_zero_articles_returns_empty(self):
        self.assertEqual(select_note_articles("Ghi chú không nhắc điều luật nào cả.", SAMPLE_CATALOG), [])

    def test_more_than_8_articles_prioritizes_frequency_then_first_mention(self):
        payloads = [
            _payload(BLTTHS_DOCUMENT, str(i), f"Điều mẫu {i}", f"Nội dung pháp lý đầy đủ cho điều {i}.")
            for i in range(1, 13)
        ]
        cat = build_catalog(payloads)
        # Mention 1..12 once, then repeat 11 (3x total) and 9 (2x total); tie-break by first mention.
        text = (
            "Điều 1 BLTTHS, Điều 2 BLTTHS, Điều 3 BLTTHS, Điều 4 BLTTHS, Điều 5 BLTTHS, "
            "Điều 6 BLTTHS, Điều 7 BLTTHS, Điều 8 BLTTHS, Điều 9 BLTTHS, Điều 10 BLTTHS, "
            "Điều 11 BLTTHS, Điều 12 BLTTHS. Nhắc lại Điều 11 BLTTHS, Điều 11 BLTTHS và Điều 9 BLTTHS."
        )
        selected = select_note_articles(text, cat)
        self.assertEqual(len(selected), 8)
        nums = [a["dieu_number"] for a in selected]
        self.assertEqual(nums[0], "11")  # 3 mentions
        self.assertEqual(nums[1], "9")   # 2 mentions
        self.assertEqual(nums[2:], ["1", "2", "3", "4", "5", "6"])  # ties broken by first mention

    def test_context_cap_drops_trailing_articles_and_truncates_oversized_single_article(self):
        big_a = _payload(BLTTHS_DOCUMENT, "10", "Điều lớn 1", "A" * 7000)
        big_b = _payload(BLTTHS_DOCUMENT, "11", "Điều lớn 2", "B" * 7000)
        cat = build_catalog([big_a, big_b])
        selected = select_note_articles("Điều 10 BLTTHS và Điều 11 BLTTHS", cat)
        ctx = build_legal_context(selected, [big_a, big_b], max_chars=MAX_LEGAL_CONTEXT_CHARS)
        self.assertEqual(len(ctx.articles), 1)
        self.assertEqual(ctx.articles[0].dieu_number, "10")
        self.assertTrue(ctx.truncated)
        self.assertEqual(ctx.dropped_articles, 1)

        huge = _payload(BLTTHS_DOCUMENT, "12", "Điều cực dài", "X" * 15000)
        cat2 = build_catalog([huge])
        sel2 = select_note_articles("Điều 12 BLTTHS", cat2)
        ctx2 = build_legal_context(sel2, [huge], max_chars=MAX_LEGAL_CONTEXT_CHARS)
        self.assertEqual(len(ctx2.articles), 1)
        self.assertTrue(ctx2.truncated)
        self.assertLessEqual(len(ctx2.prompt_text), MAX_LEGAL_CONTEXT_CHARS)
        self.assertIn(TRUNCATION_MARKER, ctx2.prompt_text)


class GuardAndRetryTests(unittest.TestCase):
    def setUp(self):
        selected = select_note_articles("Điều 117 BLTTHS, Điều 118 BLTTHS", SAMPLE_CATALOG)
        self.ctx = build_legal_context(selected, SAMPLE_PAYLOADS[:2])

    def test_valid_question_passes_with_whitespace_and_case_normalised_quote(self):
        q = _valid_question(1, quote="thời   hạn   TẠM GIỮ không quá 03 ngày kể từ khi cơ quan điều tra")
        cleaned, reasons = validate_quiz_question(q, self.ctx)
        self.assertIsNotNone(cleaned)
        self.assertEqual(reasons, [])

    def test_guard_rejects_short_quote_mismatched_quote_bad_mcq_and_rule9_everywhere(self):
        # Short quote (< 15 chars)
        q_short = _valid_question(1, quote="03 ngày")
        _, r = validate_quiz_question(q_short, self.ctx)
        self.assertIn("quote_too_short", r)

        # Quote not in cited article
        q_miss = _valid_question(1, quote="Thời hạn tạm giữ không quá 05 ngày kể từ khi bắt")
        _, r = validate_quiz_question(q_miss, self.ctx)
        self.assertIn("quote_not_in_article", r)

        # Duplicate options & mismatched correct
        q_dup = _valid_question(1)
        q_dup["mcq_options"] = ["A", "A", "B", "C"]
        q_dup["mcq_correct"] = "Z"
        _, r = validate_quiz_question(q_dup, self.ctx)
        self.assertIn("invalid_mcq_format", r)

        # Article not in pack (119 wasn't loaded into self.ctx)
        q_out = _valid_question(1, dieu="119", quote="Tạm giam có thể áp dụng đối với bị can")
        _, r = validate_quiz_question(q_out, self.ctx)
        self.assertIn("article_not_in_pack", r)

        # Rule 9 on question_text
        q_r9_q = _valid_question(1)
        q_r9_q["question_text"] = "Theo Điều 298 Bộ luật Tố tụng hình sự và Điều 118 BLTTHS, chọn đáp án đúng?"
        _, r = validate_quiz_question(q_r9_q, self.ctx)
        self.assertTrue(any(code.startswith("rule9:question:") for code in r))

        # Rule 9 on mcq_options
        q_r9_opt = _valid_question(1)
        q_r9_opt["mcq_options"][2] = "Áp dụng Điều 173 Bộ luật Hình sự"
        _, r = validate_quiz_question(q_r9_opt, self.ctx)
        self.assertTrue(any(code.startswith("rule9:option_3:") for code in r))

        # Rule 9 on explanation
        q_r9_exp = _valid_question(1)
        q_r9_exp["explanation"] = "Căn cứ Điều 333 Bộ luật Tố tụng hình sự."
        _, r = validate_quiz_question(q_r9_exp, self.ctx)
        self.assertTrue(any(code.startswith("rule9:explanation:") for code in r))

    def test_retry_keeps_partial_valid_and_fails_closed_below_three(self):
        settings = SimpleNamespace(gemini_chat_model="fake")
        # Scenario A: attempt 1 produces 3 valid + 2 bad -> attempt 2 asks for 2 -> total 4 valid (>= 3)
        bad = _valid_question(9, quote="không tồn tại trong điều luật này")
        responses = [
            json.dumps({"questions": [_valid_question(1), _valid_question(2), _valid_question(3), bad, bad]}),
            json.dumps({"questions": [_valid_question(4), bad]}),
        ]
        seen_prompts: list[str] = []

        def fake_call(sys_p, usr_p, settings, schema, **kw):
            seen_prompts.append(usr_p)
            return GeminiJsonResult(responses.pop(0), "fake", 0.01, 200, 50, 10, 0, "STOP")

        res = asyncio.run(generate_note_quiz(
            note_text="Điều 118 BLTTHS", legal_context=self.ctx, settings=settings, call_fn=fake_call
        ))
        self.assertEqual(res.attempts, 2)
        self.assertEqual(len(res.questions), 4)
        self.assertIn("Soạn đúng 2 câu hỏi", seen_prompts[1])

        # Scenario B: attempt 1 has 1 valid (4 failed -> full retry of 5), attempt 2 has 1 valid -> 2 < 3 -> fail-closed
        responses_b = [
            json.dumps({"questions": [_valid_question(1), bad, bad, bad, bad]}),
            json.dumps({"questions": [_valid_question(2), bad, bad, bad, bad]}),
        ]
        seen_b: list[str] = []

        def fake_call_b(sys_p, usr_p, settings, schema, **kw):
            seen_b.append(usr_p)
            return GeminiJsonResult(responses_b.pop(0), "fake", 0.01, 200, 50, 10, 0, "STOP")

        with self.assertRaises(NoteQuizGenerationFailed) as err_ctx:
            asyncio.run(generate_note_quiz(
                note_text="Điều 118 BLTTHS", legal_context=self.ctx, settings=settings, call_fn=fake_call_b
            ))
        self.assertEqual(err_ctx.exception.attempts, 2)
        self.assertEqual(err_ctx.exception.accepted_count, 2)
        self.assertIn("Soạn đúng 5 câu hỏi", seen_b[1])
        rejected_items = [item for s in err_ctx.exception.attempt_stats for item in s.rejected_items]
        self.assertGreaterEqual(len(rejected_items), 4)
        self.assertTrue(all(
            "quote_not_in_article" in item["reason"]
            and item["evidence_quote"] == "không tồn tại trong điều luật này"
            for item in rejected_items
        ))

    def test_pdf_artifact_cleanup_matches_real_corpus_noise_without_stripping_legal_numbers(self):
        # Negative cases: legal numbers, clause markers, uppercase codes, and units must survive intact.
        preserved_input = (
            "1. Thời hạn tạm giữ không quá 03 ngày theo Điều 118, nuôi con dưới 36 tháng.\n"
            "2. Luật số 99/2025/QH15, biểu mẫu 22-HS, Nghị định NĐ-CP, dung tích (m3) và diện tích (m2).\n"
            "64\n"
            "Văn bản gửi cho44 Viện kiểm sát được45 phê chuẩn, có thẩm quyền46 tại cấp xã47; "
            "nếu không thì76 gửi đơn vị77 liên quan."
        )
        cleaned = strip_pdf_artifacts(preserved_input)
        for must_keep in ("1. ", "2. ", "03 ngày", "Điều 118", "36 tháng", "99/2025/QH15", "22-HS", "NĐ-CP", "(m3)", "(m2)"):
            self.assertIn(must_keep, cleaned)
        for noisy_token in ("cho44", "được45", "quyền46", "xã47", "thì76", "vị77"):
            self.assertNotIn(noisy_token, cleaned)
        self.assertIn("gửi cho Viện kiểm sát được phê chuẩn, có thẩm quyền tại cấp xã", cleaned)
        self.assertIn("nếu không thì gửi đơn vị liên quan", cleaned)
        self.assertNotIn("\n64\n", cleaned)

        # End-to-end quote validation against an article with real PDF artifacts from BLTTHS 117-119/147.
        noisy_payloads = [
            _payload(
                BLTTHS_DOCUMENT,
                "117",
                "Tạm giữ",
                "1. Tạm giữ được áp dụng không quá 03 ngày và phải gửi cho44 Viện kiểm sát\n"
                "64\n"
                "có thẩm quyền46 chuẩn trước khi thi hành; văn bản sửa đổi theo Luật 99/2025/QH15.",
            ),
            _payload(
                BLTTHS_DOCUMENT,
                "118",
                "Thời hạn tạm giữ",
                "1. Thời hạn tạm giữ không quá 03 ngày; khi gia hạn phải được45 Viện kiểm sát phê chuẩn.",
            ),
        ]
        noisy_cat = build_catalog(noisy_payloads)
        sel = select_note_articles("Điều 117 BLTTHS và Điều 118 BLTTHS", noisy_cat)
        noisy_ctx = build_legal_context(sel, noisy_payloads)

        # Clean quote spanning glued footnote digits & standalone page number line must pass.
        q_clean = _valid_question(
            1,
            dieu="117",
            quote="gửi cho Viện kiểm sát có thẩm quyền chuẩn trước khi thi hành",
        )
        ok, reasons = validate_quiz_question(q_clean, noisy_ctx)
        self.assertIsNotNone(ok, f"Clean quote should pass PDF artifact normalization: {reasons}")

        # Quote referencing Điều 118 with cleaned `được45` must pass.
        q_118 = _valid_question(
            2,
            dieu="118",
            quote="khi gia hạn phải được Viện kiểm sát phê chuẩn",
        )
        ok_118, reasons_118 = validate_quiz_question(q_118, noisy_ctx)
        self.assertIsNotNone(ok_118, f"Clean quote for 118 should pass: {reasons_118}")

        # Altered statutory number (`05 ngày` vs `03 ngày`) must STILL fail.
        q_wrong_num = _valid_question(
            3,
            dieu="117",
            quote="Tạm giữ được áp dụng không quá 05 ngày và phải gửi cho Viện kiểm sát",
        )
        bad_num, r_num = validate_quiz_question(q_wrong_num, noisy_ctx)
        self.assertIsNone(bad_num)
        self.assertIn("quote_not_in_article", r_num)

        # Altered uppercase document code (`QH14` vs `QH15`) must STILL fail.
        q_wrong_code = _valid_question(
            4,
            dieu="117",
            quote="văn bản sửa đổi theo Luật 99/2025/QH14.",
        )
        bad_code, r_code = validate_quiz_question(q_wrong_code, noisy_ctx)
        self.assertIsNone(bad_code)
        self.assertIn("quote_not_in_article", r_code)

    def test_mcq_options_shuffled_preserves_correct_answer_and_spreads_positions(self):
        settings = SimpleNamespace(gemini_chat_model="fake")
        rng = random.Random(42)
        body = json.dumps({"questions": [_valid_question(i) for i in range(1, 6)]}, ensure_ascii=False)

        def fake_call(sys_p, usr_p, settings, schema, **kw):
            return GeminiJsonResult(body, "fake", 0.01, 200, 50, 10, 0, "STOP")

        position_counts = {0: 0, 1: 0, 2: 0, 3: 0}
        for _ in range(40):
            res = asyncio.run(generate_note_quiz(
                note_text="Điều 118 BLTTHS",
                legal_context=self.ctx,
                settings=settings,
                call_fn=fake_call,
                rng=rng,
            ))
            for idx, q in enumerate(res.questions, start=1):
                expected_opts = set(_valid_question(idx)["mcq_options"])
                self.assertEqual(set(q["mcq_options"]), expected_opts)
                self.assertEqual(q["mcq_correct"], _valid_question(idx)["mcq_correct"])
                self.assertIn(q["mcq_correct"], q["mcq_options"])
                position_counts[q["mcq_options"].index(q["mcq_correct"])] += 1

        # Across 200 questions, all 4 positions must be populated (well away from the old 82% A/B bias).
        for pos, count in position_counts.items():
            self.assertGreaterEqual(count, 25, f"Position {pos} under-represented: {position_counts}")

        # Direct helper check does not mutate original list.
        orig = _valid_question(1)
        orig_copy = list(orig["mcq_options"])
        shuffled = shuffle_mcq_options(orig, rng=random.Random(7))
        self.assertEqual(orig["mcq_options"], orig_copy)
        self.assertIn(shuffled["mcq_correct"], shuffled["mcq_options"])


# --- Route + Quota + Feature Flag + Missing Migration 0017 Tests ---------------------------------

try:
    from fastapi.testclient import TestClient

    from app.api import notes as notes_api
    from app.core.config import get_settings
    from app.core.rate_limit import limiter
    from app.core.security import require_supabase_user
    from app.main import app
    from app.models.auth import AuthUser

    _APP_IMPORTABLE = True
except Exception:
    _APP_IMPORTABLE = False


class _FakeTableQuery:
    def __init__(self, db: "_FakeNotesDb", name: str):
        self.db = db
        self.name = name
        self.op: str | None = None
        self.payload: Any = None
        self.count_mode: str | None = None
        self.filters: list = []
        self.order_col: str | None = None
        self.order_desc = False
        self.limit_n: int | None = None

    def select(self, columns: str, count: str | None = None):
        self.op = "select"
        self.count_mode = count
        return self

    def insert(self, row: dict):
        self.op = "insert"
        self.payload = copy.deepcopy(row)
        return self

    def update(self, row: dict):
        self.op = "update"
        self.payload = copy.deepcopy(row)
        return self

    def delete(self):
        self.op = "delete"
        return self

    def eq(self, col: str, val: Any):
        self.filters.append(lambda r: r.get(col) == val)
        return self

    def gte(self, col: str, val: Any):
        self.filters.append(lambda r: (r.get(col) or "") >= val)
        return self

    def lt(self, col: str, val: Any):
        self.filters.append(lambda r: (r.get(col) or "") < val)
        return self

    def order(self, col: str, desc: bool = False, nullsfirst: bool | None = None):
        self.order_col, self.order_desc = col, desc
        return self

    def limit(self, n: int):
        self.limit_n = n
        return self

    def range(self, start: int, end: int):
        self.limit_n = end - start + 1
        return self

    def or_(self, _expr: str):
        # For backfill_derived ("search_text.is.null,cited_articles.is.null")
        self.filters.append(lambda r: r.get("search_text") is None or r.get("cited_articles") is None)
        return self

    def retry(self, *_args, **_kwargs):
        return self

    def execute(self):
        if self.name in self.db.missing_tables:
            raise APIError({"code": "PGRST205", "message": f"table {self.name} not found"})
        rows = self.db.tables.setdefault(self.name, [])
        if self.op == "insert":
            now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
            item = {
                "id": str(uuid.uuid4()),
                "created_at": now_iso,
                "updated_at": now_iso,
                "last_score": None,
                "last_total": None,
                "last_answers": None,
                "last_submitted_at": None,
                **self.payload,
            }
            rows.append(item)
            return SimpleNamespace(data=[copy.deepcopy(item)], count=1)

        matched = [r for r in rows if all(fn(r) for fn in self.filters)]
        if self.op == "select":
            if self.order_col:
                matched.sort(key=lambda r: r.get(self.order_col) or "", reverse=self.order_desc)
            total_count = len(matched)
            if self.limit_n is not None:
                matched = matched[: self.limit_n]
            return SimpleNamespace(data=copy.deepcopy(matched), count=total_count if self.count_mode else None)

        if self.op == "update":
            updated = []
            for r in matched:
                r.update(copy.deepcopy(self.payload))
                updated.append(copy.deepcopy(r))
            return SimpleNamespace(data=updated, count=len(updated))

        if self.op == "delete":
            removed = list(matched)
            self.db.tables[self.name] = [r for r in rows if r not in matched]
            return SimpleNamespace(data=copy.deepcopy(removed), count=len(removed))

        raise AssertionError(f"Unsupported op {self.op}")


class _FakeNotesDb:
    def __init__(self):
        self.tables: dict[str, list[dict]] = {
            "user_notes": [],
            "user_note_ai_history": [],
            "user_note_quizzes": [],
            "user_note_quiz_usage_log": [],
            "llm_usage_events": [],
        }
        self.missing_tables: set[str] = set()

    def table(self, name: str):
        return _FakeTableQuery(self, name)


@unittest.skipUnless(_APP_IMPORTABLE, "app not importable without .env")
class NoteQuizRoutesTests(unittest.TestCase):
    def setUp(self):
        self.db = _FakeNotesDb()
        self.user_a = AuthUser(user_id=str(uuid.uuid4()), email="alice@law.edu.vn", claims={})
        self.user_b = AuthUser(user_id=str(uuid.uuid4()), email="bob@law.edu.vn", claims={})
        self.current_user = self.user_a
        self.settings = SimpleNamespace(
            google_api_key="fake-key",
            gemini_chat_model="gemini-flash-lite",
            gemini_embedding_model="gemini-embedding-001",
            resolved_complex_chat_model="gemini-flash-lite",
            qdrant_collection="tths",
            note_quiz_enabled=True,
            note_quiz_allowed_emails="",
            note_quiz_daily_user_limit=5,
            note_quiz_global_daily_limit=100,
        )
        catalog_cache.set_for_tests(SAMPLE_CATALOG)
        self.addCleanup(catalog_cache.set_for_tests, None)

        app.dependency_overrides[require_supabase_user] = lambda: self.current_user
        app.dependency_overrides[get_settings] = lambda: self.settings
        self.addCleanup(app.dependency_overrides.clear)
        app.state.supabase_client = self.db
        app.state.qdrant_client = object()
        limiter.enabled = False
        self.addCleanup(setattr, limiter, "enabled", True)
        self.client = TestClient(app)

        # Seed two notes for user_a: one with cited articles, one without.
        self.note_with_law_id = str(uuid.uuid4())
        self.note_empty_law_id = str(uuid.uuid4())
        now_iso = datetime.now(timezone.utc).isoformat()
        self.db.tables["user_notes"].extend([
            {
                "id": self.note_with_law_id,
                "user_id": self.user_a.user_id,
                "title": "Biện pháp tạm giữ",
                "content": "Ôn Điều 117 BLTTHS và Điều 118 BLTTHS về thời hạn tạm giữ.",
                "tag": "ôn thi",
                "chapter": "VII",
                "search_text": "bien phap tam giu",
                "cited_articles": cited_articles("Điều 117 BLTTHS Điều 118 BLTTHS", SAMPLE_CATALOG),
                "created_at": now_iso,
                "updated_at": now_iso,
            },
            {
                "id": self.note_empty_law_id,
                "user_id": self.user_a.user_id,
                "title": "Ghi chú chung",
                "content": "Chỉ ghi ý tưởng chung, không nhắc số điều nào.",
                "tag": None,
                "chapter": None,
                "search_text": "ghi chu chung",
                "cited_articles": [],
                "created_at": now_iso,
                "updated_at": now_iso,
            },
        ])

    def _mock_gemini_5_valid(self):
        body = {"questions": [_valid_question(i) for i in range(1, 6)]}
        req = httpx.Request("POST", "https://generativelanguage.googleapis.com/v1beta/fake")
        resp = httpx.Response(
            200,
            json={
                "candidates": [{"content": {"parts": [{"text": json.dumps(body, ensure_ascii=False)}]}, "finishReason": "STOP"}],
                "usageMetadata": {"promptTokenCount": 600, "candidatesTokenCount": 250, "thoughtsTokenCount": 80},
            },
            request=req,
        )
        return mock.patch.object(gemini_client.httpx, "post", return_value=resp)

    def _mock_qdrant_fetch(self):
        return mock.patch.object(note_quiz_service, "fetch_payloads", return_value=SAMPLE_PAYLOADS[:2])

    def test_feature_flag_and_allowlist_and_config(self):
        # Flag off -> 404 on every note-quiz route & features.note_quiz=False
        self.settings.note_quiz_enabled = False
        cfg = self.client.get("/api/notes/config").json()
        self.assertFalse(cfg["features"]["note_quiz"])
        self.assertEqual(self.client.get("/api/notes/quizzes").status_code, 404)
        self.assertEqual(self.client.post(f"/api/notes/{self.note_with_law_id}/quizzes").status_code, 404)

        # Allowlist restricts to alice only
        self.settings.note_quiz_enabled = True
        self.settings.note_quiz_allowed_emails = "alice@law.edu.vn"
        self.current_user = self.user_a
        self.assertTrue(self.client.get("/api/notes/config").json()["features"]["note_quiz"])
        self.assertEqual(self.client.get("/api/notes/quizzes").status_code, 200)

        self.current_user = self.user_b
        self.assertFalse(self.client.get("/api/notes/config").json()["features"]["note_quiz"])
        self.assertEqual(self.client.get("/api/notes/quizzes").status_code, 404)

    def test_zero_articles_returns_422_without_calling_llm_or_using_quota(self):
        resp = self.client.post(f"/api/notes/{self.note_empty_law_id}/quizzes")
        self.assertEqual(resp.status_code, 422)
        self.assertEqual(resp.json()["error"]["code"], "note_no_articles")
        self.assertEqual(len(self.db.tables["user_note_quiz_usage_log"]), 0)
        self.assertEqual(len(self.db.tables["llm_usage_events"]), 0)

    def test_full_crud_submit_hidden_answers_precedence_and_telemetry(self):
        with self._mock_qdrant_fetch(), self._mock_gemini_5_valid():
            created = self.client.post(f"/api/notes/{self.note_with_law_id}/quizzes")
        self.assertEqual(created.status_code, 201, created.text)
        data = created.json()
        quiz_id = data["id"]
        self.assertEqual(data["question_count"], 5)
        # Answer key must NOT leak before submit
        for q in data["questions"]:
            self.assertNotIn("mcq_correct", q)
            self.assertNotIn("explanation", q)
            self.assertNotIn("evidence_quote", q)

        # Token usage recorded in llm_usage_events
        usage_rows = self.db.tables["llm_usage_events"]
        self.assertEqual(len(usage_rows), 1)
        self.assertEqual(usage_rows[0]["source"], "notes")
        self.assertEqual(usage_rows[0]["path"], "notes_quiz")
        self.assertEqual(usage_rows[0]["prompt_tokens"], 600)
        self.assertEqual(usage_rows[0]["output_tokens"], 250)
        self.assertEqual(usage_rows[0]["thinking_tokens"], 80)

        # Static GET /api/notes/quizzes must NOT be swallowed by GET /api/notes/{note_id}
        all_resp = self.client.get("/api/notes/quizzes")
        self.assertEqual(all_resp.status_code, 200)
        self.assertEqual(len(all_resp.json()["quizzes"]), 1)
        self.assertEqual(all_resp.json()["quizzes"][0]["id"], quiz_id)

        # Per-note list and detail (still hiding answers)
        per_note = self.client.get(f"/api/notes/{self.note_with_law_id}/quizzes")
        self.assertEqual(per_note.status_code, 200)
        self.assertEqual(len(per_note.json()["quizzes"]), 1)

        detail = self.client.get(f"/api/notes/{self.note_with_law_id}/quizzes/{quiz_id}")
        self.assertEqual(detail.status_code, 200)
        for q in detail.json()["questions"]:
            self.assertNotIn("mcq_correct", q)

        # Ownership check: user_b gets 404
        self.current_user = self.user_b
        self.assertEqual(self.client.get(f"/api/notes/{self.note_with_law_id}/quizzes/{quiz_id}").status_code, 404)
        self.current_user = self.user_a

        # Server-side submit: 3 right, 2 wrong (options are shuffled, so match by text)
        answers = []
        for idx, q in enumerate(data["questions"], start=1):
            right_opt = f"Không quá 03 ngày (đáp án {idx})"
            wrong_opt = next(opt for opt in q["mcq_options"] if opt != right_opt)
            chosen = right_opt if idx <= 3 else wrong_opt
            answers.append({"question_id": q["question_id"], "selected_option": chosen})
        sub = self.client.post(
            f"/api/notes/{self.note_with_law_id}/quizzes/{quiz_id}/submit",
            json={"answers": answers},
        )
        self.assertEqual(sub.status_code, 200)
        sub_data = sub.json()
        self.assertEqual(sub_data["score"], 3)
        self.assertEqual(sub_data["total"], 5)
        self.assertTrue(sub_data["saved"])
        self.assertIn("evidence_quote", sub_data["results"][0])
        self.assertIn("explanation", sub_data["results"][0])

        # Summary reflects last_score/last_total
        after_list = self.client.get("/api/notes/quizzes").json()["quizzes"][0]
        self.assertEqual(after_list["last_score"], 3)
        self.assertEqual(after_list["last_total"], 5)

        # Delete removes quiz but keeps usage log row (quota not reset!)
        self.assertEqual(self.client.delete(f"/api/notes/{self.note_with_law_id}/quizzes/{quiz_id}").status_code, 204)
        self.assertEqual(len(self.db.tables["user_note_quizzes"]), 0)
        self.assertEqual(len(self.db.tables["user_note_quiz_usage_log"]), 1)

    def test_daily_user_and_global_limits_and_missing_migration_0017(self):
        # 1) User daily limit
        self.settings.note_quiz_daily_user_limit = 1
        with self._mock_qdrant_fetch(), self._mock_gemini_5_valid():
            r1 = self.client.post(f"/api/notes/{self.note_with_law_id}/quizzes")
            r2 = self.client.post(f"/api/notes/{self.note_with_law_id}/quizzes")
        self.assertEqual(r1.status_code, 201)
        self.assertEqual(r2.status_code, 429)
        self.assertEqual(r2.json()["error"]["code"], "note_quiz_daily_limit")

        # 2) Global daily limit
        self.settings.note_quiz_daily_user_limit = 10
        self.settings.note_quiz_global_daily_limit = 1
        with self._mock_qdrant_fetch(), self._mock_gemini_5_valid():
            r3 = self.client.post(f"/api/notes/{self.note_with_law_id}/quizzes")
        self.assertEqual(r3.status_code, 429)
        self.assertEqual(r3.json()["error"]["code"], "note_quiz_global_daily_limit")

        # 3) Missing migration 0017 -> 503 on quiz routes, 200 on pre-existing Vở ghi routes
        self.db.missing_tables.update({"user_note_quizzes", "user_note_quiz_usage_log"})
        self.assertEqual(self.client.get("/api/notes").status_code, 200)
        cfg = self.client.get("/api/notes/config")
        self.assertEqual(cfg.status_code, 200)
        self.assertFalse(cfg.json()["features"]["note_quiz"])

        r_list = self.client.get("/api/notes/quizzes")
        self.assertEqual(r_list.status_code, 503)
        self.assertEqual(r_list.json()["error"]["code"], "note_quiz_unavailable")
        r_create = self.client.post(f"/api/notes/{self.note_with_law_id}/quizzes")
        self.assertEqual(r_create.status_code, 503)
        self.assertEqual(r_create.json()["error"]["code"], "note_quiz_unavailable")


class EvalFixtureAndDryRunTests(unittest.TestCase):
    def test_eval_fixture_composition(self):
        self.assertEqual(len(run_note_quiz_eval.EVAL_NOTES), 20)
        cats = [n.category for n in run_note_quiz_eval.EVAL_NOTES]
        self.assertGreaterEqual(cats.count("wrong_law"), 5)
        self.assertGreaterEqual(cats.count("many_articles"), 2)

    @unittest.skipUnless(CHUNKS_PATH.exists(), "ingestion/chunks.json not present")
    def test_all_20_eval_notes_citations_exist_and_not_repealed_in_chunks_json(self):
        _, catalog = run_note_quiz_eval.load_corpus_chunks(CHUNKS_PATH)
        for note in run_note_quiz_eval.EVAL_NOTES:
            combined = f"{note.title}\n{note.content}"
            all_cited = cited_articles(combined, catalog)
            self.assertGreaterEqual(len(all_cited), 1, f"{note.note_id} has 0 verified articles")
            if note.category == "many_articles":
                self.assertGreater(len(all_cited), 8, f"{note.note_id} should mention > 8 distinct articles")
                capped = select_note_articles(combined, catalog)
                self.assertEqual(len(capped), 8)
            # Confirm no unverified/repealed core citation slipped into the fixture text
            from app.services import rag_citation_guard as guard
            from app.services.trial_rule9 import extract_citations

            for cit in guard._resolve_bare_from_text(extract_citations(combined)):
                doc = cit.law or BLTTHS_DOCUMENT
                self.assertIn(
                    (doc, cit.dieu),
                    catalog.articles,
                    f"{note.note_id} cites missing/repealed pair {(doc, cit.dieu)}",
                )

    @unittest.skipUnless(CHUNKS_PATH.exists(), "ingestion/chunks.json not present")
    def test_run_note_quiz_eval_dry_run_succeeds_with_zero_gemini_calls(self):
        with tempfile.TemporaryDirectory(prefix="tths-note-quiz-test-") as tmpdir:
            with mock.patch.object(run_note_quiz_eval, "generate_json_with_usage") as live_fn:
                rc = run_note_quiz_eval.main(["--dry-run", "--runs-per-note", "1", "--out-dir", tmpdir])
            self.assertEqual(rc, 0)
            live_fn.assert_not_called()
            jsonl_path = Path(tmpdir) / "results.jsonl"
            review_path = Path(tmpdir) / "review.md"
            self.assertTrue(jsonl_path.exists())
            self.assertTrue(review_path.exists())
            lines = [json.loads(line) for line in jsonl_path.read_text(encoding="utf-8").splitlines()]
            self.assertEqual(len(lines), 20)
            self.assertTrue(all(r["status"] == "ok" and r["accepted_count"] == 5 for r in lines))
            self.assertTrue(all(isinstance(r.get("rejected_questions"), list) for r in lines))


if __name__ == "__main__":
    unittest.main()
