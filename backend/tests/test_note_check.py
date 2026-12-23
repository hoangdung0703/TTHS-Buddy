"""Unit tests for B7: Detecting statutory contradictions in study notes.

Covers:
1. Input validation (> 6,000 chars -> 422 note_too_long, 0 articles -> 422 note_no_articles,
   masking unverified citations before the prompt).
2. Fail-closed code guards (note_excerpt mismatch/short, law_quote PDF-artifact cleanup & mismatch,
   pair-level Rule 9 on brief_reason, deduplication preferring high over medium, high vs medium split).
3. Retry once ONLY on invalid JSON/schema and NO retry when flags == [].
4. Content-hash cache & stale status: 2nd POST returns cached=True (0 LLM, 0 quota, 0 telemetry);
   editing note -> GET /check returns status="stale", flags=[]; never checked -> status="none".
5. Feature flags (NOTE_CHECK_ENABLED, NOTE_CHECK_ALLOWED_EMAILS, GET /api/notes/config features.note_check).
6. Daily quota (user + global -> 429), missing migration 0019 (503 note_check_unavailable on B7 routes,
   200 OK on pre-existing Vở ghi routes), and telemetry/llm_usage_events recording.
7. 40-note eval fixture verification against ingestion/chunks.json + run_note_check_eval.py --dry-run (0 Gemini).
"""
from __future__ import annotations

import asyncio
import copy
import json
import sys
import tempfile
import unittest
import uuid
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from postgrest.exceptions import APIError

BACKEND_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = BACKEND_ROOT.parent
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from app.core import request_telemetry as telemetry
from app.prompts.note_check_prompts import NOTE_CHECK_RESPONSE_SCHEMA
from app.services import note_check_service, note_quiz_service
from app.services.gemini_client import GeminiJsonResult
from app.services.note_check_service import (
    NOTE_CHECK_MAX_CHARS,
    NOTE_CHECK_PROMPT_VERSION,
    NoteCheckGenerationFailed,
    build_legal_context,
    check_note_contradictions,
    compute_note_content_hash,
    normalize_for_match,
    select_note_articles,
    strip_pdf_artifacts,
    validate_check_flag,
)
from app.services.notes_catalog import build_catalog, catalog_cache, cited_articles
from app.services.trial_config import BLHS_DOCUMENT, BLTTHS_DOCUMENT
from evaluation import run_note_check_eval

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
        "1. Thời hạn tạm giữ không quá 03 ngày kể từ khi Cơ quan điều tra nhận người bị giữ.\n"
        "2. Trường hợp cần thiết, người ra quyết định tạm giữ có thể gia hạn tạm giữ nhưng không quá 03 ngày. "
        "Mọi trường hợp gia hạn tạm giữ đều phải được45 Viện kiểm sát có thẩm quyền phê chuẩn.\n62\n"
        "Trong thời hạn 12 giờ kể từ khi nhận hồ sơ đề nghị gia hạn tạm giữ, Viện kiểm sát phải ra quyết định phê chuẩn.",
    ),
    _payload(
        BLHS_DOCUMENT, "13", "Phạm tội do dùng rượu, bia hoặc chất kích thích mạnh khác",
        "Người phạm tội trong tình trạng mất khả năng nhận thức hoặc khả năng điều khiển hành vi của mình "
        "do dùng rượu, bia hoặc chất kích thích mạnh khác, thì vẫn phải chịu trách nhiệm hình sự.",
        chuong="III",
    ),
]
SAMPLE_CATALOG = build_catalog(SAMPLE_PAYLOADS)
SAMPLE_NOTE = "Theo Điều 118 BLTTHS, thời hạn tạm giữ ban đầu không quá 05 ngày và do Tòa án phê chuẩn gia hạn."


def _valid_flag(
    *,
    doc: str = "BLTTHS",
    dieu: str = "118",
    note_excerpt: str = "thời hạn tạm giữ ban đầu không quá 05 ngày",
    law_quote: str = "Thời hạn tạm giữ không quá 03 ngày kể từ khi Cơ quan điều tra",
    category: str = "number_or_deadline",
    confidence: str = "high",
    brief_reason: str = "Nên đối chiếu lại thời hạn tạm giữ ban đầu tại Điều 118 Bộ luật Tố tụng hình sự (03 ngày).",
) -> dict:
    return {
        "source_document": doc,
        "dieu_number": dieu,
        "note_excerpt": note_excerpt,
        "law_quote": law_quote,
        "category": category,
        "confidence": confidence,
        "brief_reason": brief_reason,
    }


def _fake_json_res(payload: object, *, raw_text: str | None = None) -> GeminiJsonResult:
    text = raw_text if raw_text is not None else json.dumps(payload, ensure_ascii=False)
    return GeminiJsonResult(
        text=text,
        model="gemini-3.1-flash-lite",
        latency_seconds=0.12,
        prompt_tokens=900,
        output_tokens=140,
        thinking_tokens=320,
        cached_tokens=0,
        finish_reason="STOP",
    )


class GuardAndRetryUnitTests(unittest.TestCase):
    def setUp(self):
        self.selected = select_note_articles("Điều 118 BLTTHS", SAMPLE_CATALOG)
        self.legal_ctx = build_legal_context(self.selected, [SAMPLE_PAYLOADS[1]])
        self.note_norm = normalize_for_match(SAMPLE_NOTE)

    def test_valid_flag_passes_and_pdf_noise_in_corpus_matches_clean_quote(self):
        # Corpus has "được45" and page-number line "62"; clean quote must match after PDF cleanup.
        flag = _valid_flag(
            note_excerpt="do Tòa án phê chuẩn gia hạn",
            law_quote="Mọi trường hợp gia hạn tạm giữ đều phải được Viện kiểm sát có thẩm quyền phê chuẩn.",
            category="authority_or_subject",
        )
        cleaned, reasons = validate_check_flag(flag, note_text_norm=self.note_norm, legal_context=self.legal_ctx)
        self.assertEqual(reasons, [])
        self.assertIsNotNone(cleaned)
        self.assertEqual(cleaned["confidence"], "high")

    def test_note_excerpt_short_or_not_in_note_rejected(self):
        f_short = _valid_flag(note_excerpt="05 ngày")
        _, r_short = validate_check_flag(f_short, note_text_norm=self.note_norm, legal_context=self.legal_ctx)
        self.assertIn("note_excerpt_too_short", r_short)

        f_missing = _valid_flag(note_excerpt="thời hạn tạm giam là 10 ngày")
        _, r_missing = validate_check_flag(f_missing, note_text_norm=self.note_norm, legal_context=self.legal_ctx)
        self.assertIn("note_excerpt_not_in_note", r_missing)

    def test_law_quote_wrong_number_or_outside_pack_rejected(self):
        f_wrong_quote = _valid_flag(law_quote="Thời hạn tạm giữ không quá 05 ngày kể từ khi Cơ quan điều tra")
        _, r_wrong = validate_check_flag(f_wrong_quote, note_text_norm=self.note_norm, legal_context=self.legal_ctx)
        self.assertIn("law_quote_not_in_article", r_wrong)

        f_outside_pack = _valid_flag(dieu="119")
        _, r_out = validate_check_flag(f_outside_pack, note_text_norm=self.note_norm, legal_context=self.legal_ctx)
        self.assertIn("article_not_in_pack", r_out)

    def test_rule9_violation_in_brief_reason_rejected(self):
        f_rule9 = _valid_flag(
            brief_reason="Nên đối chiếu lại với Điều 118 và Điều 333 Bộ luật Tố tụng hình sự.",
        )
        _, reasons = validate_check_flag(f_rule9, note_text_norm=self.note_norm, legal_context=self.legal_ctx)
        self.assertTrue(any(r.startswith("rule9:brief_reason:") for r in reasons))

    def test_dedup_prefers_high_over_medium_and_splits_buckets(self):
        payload = {
            "flags": [
                _valid_flag(confidence="medium"),
                _valid_flag(confidence="high"),
                _valid_flag(
                    note_excerpt="do Tòa án phê chuẩn gia hạn",
                    law_quote="Mọi trường hợp gia hạn tạm giữ đều phải được Viện kiểm sát có thẩm quyền phê chuẩn.",
                    category="authority_or_subject",
                    confidence="medium",
                ),
            ]
        }
        calls: list[dict] = []

        def fake_call(sys_p, user_p, settings, schema, **kwargs):
            calls.append({"user_prompt": user_p, "kwargs": kwargs})
            return _fake_json_res(payload)

        res = asyncio.run(check_note_contradictions(
            note_text=SAMPLE_NOTE + " (tham khảo Điều 999 BLTTHS)",
            legal_context=self.legal_ctx,
            settings=SimpleNamespace(gemini_chat_model="gemini-3.1-flash-lite"),
            call_fn=fake_call,
        ))
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["kwargs"]["thinking_level"], "low")
        self.assertEqual(calls[0]["kwargs"]["temperature"], 0.0)
        # Unverified Điều 999 masked before prompt
        self.assertNotIn("Điều 999", calls[0]["user_prompt"])
        self.assertIn("[Điều chưa xác thực]", calls[0]["user_prompt"])
        # 1 high (deduped), 1 medium, 1 dropped duplicate
        self.assertEqual(len(res.flags), 1)
        self.assertEqual(res.flags[0]["confidence"], "high")
        self.assertEqual(len(res.medium_flags), 1)
        self.assertEqual(len(res.dropped_flags), 1)
        self.assertEqual(res.dropped_flags[0]["reasons"], ["duplicate_flag"])

    def test_schema_orders_analysis_before_flags(self):
        props = list(NOTE_CHECK_RESPONSE_SCHEMA["properties"].keys())
        self.assertEqual(props, ["analysis", "flags"])
        self.assertEqual(NOTE_CHECK_RESPONSE_SCHEMA["propertyOrdering"], ["analysis", "flags"])
        self.assertEqual(NOTE_CHECK_RESPONSE_SCHEMA["required"], ["analysis", "flags"])

    def test_strip_pdf_artifacts_removes_editorial_footnote_block_and_preserves_real_clauses(self):
        # Real excerpt structure from BLTTHS Điều 277 with embedded Luật 99/2025/QH15 footnote block.
        dieu_277_with_footnote = (
            "Điều 277. Thời hạn chuẩn bị xét xử\n"
            "1. Trong thời hạn 30 ngày đối với tội phạm ít nghiêm trọng, 45 ngày đối\n"
            "149 Cụm từ “Tòa án nhân dân cấp huyện” được thay thế bằng cụm từ “Tòa án nhân dân\n"
            "khu vực” theo quy định tại khoản 62 Điều 1 của Luật số 99/2025/QH15 sửa đổi, bổ sung một số\n"
            "điều của Bộ luật Tố tụng hình sự, có hiệu lực kể từ ngày 01 tháng 7 năm 2025.\n"
            "150 Cụm từ “thành phố trực thuộc Trung ương” được thay thế bằng cụm từ “thành phố”\n"
            "theo quy định tại khoản 68 Điều 1 của Luật số 99/2025/QH15 sửa đổi, bổ sung một số điều của\n"
            "Bộ luật Tố tụng hình sự, có hiệu lực kể từ ngày 01 tháng 7 năm 2025.\n"
            "148\n"
            "với tội phạm nghiêm trọng, 02 tháng đối với tội phạm rất nghiêm trọng."
        )
        cleaned = normalize_for_match(dieu_277_with_footnote, strip_pdf_noise=True)
        clean_quote = normalize_for_match(
            "Trong thời hạn 30 ngày đối với tội phạm ít nghiêm trọng, 45 ngày đối với tội phạm nghiêm trọng",
            strip_pdf_noise=True,
        )
        self.assertIn(clean_quote, cleaned)
        self.assertNotIn("luật số 99/2025/qh15", cleaned)

        # Negative test: real statutory clause containing law number & effective date MUST NOT be stripped.
        real_clause = (
            "Điều 509. Hiệu lực thi hành\n"
            "1. Bộ luật này có hiệu lực thi hành kể từ ngày 01 tháng 01 năm 2018.\n"
            "2. Điều này áp dụng đối với Luật số 101/2015/QH13 và các văn bản quy định tại khoản 6 Điều 206 của Bộ luật này."
        )
        cleaned_real = strip_pdf_artifacts(real_clause)
        self.assertIn("1. Bộ luật này có hiệu lực thi hành kể từ ngày 01 tháng 01 năm 2018.", cleaned_real)
        self.assertIn("Luật số 101/2015/QH13", cleaned_real)
        self.assertIn("khoản 6 Điều 206 của Bộ luật này.", cleaned_real)

    def test_dropped_flags_record_raw_note_excerpt_and_law_quote(self):
        bad_flag = _valid_flag(
            note_excerpt="thời hạn tạm giữ ban đầu không quá 05 ngày",
            law_quote="Câu luật không hề có trong Điều 118 BLTTHS",
        )

        def fake_call(*_args, **_kwargs):
            return _fake_json_res({"analysis": "Kiểm tra Điều 118.", "flags": [bad_flag]})

        res = asyncio.run(check_note_contradictions(
            note_text=SAMPLE_NOTE,
            legal_context=self.legal_ctx,
            settings=SimpleNamespace(gemini_chat_model="gemini-3.1-flash-lite"),
            call_fn=fake_call,
        ))
        self.assertEqual(res.analysis, "Kiểm tra Điều 118.")
        self.assertEqual(res.flags, [])
        self.assertEqual(len(res.dropped_flags), 1)
        self.assertIn("law_quote_not_in_article", res.dropped_flags[0]["reasons"])
        self.assertEqual(res.dropped_flags[0]["note_excerpt"], bad_flag["note_excerpt"])
        self.assertEqual(res.dropped_flags[0]["law_quote"], bad_flag["law_quote"])

    def test_empty_flags_does_not_retry(self):
        call_count = 0

        def fake_call(*_args, **_kwargs):
            nonlocal call_count
            call_count += 1
            return _fake_json_res({"flags": []})

        res = asyncio.run(check_note_contradictions(
            note_text=SAMPLE_NOTE,
            legal_context=self.legal_ctx,
            settings=SimpleNamespace(gemini_chat_model="gemini-3.1-flash-lite"),
            call_fn=fake_call,
        ))
        self.assertEqual(call_count, 1)
        self.assertEqual(res.attempts, 1)
        self.assertEqual(res.flags, [])
        self.assertEqual(res.medium_flags, [])

    def test_invalid_json_retries_once_then_succeeds_or_fails_closed(self):
        responses = [
            _fake_json_res(None, raw_text="{not valid json"),
            _fake_json_res({"flags": [_valid_flag()]}),
        ]
        idx = 0

        def fake_call(*_args, **_kwargs):
            nonlocal idx
            r = responses[idx]
            idx += 1
            return r

        res = asyncio.run(check_note_contradictions(
            note_text=SAMPLE_NOTE,
            legal_context=self.legal_ctx,
            settings=SimpleNamespace(gemini_chat_model="gemini-3.1-flash-lite"),
            call_fn=fake_call,
        ))
        self.assertEqual(idx, 2)
        self.assertEqual(res.attempts, 2)
        self.assertEqual(len(res.flags), 1)

        # Two invalid JSONs -> fails closed
        def always_bad(*_args, **_kwargs):
            return _fake_json_res(None, raw_text="not json")

        with self.assertRaises(NoteCheckGenerationFailed) as ctx:
            asyncio.run(check_note_contradictions(
                note_text=SAMPLE_NOTE,
                legal_context=self.legal_ctx,
                settings=SimpleNamespace(gemini_chat_model="gemini-3.1-flash-lite"),
                call_fn=always_bad,
            ))
        self.assertEqual(ctx.exception.attempts, 2)


# --- Route, Cache, Stale, Quota, Feature Flag, Migration 0019 Compatibility Tests ---------------

try:
    from fastapi.testclient import TestClient

    from app.core.config import get_settings
    from app.core.rate_limit import limiter
    from app.core.security import require_supabase_user
    from app.main import app
    from app.models.auth import AuthUser

    _APP_IMPORTABLE = True
except Exception:  # pragma: no cover
    _APP_IMPORTABLE = False


class _FakeTableQuery:
    def __init__(self, db: "_FakeNotesDb", name: str):
        self.db = db
        self.name = name
        self.op = "select"
        self.payload = None
        self.on_conflict: str | None = None
        self.filters: list = []
        self.order_col: str | None = None
        self.order_desc = False
        self.limit_n: int | None = None
        self.count_mode: str | None = None

    def select(self, *_cols, count=None):
        self.op = "select"
        self.count_mode = count
        return self

    def insert(self, payload):
        self.op = "insert"
        self.payload = copy.deepcopy(payload)
        return self

    def upsert(self, payload, on_conflict: str | None = None):
        self.op = "upsert"
        self.payload = copy.deepcopy(payload)
        self.on_conflict = on_conflict
        return self

    def update(self, payload):
        self.op = "update"
        self.payload = copy.deepcopy(payload)
        return self

    def delete(self):
        self.op = "delete"
        return self

    def eq(self, col: str, val):
        self.filters.append(lambda r, c=col, v=val: r.get(c) == v)
        return self

    def gte(self, col: str, val):
        self.filters.append(lambda r, c=col, v=val: (r.get(c) or "") >= v)
        return self

    def lt(self, col: str, val):
        self.filters.append(lambda r, c=col, v=val: (r.get(c) or "") < v)
        return self

    def order(self, col: str, desc: bool = False, **_kwargs):
        self.order_col, self.order_desc = col, desc
        return self

    def limit(self, n: int):
        self.limit_n = n
        return self

    def range(self, start: int, end: int):
        self.limit_n = end - start + 1
        return self

    def or_(self, _expr: str):
        self.filters.append(lambda r: r.get("search_text") is None or r.get("cited_articles") is None)
        return self

    def retry(self, *_args, **_kwargs):
        return self

    def execute(self):
        if self.name in self.db.missing_tables:
            raise APIError({"code": "PGRST205", "message": f"table {self.name} not found"})
        rows = self.db.tables.setdefault(self.name, [])
        now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")

        if self.op == "insert":
            item = {
                "id": str(uuid.uuid4()),
                "created_at": now_iso,
                "updated_at": now_iso,
                **self.payload,
            }
            rows.append(item)
            return SimpleNamespace(data=[copy.deepcopy(item)], count=1)

        if self.op == "upsert":
            conflict_cols = [c.strip() for c in (self.on_conflict or "").split(",") if c.strip()]
            existing = None
            if conflict_cols:
                for r in rows:
                    if all(r.get(c) == self.payload.get(c) for c in conflict_cols):
                        existing = r
                        break
            if existing is not None:
                existing.update(copy.deepcopy(self.payload))
                return SimpleNamespace(data=[copy.deepcopy(existing)], count=1)
            item = {
                "id": str(uuid.uuid4()),
                "created_at": now_iso,
                "checked_at": now_iso,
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
            "user_note_checks": [],
            "user_note_check_usage_log": [],
            "llm_usage_events": [],
        }
        self.missing_tables: set[str] = set()

    def table(self, name: str):
        return _FakeTableQuery(self, name)


@unittest.skipUnless(_APP_IMPORTABLE, "app not importable without .env")
class NoteCheckRoutesTests(unittest.TestCase):
    def setUp(self):
        self.db = _FakeNotesDb()
        self.user_a = AuthUser(user_id=str(uuid.uuid4()), email="alice@law.edu.vn", claims={})
        self.user_b = AuthUser(user_id=str(uuid.uuid4()), email="bob@law.edu.vn", claims={})
        self.current_user = self.user_a
        self.settings = SimpleNamespace(
            google_api_key="fake-key",
            gemini_chat_model="gemini-3.1-flash-lite",
            gemini_embedding_model="gemini-embedding-001",
            resolved_complex_chat_model="gemini-3.1-flash-lite",
            qdrant_collection="tths",
            note_quiz_enabled=False,
            note_quiz_allowed_emails="",
            note_check_enabled=True,
            note_check_allowed_emails="",
            note_check_daily_user_limit=30,
            note_check_global_daily_limit=300,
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

        now_iso = datetime.now(timezone.utc).isoformat()
        self.note_id = str(uuid.uuid4())
        self.note_no_law_id = str(uuid.uuid4())
        self.note_long_id = str(uuid.uuid4())
        self.db.tables["user_notes"].extend([
            {
                "id": self.note_id,
                "user_id": self.user_a.user_id,
                "title": "Thời hạn tạm giữ",
                "content": SAMPLE_NOTE,
                "tag": "ôn thi",
                "chapter": "VII",
                "search_text": "thoi han tam giu",
                "cited_articles": cited_articles(SAMPLE_NOTE, SAMPLE_CATALOG),
                "created_at": now_iso,
                "updated_at": now_iso,
            },
            {
                "id": self.note_no_law_id,
                "user_id": self.user_a.user_id,
                "title": "Ghi chú chung",
                "content": "Không nhắc tới bất kỳ điều luật nào.",
                "tag": None,
                "chapter": None,
                "search_text": "ghi chu chung",
                "cited_articles": [],
                "created_at": now_iso,
                "updated_at": now_iso,
            },
            {
                "id": self.note_long_id,
                "user_id": self.user_a.user_id,
                "title": "Ghi chú quá dài",
                "content": "Điều 118 BLTTHS " + ("a" * (NOTE_CHECK_MAX_CHARS + 50)),
                "tag": None,
                "chapter": "VII",
                "search_text": "ghi chu qua dai",
                "cited_articles": cited_articles("Điều 118 BLTTHS", SAMPLE_CATALOG),
                "created_at": now_iso,
                "updated_at": now_iso,
            },
        ])

    def _patch_qdrant(self):
        return mock.patch.object(note_quiz_service, "fetch_payloads", return_value=[SAMPLE_PAYLOADS[1]])

    def test_feature_flags_allowlist_and_config(self):
        self.settings.note_check_enabled = False
        cfg = self.client.get("/api/notes/config").json()
        self.assertFalse(cfg["features"]["note_check"])
        self.assertEqual(self.client.get(f"/api/notes/{self.note_id}/check").status_code, 404)
        self.assertEqual(self.client.post(f"/api/notes/{self.note_id}/check").status_code, 404)

        self.settings.note_check_enabled = True
        self.settings.note_check_allowed_emails = "alice@law.edu.vn"
        self.current_user = self.user_a
        self.assertTrue(self.client.get("/api/notes/config").json()["features"]["note_check"])

        self.current_user = self.user_b
        self.assertFalse(self.client.get("/api/notes/config").json()["features"]["note_check"])
        self.assertEqual(self.client.get(f"/api/notes/{self.note_id}/check").status_code, 404)

    def test_input_validation_422_and_ownership_404(self):
        r_long = self.client.post(f"/api/notes/{self.note_long_id}/check")
        self.assertEqual(r_long.status_code, 422)
        self.assertEqual(r_long.json()["error"]["code"], "note_too_long")

        r_no_law = self.client.post(f"/api/notes/{self.note_no_law_id}/check")
        self.assertEqual(r_no_law.status_code, 422)
        self.assertEqual(r_no_law.json()["error"]["code"], "note_no_articles")

        self.current_user = self.user_b
        self.assertEqual(self.client.get(f"/api/notes/{self.note_id}/check").status_code, 404)
        self.assertEqual(self.client.post(f"/api/notes/{self.note_id}/check").status_code, 404)

    def test_cache_hit_stale_none_and_telemetry(self):
        # 1. Never checked -> GET returns status="none"
        r0 = self.client.get(f"/api/notes/{self.note_id}/check")
        self.assertEqual(r0.status_code, 200)
        self.assertEqual(r0.json()["status"], "none")
        self.assertEqual(r0.json()["flags"], [])

        llm_calls = 0

        def fake_gemini(*_args, **_kwargs):
            nonlocal llm_calls
            llm_calls += 1
            # Simulate gemini_client recording token usage on current telemetry
            telemetry.record_llm_usage(
                "gemini-3.1-flash-lite",
                prompt_tokens=1100,
                output_tokens=150,
                thinking_tokens=300,
                cached_tokens=0,
            )
            return _fake_json_res({
                "analysis": "Điều 118 quy định 03 ngày, ghi chú ghi 05 ngày -> mâu thuẫn.",
                "flags": [
                    _valid_flag(confidence="high"),
                    _valid_flag(
                        note_excerpt="do Tòa án phê chuẩn gia hạn",
                        law_quote="Mọi trường hợp gia hạn tạm giữ đều phải được Viện kiểm sát có thẩm quyền phê chuẩn.",
                        category="authority_or_subject",
                        confidence="medium",
                    ),
                ],
            })

        with self._patch_qdrant(), mock.patch.object(note_check_service, "generate_json_with_usage", side_effect=fake_gemini):
            # 2. First POST -> cache miss, 1 LLM call, 1 usage log, 1 telemetry event, only high flag stored/returned
            r1 = self.client.post(f"/api/notes/{self.note_id}/check")
            self.assertEqual(r1.status_code, 200)
            body1 = r1.json()
            self.assertNotIn("analysis", body1)
            self.assertNotIn("analysis", self.db.tables["user_note_checks"][0])
            self.assertEqual(body1["status"], "fresh")
            self.assertFalse(body1["cached"])
            self.assertEqual(body1["prompt_version"], NOTE_CHECK_PROMPT_VERSION)
            self.assertEqual(len(body1["flags"]), 1)
            self.assertEqual(body1["flags"][0]["confidence"], "high")
            self.assertEqual(llm_calls, 1)
            self.assertEqual(len(self.db.tables["user_note_check_usage_log"]), 1)
            self.assertEqual(len(self.db.tables["llm_usage_events"]), 1)
            ev = self.db.tables["llm_usage_events"][0]
            self.assertEqual(ev["source"], "notes")
            self.assertEqual(ev["path"], "notes_check")
            self.assertEqual(ev["prompt_tokens"], 1100)
            self.assertEqual(ev["thinking_tokens"], 300)

            # 3. GET -> status="fresh" with cached high flag
            r_get = self.client.get(f"/api/notes/{self.note_id}/check")
            self.assertEqual(r_get.status_code, 200)
            self.assertEqual(r_get.json()["status"], "fresh")
            self.assertEqual(len(r_get.json()["flags"]), 1)

            # 4. Second POST on unchanged content -> cache hit (0 extra LLM, 0 extra quota, 0 extra telemetry)
            r2 = self.client.post(f"/api/notes/{self.note_id}/check")
            self.assertEqual(r2.status_code, 200)
            self.assertEqual(r2.json()["status"], "fresh")
            self.assertTrue(r2.json()["cached"])
            self.assertEqual(llm_calls, 1)
            self.assertEqual(len(self.db.tables["user_note_check_usage_log"]), 1)
            self.assertEqual(len(self.db.tables["llm_usage_events"]), 1)

        # 5. Modify note content -> GET returns status="stale", flags=[]
        self.db.tables["user_notes"][0]["content"] = "Theo Điều 118 BLTTHS, thời hạn tạm giữ ban đầu không quá 03 ngày."
        r_stale = self.client.get(f"/api/notes/{self.note_id}/check")
        self.assertEqual(r_stale.status_code, 200)
        self.assertEqual(r_stale.json()["status"], "stale")
        self.assertEqual(r_stale.json()["flags"], [])
        self.assertEqual(
            r_stale.json()["content_hash"],
            compute_note_content_hash("Thời hạn tạm giữ\n" + self.db.tables["user_notes"][0]["content"]),
        )

    def test_daily_user_and_global_quota_429(self):
        now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
        self.settings.note_check_daily_user_limit = 2
        self.db.tables["user_note_check_usage_log"].extend([
            {"id": str(uuid.uuid4()), "user_id": self.user_a.user_id, "created_at": now_iso},
            {"id": str(uuid.uuid4()), "user_id": self.user_a.user_id, "created_at": now_iso},
        ])
        r_user = self.client.post(f"/api/notes/{self.note_id}/check")
        self.assertEqual(r_user.status_code, 429)
        self.assertEqual(r_user.json()["error"]["code"], "note_check_daily_limit")

        self.settings.note_check_daily_user_limit = 30
        self.settings.note_check_global_daily_limit = 2
        r_global = self.client.post(f"/api/notes/{self.note_id}/check")
        self.assertEqual(r_global.status_code, 429)
        self.assertEqual(r_global.json()["error"]["code"], "note_check_global_daily_limit")

    def test_missing_migration_0019_returns_503_and_keeps_legacy_notes_200(self):
        self.db.missing_tables.update({"user_note_checks", "user_note_check_usage_log"})
        cfg = self.client.get("/api/notes/config")
        self.assertEqual(cfg.status_code, 200)
        self.assertFalse(cfg.json()["features"]["note_check"])

        # Pre-existing Vở ghi routes still return 200 OK
        self.assertEqual(self.client.get("/api/notes").status_code, 200)
        self.assertEqual(self.client.get(f"/api/notes/{self.note_id}").status_code, 200)

        # B7 routes fail closed with 503 note_check_unavailable
        r_get = self.client.get(f"/api/notes/{self.note_id}/check")
        self.assertEqual(r_get.status_code, 503)
        self.assertEqual(r_get.json()["error"]["code"], "note_check_unavailable")

        r_post = self.client.post(f"/api/notes/{self.note_id}/check")
        self.assertEqual(r_post.status_code, 503)
        self.assertEqual(r_post.json()["error"]["code"], "note_check_unavailable")


@unittest.skipUnless(CHUNKS_PATH.exists(), "ingestion/chunks.json not present")
class NoteCheckEvalFixtureTests(unittest.TestCase):
    def test_40_eval_notes_composition_and_verified_against_chunks_json(self):
        notes = run_note_check_eval.EVAL_NOTES
        self.assertEqual(len(notes), 40)
        groups = [n.group for n in notes]
        self.assertEqual(groups.count("correct"), 10)
        self.assertEqual(groups.count("trap_correct"), 10)
        self.assertEqual(groups.count("wrong_law"), 20)
        self.assertEqual(len({n.note_id for n in notes}), 40)

        _, catalog = run_note_check_eval.load_corpus_chunks(CHUNKS_PATH)
        for note in notes:
            combined = f"{note.title}\n{note.content}"
            self.assertLessEqual(len(combined), NOTE_CHECK_MAX_CHARS)
            selected = select_note_articles(combined, catalog)
            self.assertGreaterEqual(len(selected), 1, f"{note.note_id} has no verified articles in chunks.json")
            selected_pairs = {(a["document"], a["dieu_number"]) for a in selected}
            # Every cited article must exist in the non-repealed catalog
            for item in selected:
                doc = BLTTHS_DOCUMENT if item["document"] == "BLTTHS" else BLHS_DOCUMENT
                self.assertIn((doc, item["dieu_number"]), catalog.articles)
            if note.group == "wrong_law":
                self.assertGreaterEqual(len(note.expected_articles), 1, f"{note.note_id} missing expected_articles")
                for exp_pair in note.expected_articles:
                    self.assertIn(
                        exp_pair,
                        selected_pairs,
                        f"{note.note_id} expected_article {exp_pair} not in selected {selected_pairs}",
                    )
            else:
                self.assertEqual(note.expected_articles, ())

    def test_chunks_json_dieu_277_and_118_match_clean_quotes_after_pdf_cleanup(self):
        payloads, catalog = run_note_check_eval.load_corpus_chunks(CHUNKS_PATH)
        by_pair: dict[tuple[str, str], list[dict]] = {}
        for p in payloads:
            by_pair.setdefault((p["source_document"], p["dieu_number"]), []).append(p)

        # BLTTHS Điều 277 has embedded Luật 99/2025/QH15 footnote block mid-sentence in khoản 1.
        sel_277 = select_note_articles("Điều 277 BLTTHS", catalog)
        ctx_277 = build_legal_context(sel_277, by_pair[(BLTTHS_DOCUMENT, "277")])
        flag_277 = _valid_flag(
            dieu="277",
            note_excerpt="thời hạn chuẩn bị xét xử đối với tội phạm ít nghiêm trọng là 45 ngày",
            law_quote="Trong thời hạn 30 ngày đối với tội phạm ít nghiêm trọng, 45 ngày đối với tội phạm nghiêm trọng",
            brief_reason="Nên đối chiếu lại thời hạn chuẩn bị xét xử tại Điều 277 Bộ luật Tố tụng hình sự.",
        )
        note_277 = "Điều 277 BLTTHS: thời hạn chuẩn bị xét xử đối với tội phạm ít nghiêm trọng là 45 ngày."
        cleaned_277, reasons_277 = validate_check_flag(
            flag_277,
            note_text_norm=normalize_for_match(note_277),
            legal_context=ctx_277,
        )
        self.assertEqual(reasons_277, [])
        self.assertIsNotNone(cleaned_277)

        # BLTTHS Điều 118 has glued footnote "được45" in khoản 2.
        sel_118 = select_note_articles("Điều 118 BLTTHS", catalog)
        ctx_118 = build_legal_context(sel_118, by_pair[(BLTTHS_DOCUMENT, "118")])
        flag_118 = _valid_flag(
            dieu="118",
            note_excerpt="do Tòa án phê chuẩn gia hạn",
            law_quote="Mọi trường hợp gia hạn tạm giữ đều phải được Viện kiểm sát có thẩm quyền phê chuẩn.",
            category="authority_or_subject",
        )
        cleaned_118, reasons_118 = validate_check_flag(
            flag_118,
            note_text_norm=normalize_for_match(SAMPLE_NOTE),
            legal_context=ctx_118,
        )
        self.assertEqual(reasons_118, [])
        self.assertIsNotNone(cleaned_118)

    def test_run_note_check_eval_dry_run_succeeds_with_zero_gemini_calls(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            with mock.patch.object(run_note_check_eval, "generate_json_with_usage") as live_fn:
                rc = run_note_check_eval.main(["--dry-run", "--runs-per-note", "1", "--out-dir", tmpdir])
                self.assertEqual(rc, 0)
                live_fn.assert_not_called()
            jsonl = Path(tmpdir) / "results.jsonl"
            review = Path(tmpdir) / "review.md"
            self.assertTrue(jsonl.exists())
            self.assertTrue(review.exists())
            lines = [json.loads(line) for line in jsonl.read_text(encoding="utf-8").splitlines() if line.strip()]
            self.assertEqual(len(lines), 40)
            self.assertTrue(all(r["status"] == "ok" for r in lines))


if __name__ == "__main__":
    unittest.main()
