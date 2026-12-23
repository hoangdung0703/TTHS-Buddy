"""Vở ghi v2 (docs/vo-ghi/API-CONTRACT.md): chương list from the corpus, chapter suggestion,
cited_articles by (văn bản, Điều) pair, accent-insensitive search, chapter filter, ownership,
per-note AI history, asking about the whole note through rule 9, and running before migration 0015.

No network: Supabase is an in-memory fake that answers like PostgREST (including the error codes
of a column or table that does not exist yet), the model and retrieval are the fakes of
test_rag_rule9_flow. The corpus checks read ingestion/chunks.json and skip when it is absent."""
from __future__ import annotations

import copy
import json
import logging
import re
import unittest
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from postgrest.exceptions import APIError

try:
    from fastapi.testclient import TestClient

    from app.api import notes as notes_api
    from app.core.config import get_settings
    from app.core.rate_limit import limiter
    from app.core.security import require_supabase_user
    from app.main import app
except Exception as error:  # no .env in a fresh clone: app.main cannot build its settings
    raise unittest.SkipTest(f"app not importable here: {type(error).__name__}")

from app.models.auth import AuthUser
from app.prompts.rag_prompts import (
    NOTE_BLOCK_START,
    NOTE_ECHO_FALLBACK_ANSWER,
    PASSAGE_BLOCK_START,
    PASSAGE_ECHO_FALLBACK_ANSWER,
    RULE9_VIOLATION_FALLBACK_ANSWER,
)
from app.services import notes_ask_service, notes_history_service, rag_service
from app.services.notes_catalog import (
    build_catalog,
    catalog_cache,
    cited_articles,
    clean_chuong_title,
    is_valid_chapter,
    suggest_chapter,
)
from app.services.notes_service import normalize_search_text
from app.services.trial_config import BLHS_DOCUMENT, BLTTHS_DOCUMENT
from tests.test_log_privacy import CaptureAll
from tests.test_rag_rule9_flow import CORPUS, FakeModel, retrieval

CHUNKS_PATH = Path(__file__).resolve().parents[2] / "ingestion" / "chunks.json"
BLTTHS_VERSION = "BLTTHS 2015 (số 101/2015/QH13, sửa đổi bổ sung 2021)"
BLHS_VERSION = "BLHS - Văn bản hợp nhất năm 2025"
CH_VII = "BIỆN PHÁP NGĂN CHẶN, BIỆN PHÁP CƯỠNG CHẾ"

# Fixture payloads: Điều numbers, titles and chương copied from ingestion/chunks.json.
FIXTURE_PAYLOADS = [
    {"source_document": BLTTHS_DOCUMENT, "law_version": BLTTHS_VERSION, "dieu_number": "13",
     "dieu_title": "Suy đoán vô tội", "chuong_number": "II", "chuong_title": "NHỮNG NGUYÊN TẮC CƠ BẢN"},
    {"source_document": BLTTHS_DOCUMENT, "law_version": BLTTHS_VERSION, "dieu_number": "109",
     "dieu_title": "Các biện pháp ngăn chặn", "chuong_number": "VII", "chuong_title": CH_VII},
    {"source_document": BLTTHS_DOCUMENT, "law_version": BLTTHS_VERSION, "dieu_number": "117",
     "dieu_title": "Tạm giữ", "chuong_number": "VII", "chuong_title": CH_VII},
    {"source_document": BLTTHS_DOCUMENT, "law_version": BLTTHS_VERSION, "dieu_number": "118",
     "dieu_title": "Thời hạn tạm giữ", "chuong_number": "VII", "chuong_title": CH_VII},
    {"source_document": BLTTHS_DOCUMENT, "law_version": BLTTHS_VERSION, "dieu_number": "173",
     "dieu_title": "Thời hạn tạm giam để điều tra", "chuong_number": "X",
     "chuong_title": "NHỮNG QUY ĐỊNH CHUNG VỀ ĐIỀU TRA VỤ ÁN HÌNH SỰ"},
    {"source_document": BLHS_DOCUMENT, "law_version": BLHS_VERSION, "dieu_number": "173",
     "dieu_title": "Tội trộm cắp tài sản", "chuong_number": "XVI", "chuong_title": "CÁC TỘI XÂM PHẠM SỞ HỮU"},
    {"source_document": "Thông tư liên tịch 02/2017.pdf", "law_version": "TTLT 02/2017", "dieu_number": "13",
     "dieu_title": "x", "chuong_number": "I", "chuong_title": "X"},
]
FIXTURE = build_catalog(FIXTURE_PAYLOADS)


def load_chunks():
    if not CHUNKS_PATH.exists():
        raise unittest.SkipTest("ingestion/chunks.json not present")
    return json.loads(CHUNKS_PATH.read_text())


# --------------------------------------------------------------------------- fake Supabase

V1_NOTE_COLUMNS = {"id", "user_id", "title", "content", "tag", "created_at", "updated_at"}
V2_NOTE_COLUMNS = V1_NOTE_COLUMNS | {"chapter", "search_text", "cited_articles"}
V3_NOTE_COLUMNS = V2_NOTE_COLUMNS | {"is_pinned", "pinned_at"}
HISTORY_COLUMNS = {"id", "user_id", "note_id", "scope", "question", "answer", "citations", "is_fallback",
                   "conversation_id", "created_at"}


def _api_error(code: str) -> APIError:
    return APIError({"code": code, "message": "schema", "details": None, "hint": None})


class FakeQuery:
    def __init__(self, db: "FakeSupabase", table: str):
        self.db, self.table_name = db, table
        self.op, self.payload, self.columns = None, None, None
        self.filters, self.orders, self.window, self.max_rows = [], [], None, None

    # PostgREST builder surface used by the services
    def select(self, columns):
        self.op, self.columns = "select", [c.strip() for c in columns.split(",")]
        return self

    def insert(self, row):
        self.op, self.payload = "insert", dict(row)
        return self

    def update(self, row):
        self.op, self.payload = "update", dict(row)
        return self

    def delete(self):
        self.op = "delete"
        return self

    def eq(self, column, value):
        self.filters.append((column, lambda v, x=value: v == x))
        return self

    def in_(self, column, values):
        allowed = set(values)
        self.filters.append((column, lambda v, xs=allowed: v in xs))
        return self

    def ilike(self, column, pattern):
        needle = pattern.strip("%").lower()
        self.filters.append((column, lambda v: v is not None and needle in str(v).lower()))
        return self

    def is_(self, column, value):
        assert value == "null"
        self.filters.append((column, lambda v: v is None))
        return self

    def or_(self, expression):
        columns = [part.split(".")[0] for part in expression.split(",")]
        assert all(part.endswith(".is.null") for part in expression.split(","))
        self.filters.append((tuple(columns), None))
        return self

    def order(self, column, desc=False, nullsfirst=None):
        self.orders.append((column, desc, nullsfirst))
        return self

    def range(self, start, end):
        self.window = (start, end)
        return self

    def limit(self, n):
        self.max_rows = n
        return self

    def retry(self, _flag):
        return self

    def execute(self):
        return SimpleNamespace(data=self.db.run(self))


class FakeSupabase:
    def __init__(self, migrated: bool = True, pin_migrated: bool | None = None):
        self.migrated = migrated
        self.pin_migrated = migrated if pin_migrated is None else pin_migrated
        self.rows: dict[str, list[dict]] = {"user_notes": [], "user_note_ai_history": []}
        self._clock = datetime(2026, 12, 1, tzinfo=timezone.utc)

    def table(self, name):
        return FakeQuery(self, name)

    def _columns(self, table):
        if table == "user_notes":
            if self.migrated and self.pin_migrated:
                return V3_NOTE_COLUMNS
            return V2_NOTE_COLUMNS if self.migrated else V1_NOTE_COLUMNS
        if table == "user_note_ai_history" and self.migrated:
            return HISTORY_COLUMNS
        raise _api_error("PGRST205")

    def _now(self):
        self._clock += timedelta(seconds=1)
        return self._clock.isoformat()

    def run(self, q: FakeQuery):
        known = self._columns(q.table_name)
        used = {c for c, _ in q.filters if isinstance(c, str)} | {c for cols, _ in q.filters
                                                                  if isinstance(cols, tuple) for c in cols}
        used |= {c for c, _, _ in q.orders} | set(q.columns or [])
        if used - known:
            raise _api_error("42703")
        if q.payload and set(q.payload) - known:
            raise _api_error("PGRST204")
        table = self.rows[q.table_name]
        if q.op == "insert":
            row = {c: None for c in known}
            row.update({"id": str(uuid.uuid4()), "created_at": self._now()})
            if q.table_name == "user_notes":
                row["updated_at"] = row["created_at"]
                if "is_pinned" in known:
                    row["is_pinned"] = False
            else:
                row.update({"citations": [], "is_fallback": False})
            row.update(copy.deepcopy(q.payload))
            table.append(row)
            return [copy.deepcopy(row)]
        matched = [r for r in table if self._matches(r, q.filters)]
        if q.op == "update":
            for r in matched:
                r.update(copy.deepcopy(q.payload))
            return copy.deepcopy(matched)
        if q.op == "delete":
            for r in matched:
                table.remove(r)
                if q.table_name == "user_notes" and self.migrated:   # ON DELETE CASCADE
                    self.rows["user_note_ai_history"] = [h for h in self.rows["user_note_ai_history"]
                                                         if h["note_id"] != r["id"]]
            return copy.deepcopy(matched)
        for column, desc, nullsfirst in reversed(q.orders):
            non_null = [r for r in matched if r[column] is not None]
            nulls = [r for r in matched if r[column] is None]
            non_null.sort(key=lambda r: r[column], reverse=desc)
            # PostgREST/Postgres default: NULLS LAST for ASC, NULLS FIRST for DESC unless nullsfirst is set.
            put_nulls_first = (desc if nullsfirst is None else nullsfirst)
            matched = (nulls + non_null) if put_nulls_first else (non_null + nulls)
        if q.window:
            matched = matched[q.window[0]:q.window[1] + 1]
        if q.max_rows is not None:
            matched = matched[:q.max_rows]
        return [{c: copy.deepcopy(r[c]) for c in q.columns} for r in matched]

    @staticmethod
    def _matches(row, filters):
        for column, test in filters:
            if isinstance(column, tuple):
                if not any(row.get(c) is None for c in column):
                    return False
            elif not test(row.get(column)):
                return False
        return True


# --------------------------------------------------------------------------- corpus-backed checks

class CorpusCatalogTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        chunks = load_chunks()
        cls.payloads = [c for c in chunks if c["source_type"] == "legal_text"]
        cls.catalog = build_catalog(cls.payloads)

    def test_bltths_chapter_list_comes_from_the_corpus(self):
        numbers = [c.number for c in self.catalog.chapters]
        corpus_numbers = {p["chuong_number"] for p in self.payloads if p["source_document"] == BLTTHS_DOCUMENT}
        self.assertEqual(set(numbers), corpus_numbers)
        self.assertEqual(len(numbers), len(corpus_numbers))
        self.assertNotIn("XXVIII", numbers)           # absent from the corpus (repealed chương)
        self.assertEqual(numbers[0], "I")
        self.assertEqual(numbers[-1], "XXXVI")
        dieu_ranges = [(int(c.dieu_from), int(re.match(r"\d+", c.dieu_to).group())) for c in self.catalog.chapters]
        self.assertEqual(dieu_ranges, sorted(dieu_ranges))

    def test_every_title_is_upper_case_heading_text_from_the_corpus(self):
        raw = {}
        for p in self.payloads:
            if p["source_document"] in (BLTTHS_DOCUMENT, BLHS_DOCUMENT):
                raw.setdefault((p["source_document"], p["chuong_number"]), p["chuong_title"])
        for (document, number), title in raw.items():
            cleaned = clean_chuong_title(title)
            self.assertTrue(cleaned)
            self.assertEqual(cleaned, cleaned.upper())
            # Every word of the cleaned title is a word of the corpus heading, in the same order.
            words = iter(title.split())
            self.assertTrue(all(any(w == x for x in words) for w in cleaned.split()), (document, number))
            if not re.search(r"\d{2,}\s+\S*[a-zà-ỹ]", title):     # no footnote glued in
                self.assertEqual(cleaned, " ".join(title.split()), (document, number))
        by_number = {c.number: c.title for c in self.catalog.chapters}
        self.assertEqual(by_number["XVIII"], "NHỮNG QUY ĐỊNH CHUNG")
        self.assertEqual(by_number["XXXI"], "THỦ TỤC RÚT GỌN")
        self.assertEqual(by_number["XXIX"], "THỦ TỤC TỐ TỤNG TRUY CỨU TRÁCH NHIỆM HÌNH SỰ PHÁP NHÂN")
        self.assertEqual(by_number["XXXIV"],
                         "BẢO VỆ NGƯỜI TỐ GIÁC TỘI PHẠM, NGƯỜI LÀM CHỨNG, BỊ HẠI VÀ NGƯỜI THAM GIA TỐ TỤNG KHÁC")
        self.assertEqual(clean_chuong_title(raw[(BLHS_DOCUMENT, "XII")]),
                         "NHỮNG QUY ĐỊNH ĐỐI VỚI NGƯỜI DƯỚI 18 TUỔI PHẠM TỘI")

    def test_every_article_maps_to_its_corpus_chapter_and_title(self):
        for p in self.payloads:
            if p["source_document"] != BLTTHS_DOCUMENT:
                continue
            info = self.catalog.articles[(BLTTHS_DOCUMENT, p["dieu_number"])]
            self.assertEqual(info.chapter, p["chuong_number"])
            self.assertEqual(info.dieu_title, p["dieu_title"])

    def test_cited_articles_against_the_real_corpus(self):
        text = ("Tạm giữ theo Điều 117 BLTTHS, thời hạn ở Điều 118. Trộm cắp: Điều 173 Bộ luật Hình sự "
                "(xem lại Điều 173). Điều 999 và Điều 420 BLTTHS. Điều 13 Thông tư liên tịch 02/2017.")
        pairs = [(c["document"], c["dieu_number"]) for c in cited_articles(text, self.catalog)]
        # Bare 118 -> BLTTHS by default; the bare "Điều 173" takes BLHS from the same note; 999 does
        # not exist; 420 BLTTHS is absent from the corpus (chương XXVIII); the Thông tư is not listed.
        self.assertEqual(pairs, [("BLTTHS", "117"), ("BLTTHS", "118"), ("BLHS", "173")])
        titles = {(c["document"], c["dieu_number"]): c["dieu_title"] for c in cited_articles(text, self.catalog)}
        corpus_titles = {(p["source_document"], p["dieu_number"]): p["dieu_title"] for p in self.payloads}
        self.assertEqual(titles[("BLTTHS", "117")], corpus_titles[(BLTTHS_DOCUMENT, "117")])
        self.assertEqual(titles[("BLHS", "173")], corpus_titles[(BLHS_DOCUMENT, "173")])


# --------------------------------------------------------------------------- pure logic

class PureLogicTest(unittest.TestCase):
    def test_cited_articles_by_pair(self):
        cited = cited_articles("Điều 173 BLTTHS khác Điều 173 BLHS. Điều 13 là nguyên tắc. Còn Điều 13 Thông tư "
                               "02/2017 thì khác. Xem điều 117",
                               FIXTURE)
        self.assertEqual([(c["document"], c["dieu_number"], c["chapter"]) for c in cited],
                         [("BLTTHS", "173", "X"), ("BLHS", "173", None), ("BLTTHS", "13", "II"),
                          ("BLTTHS", "117", "VII")])
        self.assertEqual(cited[0]["dieu_title"], "Thời hạn tạm giam để điều tra")
        self.assertEqual(cited[1]["law_version"], BLHS_VERSION)

    def test_no_made_up_article(self):
        self.assertEqual(cited_articles("Điều 999 BLTTHS, Điều 5000 BLHS, Điều 117 Luật Tổ chức TAND", FIXTURE), [])

    def test_chapter_suggestion(self):
        self.assertEqual(suggest_chapter(cited_articles("Điều 13, Điều 117 và Điều 118", FIXTURE)), "VII")
        self.assertEqual(suggest_chapter(cited_articles("Điều 13 rồi Điều 117", FIXTURE)), "II")   # tie: first
        self.assertIsNone(suggest_chapter(cited_articles("Điều 173 BLHS", FIXTURE)))           # BLHS only
        self.assertIsNone(suggest_chapter(None))

    def test_chapter_validation(self):
        self.assertTrue(is_valid_chapter("VII", FIXTURE))
        self.assertFalse(is_valid_chapter("XXVIII", FIXTURE))
        self.assertTrue(is_valid_chapter("XXVIII", None))     # catalog unavailable: format only
        self.assertFalse(is_valid_chapter("abc", None))

    def test_search_folding(self):
        self.assertEqual(normalize_search_text("Tạm GIỮ (Điều 117)"), "tam giu dieu 117")
        self.assertEqual(normalize_search_text("Đình chỉ, ĐƯƠNG SỰ"), "dinh chi duong su")
        # NFD input folds the same as NFC.
        import unicodedata
        self.assertEqual(normalize_search_text(unicodedata.normalize("NFD", "tạm giữ")), "tam giu")


# --------------------------------------------------------------------------- routes

USER_A, USER_B = "user-a", "user-b"


class RouteCase(unittest.TestCase):
    migrated = True
    pin_migrated: bool | None = None

    def setUp(self):
        self.db = FakeSupabase(migrated=self.migrated, pin_migrated=self.pin_migrated)
        self.user = USER_A
        app.dependency_overrides[require_supabase_user] = lambda: AuthUser(user_id=self.user, email=None, claims={})
        app.dependency_overrides[get_settings] = lambda: SimpleNamespace(
            gemini_chat_model="fake", resolved_complex_chat_model="fake", qdrant_collection="c")
        self.addCleanup(app.dependency_overrides.clear)
        app.state.qdrant_client = None
        app.state.supabase_client = self.db
        limiter.enabled = False
        self.addCleanup(setattr, limiter, "enabled", True)
        catalog_cache.set_for_tests(FIXTURE)
        self.addCleanup(catalog_cache.set_for_tests, None)
        self.client = TestClient(app)
        self.saved_turns = []

        def exact(client, collection, dieu, document):
            return CORPUS.get((document, dieu), [])

        for target, attr, value in [
            (rag_service, "_retrieve_legal_exact", exact),
            (rag_service, "_build_suggested_followups", lambda *a, **k: []),
            (rag_service, "_retrieve_repealed_dieu", lambda *a, **k: None),
            (notes_api, "get_recent_turns", lambda *a, **k: []),
            (notes_api, "log_chat_query", lambda *a, **k: self.saved_turns.append(a) or True),
        ]:
            patcher = mock.patch.object(target, attr, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def as_user(self, user):
        self.user = user

    def create(self, content, **fields):
        response = self.client.post("/api/notes", json={"content": content, **fields})
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()

    def ask(self, model: FakeModel, body: dict, retrieved=None):
        async def fake_retrieve(*_a, **_k):
            return retrieved or retrieval((BLTTHS_DOCUMENT, "13"))

        with mock.patch.object(rag_service, "stream_generate_answer", model.stream), \
                mock.patch.object(notes_ask_service, "retrieve_context", fake_retrieve):
            return self.client.post("/api/notes/ask", json=body)

    @staticmethod
    def answer_of(response) -> str:
        deltas = [json.loads(line[6:])["delta"] for line in response.text.splitlines()
                  if line.startswith("data: ") and '"delta"' in line]
        return "".join(deltas)


class NotesRoutesTest(RouteCase):
    def test_create_stores_chapter_cited_articles_and_suggestion(self):
        note = self.create("Tạm giữ: Điều 117, thời hạn Điều 118; nguyên tắc Điều 13. Điều 999 BLTTHS.",
                           title="Biện pháp ngăn chặn", chapter="VII")
        self.assertEqual(note["chapter"], "VII")
        self.assertEqual([(c["document"], c["dieu_number"]) for c in note["cited_articles"]],
                         [("BLTTHS", "117"), ("BLTTHS", "118"), ("BLTTHS", "13")])
        self.assertEqual(note["suggested_chapter"], "VII")
        stored = self.db.rows["user_notes"][0]
        self.assertEqual(stored["search_text"], normalize_search_text(
            "Biện pháp ngăn chặn " + "Tạm giữ: Điều 117, thời hạn Điều 118; nguyên tắc Điều 13. Điều 999 BLTTHS."))

    def test_invalid_chapter_is_refused(self):
        response = self.client.post("/api/notes", json={"content": "x", "chapter": "XXVIII"})
        self.assertEqual(response.status_code, 422)
        self.assertEqual(response.json()["error"]["code"], "invalid_chapter")

    def test_put_without_chapter_keeps_it_and_null_clears_it(self):
        note = self.create("Điều 117", chapter="VII")
        response = self.client.put(f"/api/notes/{note['id']}", json={"content": "Điều 13 sửa lại"})
        self.assertEqual(response.json()["chapter"], "VII")
        self.assertEqual([c["dieu_number"] for c in response.json()["cited_articles"]], ["13"])
        response = self.client.put(f"/api/notes/{note['id']}", json={"content": "x", "chapter": None})
        self.assertIsNone(response.json()["chapter"])

    def test_detail_route(self):
        note = self.create("Điều 173 BLHS")
        response = self.client.get(f"/api/notes/{note['id']}")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["cited_articles"][0]["dieu_title"], "Tội trộm cắp tài sản")

    def test_search_ignores_diacritics_and_case(self):
        self.create("Tạm giữ người bị bắt trong trường hợp khẩn cấp", title="Chương VII")
        self.create("Tạm giam bị can", tag="ôn thi")
        self.create("Suy đoán vô tội")
        for q, expected in [("tam giu", 1), ("TẠM GIỮ", 1), ("Tam", 2), ("on thi", 1), ("giu khan", 1),
                            ("tam giu vo toi", 0), ("chuong vii", 1), ("%", 3)]:
            response = self.client.get("/api/notes", params={"q": q})
            self.assertEqual(response.status_code, 200)
            self.assertEqual(len(response.json()["notes"]), expected, q)

    def test_chapter_filter_and_pagination(self):
        self.create("a", chapter="VII")
        self.create("b", chapter="VII")
        self.create("c")
        self.assertEqual(len(self.client.get("/api/notes", params={"chapter": "VII"}).json()["notes"]), 2)
        self.assertEqual([n["content"] for n in self.client.get("/api/notes", params={"chapter": "none"}).json()["notes"]],
                         ["c"])
        page = self.client.get("/api/notes", params={"limit": 2}).json()
        self.assertEqual(([n["content"] for n in page["notes"]], page["has_more"], page["next_offset"]),
                         (["c", "b"], True, 2))
        page = self.client.get("/api/notes", params={"limit": 2, "offset": 2}).json()
        self.assertEqual(([n["content"] for n in page["notes"]], page["has_more"], page["next_offset"]),
                         (["a"], False, None))
        legacy = self.client.get("/api/notes").json()
        self.assertEqual((len(legacy["notes"]), legacy["has_more"]), (3, False))
        self.assertEqual(self.client.get("/api/notes", params={"limit": 101}).status_code, 422)

    def test_rows_saved_before_the_migration_are_backfilled(self):
        self.db.rows["user_notes"].append({
            "id": str(uuid.uuid4()), "user_id": USER_A, "title": None, "content": "Thời hạn tạm giữ: Điều 118",
            "tag": None, "created_at": "2026-01-01T00:00:00+00:00", "updated_at": "2026-01-01T00:00:00+00:00",
            "chapter": None, "search_text": None, "cited_articles": None,
            "is_pinned": False, "pinned_at": None})
        notes = self.client.get("/api/notes", params={"q": "tam giu"}).json()["notes"]
        self.assertEqual(len(notes), 1)
        self.assertEqual(notes[0]["cited_articles"][0]["dieu_number"], "118")
        self.assertEqual(notes[0]["suggested_chapter"], "VII")
        self.assertEqual(notes[0]["updated_at"], "2026-01-01T00:00:00+00:00")

    def test_config_and_analyze(self):
        config = self.client.get("/api/notes/config").json()
        self.assertEqual([c["number"] for c in config["chapters"]], ["II", "VII", "X"])
        self.assertEqual(config["chapters"][1], {"number": "VII", "title": CH_VII, "dieu_from": "109",
                                                 "dieu_to": "118", "dieu_count": 3})
        self.assertEqual(config["features"], {"chapters": True, "note_fields": True, "ai_history": True, "note_quiz": False, "note_check": False})
        self.assertEqual(config["limits"]["note_ask_max_chars"], 3000)
        analyzed = self.client.post("/api/notes/analyze", json={"content": "Điều 117 và Điều 118, Điều 13"}).json()
        self.assertEqual(analyzed["suggested_chapter"], "VII")
        self.assertEqual(len(analyzed["cited_articles"]), 3)

    def test_catalog_unavailable_degrades(self):
        catalog_cache.set_for_tests(None)
        with mock.patch.object(catalog_cache, "get", side_effect=__import__(
                "app.services.notes_catalog", fromlist=["CatalogUnavailable"]).CatalogUnavailable()):
            config = self.client.get("/api/notes/config").json()
            self.assertEqual((config["chapters"], config["features"]["chapters"]), ([], False))
            note = self.create("Điều 117", chapter="VII")
            self.assertIsNone(note["cited_articles"])
            self.assertIsNone(self.db.rows["user_notes"][0]["cited_articles"])
            self.assertIsNotNone(self.db.rows["user_notes"][0]["search_text"])
        # Back up: the next list fills cited_articles in.
        catalog_cache.set_for_tests(FIXTURE)
        notes = self.client.get("/api/notes").json()["notes"]
        self.assertEqual(notes[0]["cited_articles"][0]["dieu_number"], "117")


class OwnershipTest(RouteCase):
    def test_other_users_notes_and_history_are_invisible(self):
        note = self.create("Tạm giữ Điều 117", chapter="VII")
        self.ask(FakeModel("Đoạn bạn chọn khớp với Điều 13 BLTTHS."),
                 {"question": "Đúng không?", "passage": "Tạm giữ", "note_id": note["id"]})
        history = self.client.get(f"/api/notes/{note['id']}/ai-history").json()["items"]
        self.assertEqual(len(history), 1)

        self.as_user(USER_B)
        self.assertEqual(self.client.get("/api/notes").json()["notes"], [])
        self.assertEqual(self.client.get("/api/notes", params={"q": "tam giu"}).json()["notes"], [])
        self.assertEqual(self.client.get("/api/notes", params={"chapter": "VII"}).json()["notes"], [])
        self.assertEqual(self.client.get(f"/api/notes/{note['id']}").status_code, 404)
        self.assertEqual(self.client.put(f"/api/notes/{note['id']}", json={"content": "x"}).status_code, 404)
        self.assertEqual(self.client.get(f"/api/notes/{note['id']}/ai-history").status_code, 404)
        self.assertEqual(self.client.delete(f"/api/notes/{note['id']}/ai-history/{history[0]['id']}").status_code, 404)
        model = FakeModel("không được gọi")
        self.assertEqual(self.ask(model, {"question": "q", "scope": "note", "note_id": note["id"]}).status_code, 404)
        self.assertEqual(self.ask(model, {"question": "q", "passage": "p", "note_id": note["id"]}).status_code, 404)
        self.assertEqual(model.calls, [])
        self.assertEqual(self.client.delete(f"/api/notes/{note['id']}").status_code, 404)

        self.as_user(USER_A)
        self.assertEqual(len(self.client.get(f"/api/notes/{note['id']}/ai-history").json()["items"]), 1)


class AiHistoryTest(RouteCase):
    def test_history_is_saved_listed_deleted_and_goes_with_the_note(self):
        note = self.create("Điều 117 BLTTHS: tạm giữ")
        response = self.ask(FakeModel("Đoạn bạn chọn khớp với Điều 13 BLTTHS."),
                            {"question": "Đoạn này đúng không?", "passage": "tạm giữ", "note_id": note["id"]})
        self.assertEqual(response.status_code, 200)
        self.ask(FakeModel("Ghi chú khớp với Điều 13 Bộ luật Tố tụng hình sự."),
                 {"question": "Cả ghi chú đúng không?", "scope": "note", "note_id": note["id"]})
        items = self.client.get(f"/api/notes/{note['id']}/ai-history").json()
        self.assertTrue(items["available"])
        self.assertEqual([i["scope"] for i in items["items"]], ["note", "selection"])
        self.assertEqual(items["items"][1]["question"], "Đoạn này đúng không?")
        self.assertEqual(items["items"][1]["answer"], "Đoạn bạn chọn khớp với Điều 13 BLTTHS.")
        self.assertEqual(items["items"][1]["citations"][0]["dieu_number"], "13")
        # The passage is never stored.
        self.assertNotIn("tạm giữ", json.dumps(self.db.rows["user_note_ai_history"], ensure_ascii=False))

        first = items["items"][0]["id"]
        self.assertEqual(self.client.delete(f"/api/notes/{note['id']}/ai-history/{first}").status_code, 204)
        self.assertEqual(self.client.delete(f"/api/notes/{note['id']}/ai-history/{first}").status_code, 404)
        self.assertEqual(len(self.client.get(f"/api/notes/{note['id']}/ai-history").json()["items"]), 1)

        self.assertEqual(self.client.delete(f"/api/notes/{note['id']}").status_code, 204)
        self.assertEqual(self.db.rows["user_note_ai_history"], [])

    def test_ask_without_note_id_saves_no_history(self):
        self.create("Điều 117")
        self.ask(FakeModel("Đoạn bạn chọn khớp với Điều 13 BLTTHS."), {"question": "q", "passage": "p"})
        self.assertEqual(self.db.rows["user_note_ai_history"], [])
        self.assertEqual(len(self.saved_turns), 1)


class WholeNoteAskTest(RouteCase):
    def test_whole_note_goes_through_rule9_and_history_keeps_the_guarded_answer(self):
        note = self.create("Theo Điều 13 Bộ luật Hình sự, người bị buộc tội được coi là không có tội.")
        model = FakeModel("Điều 999 BLTTHS.", "Điều 998 BLTTHS.")
        response = self.ask(model, {"question": "Đối chiếu ghi chú với luật", "scope": "note", "note_id": note["id"]})
        self.assertEqual(response.status_code, 200)
        # The whole note is the passage; its wrong-code citation is masked before the prompt.
        self.assertIn("người bị buộc tội được coi là không có tội", model.calls[0][1])
        self.assertNotIn("Điều 13 Bộ luật Hình sự", model.calls[0][1])
        self.assertIn(rag_service.UNVERIFIED_PASSAGE_DIEU_PLACEHOLDER, model.calls[0][1])
        self.assertEqual(len(model.calls), 2)                 # one regeneration, then the fallback
        self.assertEqual(self.answer_of(response), RULE9_VIOLATION_FALLBACK_ANSWER)
        stored = self.db.rows["user_note_ai_history"][0]
        self.assertEqual((stored["scope"], stored["answer"], stored["is_fallback"]),
                         ("note", RULE9_VIOLATION_FALLBACK_ANSWER, True))

    def test_whole_note_rescued_by_supplement(self):
        note = self.create("Ghi chú về suy đoán vô tội.", title="Nguyên tắc")
        model = FakeModel("Ghi chú khớp, xem Điều 298 BLTTHS.", "Ghi chú khớp, xem Điều 298 Bộ luật Tố tụng hình sự.")
        response = self.ask(model, {"question": "Đúng không?", "scope": "note", "note_id": note["id"]})
        self.assertEqual(self.answer_of(response), "Ghi chú khớp, xem Điều 298 Bộ luật Tố tụng hình sự.")
        self.assertIn("Nguyên tắc", model.calls[0][1])        # the title is part of what is checked
        self.assertEqual(self.db.rows["user_note_ai_history"][0]["citations"][0]["dieu_number"], "298")

    def test_note_too_long(self):
        note = self.create("x" * 3001)
        model = FakeModel()
        response = self.ask(model, {"question": "q", "scope": "note", "note_id": note["id"]})
        self.assertEqual(response.status_code, 422)
        self.assertEqual(response.json()["error"]["code"], "note_too_long")
        self.assertEqual(model.calls, [])

    def test_request_shape(self):
        note = self.create("x")
        for body in ({"question": "q", "scope": "note"},
                     {"question": "q", "scope": "note", "note_id": note["id"], "passage": "p"},
                     {"question": "q"},
                     {"question": "q", "passage": "p", "scope": "other"}):
            self.assertEqual(self.ask(FakeModel(), body).status_code, 422, body)

    def test_note_content_never_logged(self):
        marker = "NMARK4b7e"
        note = self.create(f"Ghi chú {marker} về Điều 412 BLTTHS.")
        capture = CaptureAll()
        root = logging.getLogger()
        old = root.level
        root.setLevel(logging.DEBUG)
        root.addHandler(capture)
        try:
            self.ask(FakeModel(f"{marker} Điều 298 BLTTHS.", f"{marker} Điều 999 BLTTHS."),
                     {"question": f"Hỏi {marker}", "scope": "note", "note_id": note["id"]})
            self.client.get("/api/notes", params={"q": marker})
        finally:
            root.removeHandler(capture)
            root.setLevel(old)
        self.assertTrue(capture.texts)
        self.assertFalse([t for t in capture.texts if marker in t])


class BeforeMigrationTest(RouteCase):
    migrated = False

    def test_everything_still_works_without_0015(self):
        note = self.create("Tạm giữ: Điều 117", chapter="VII")
        self.assertIsNone(note["chapter"])
        self.assertIsNone(note["cited_articles"])
        self.assertNotIn("search_text", self.db.rows["user_notes"][0])
        self.create("Suy đoán vô tội")
        self.assertEqual(len(self.client.get("/api/notes").json()["notes"]), 2)
        self.assertEqual(len(self.client.get("/api/notes", params={"q": "tam giu"}).json()["notes"]), 1)
        self.assertEqual(self.client.get("/api/notes", params={"chapter": "VII"}).json()["notes"], [])
        self.assertEqual(len(self.client.get("/api/notes", params={"chapter": "none"}).json()["notes"]), 2)
        self.assertEqual(self.client.put(f"/api/notes/{note['id']}", json={"content": "y", "chapter": "VII"}).status_code,
                         200)
        self.assertEqual(self.client.get(f"/api/notes/{note['id']}").status_code, 200)
        config = self.client.get("/api/notes/config").json()
        self.assertEqual(config["features"], {"chapters": True, "note_fields": False, "ai_history": False, "note_quiz": False, "note_check": False})
        self.assertEqual(self.client.get(f"/api/notes/{note['id']}/ai-history").json(),
                         {"items": [], "available": False})
        response = self.ask(FakeModel("Đoạn bạn chọn khớp với Điều 13 BLTTHS."),
                            {"question": "q", "scope": "note", "note_id": note["id"]})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.answer_of(response), "Đoạn bạn chọn khớp với Điều 13 BLTTHS.")
        self.assertEqual(self.client.delete(f"/api/notes/{note['id']}/ai-history/{uuid.uuid4()}").status_code, 404)
        self.assertEqual(self.client.delete(f"/api/notes/{note['id']}").status_code, 204)


class NotesAskScopeWordingTest(RouteCase):
    def test_scope_note_vs_selection_prompt_and_echo_fallback(self):
        long_text = "Theo Điều 13 Bộ luật Tố tụng hình sự, người bị buộc tội được coi là không có tội. " * 4
        note = self.create(long_text, title="Nguyên tắc suy đoán vô tội")

        # scope="note" uses "ghi chú của bạn" in system/user prompts and note echo fallback.
        note_model = FakeModel(long_text)
        note_resp = self.ask(note_model, {"question": "Đúng không?", "scope": "note", "note_id": note["id"]})
        self.assertEqual(note_resp.status_code, 200)
        sys_note, usr_note = note_model.calls[0]
        self.assertIn("ghi chú của bạn", sys_note)
        self.assertNotIn("đoạn bạn chọn", sys_note.casefold())
        self.assertIn(NOTE_BLOCK_START, usr_note)
        self.assertNotIn(PASSAGE_BLOCK_START, usr_note)
        self.assertEqual(self.answer_of(note_resp), NOTE_ECHO_FALLBACK_ANSWER)

        # scope="selection" keeps "đoạn bạn chọn" and passage echo fallback.
        sel_model = FakeModel(long_text)
        sel_resp = self.ask(sel_model, {"question": "Đúng không?", "passage": long_text, "note_id": note["id"]})
        self.assertEqual(sel_resp.status_code, 200)
        sys_sel, usr_sel = sel_model.calls[0]
        self.assertIn("đoạn bạn chọn", sys_sel)
        self.assertIn(PASSAGE_BLOCK_START, usr_sel)
        self.assertNotIn(NOTE_BLOCK_START, usr_sel)
        self.assertEqual(self.answer_of(sel_resp), PASSAGE_ECHO_FALLBACK_ANSWER)


class NotesHistoryPruneTest(RouteCase):
    def test_save_ask_prunes_oldest_past_50_per_note_only(self):
        note_a = self.create("Ghi chú A về Điều 13")
        note_b = self.create("Ghi chú B về Điều 13")
        ans = rag_service.RagAnswer(answer="Khớp Điều 13 BLTTHS.", citations=[], related_articles=[],
                                    suggested_followups=[], is_fallback=False, retrieved_chunks=[],
                                    used_academic_reference=False)
        # Seed 1 item on note_b to confirm pruning never touches another note.
        notes_history_service.save_ask(self.db, USER_A, uuid.UUID(note_b["id"]), "selection", "Q-B", ans, uuid.uuid4())
        for i in range(55):
            ok = notes_history_service.save_ask(
                self.db, USER_A, uuid.UUID(note_a["id"]), "note", f"Q-{i}", ans, uuid.uuid4()
            )
            self.assertTrue(ok)
        rows_a = [r for r in self.db.rows["user_note_ai_history"] if r["note_id"] == note_a["id"]]
        rows_b = [r for r in self.db.rows["user_note_ai_history"] if r["note_id"] == note_b["id"]]
        self.assertEqual(len(rows_a), 50)
        self.assertEqual(len(rows_b), 1)
        kept = {r["question"] for r in rows_a}
        self.assertEqual(kept, {f"Q-{i}" for i in range(5, 55)})

    def test_prune_failure_is_fail_open(self):
        note = self.create("Ghi chú Điều 13")
        ans = rag_service.RagAnswer(answer="Khớp.", citations=[], related_articles=[], suggested_followups=[],
                                    is_fallback=False, retrieved_chunks=[], used_academic_reference=False)
        with mock.patch.object(notes_history_service, "_prune_excess_history",
                               wraps=notes_history_service._prune_excess_history):
            orig_table = self.db.table

            def flaky_table(name):
                query = orig_table(name)
                orig_select = query.select

                def failing_select(cols):
                    if name == notes_history_service.HISTORY_TABLE and cols == "id":
                        raise RuntimeError("transient prune error")
                    return orig_select(cols)

                query.select = failing_select
                return query

            with mock.patch.object(self.db, "table", side_effect=flaky_table):
                ok = notes_history_service.save_ask(
                    self.db, USER_A, uuid.UUID(note["id"]), "note", "Q-fail-open", ans, uuid.uuid4()
                )
        self.assertTrue(ok)
        self.assertEqual(len(self.db.rows["user_note_ai_history"]), 1)


class NotesPinAndSortTest(RouteCase):
    def test_pin_unpin_and_sort_modes(self):
        n_c = self.create("Nội dung C", title="C - Tạm giữ")
        n_a = self.create("Nội dung A", title="A - Khởi tố")
        n_b = self.create("Nội dung B", title="B - Bị can")
        # Update n_c so its updated_at is newest while its created_at remains oldest.
        updated_c = self.client.put(f"/api/notes/{n_c['id']}", json={"title": "C - Tạm giữ", "content": "C sửa"}).json()
        self.assertFalse(updated_c["is_pinned"])
        self.assertIsNone(updated_c["pinned_at"])

        # Default sort = updated_at desc.
        self.assertEqual([n["id"] for n in self.client.get("/api/notes").json()["notes"]],
                         [n_c["id"], n_b["id"], n_a["id"]])
        # sort=created_at desc.
        self.assertEqual([n["id"] for n in self.client.get("/api/notes", params={"sort": "created_at"}).json()["notes"]],
                         [n_b["id"], n_a["id"], n_c["id"]])
        # sort=title asc.
        self.assertEqual([n["id"] for n in self.client.get("/api/notes", params={"sort": "title"}).json()["notes"]],
                         [n_a["id"], n_b["id"], n_c["id"]])
        # Invalid sort -> 422.
        self.assertEqual(self.client.get("/api/notes", params={"sort": "bad_sort"}).status_code, 422)

        # Pin n_a then n_b: pinned notes come first by pinned_at desc regardless of `sort`, and updated_at stays put.
        orig_updated_a = n_a["updated_at"]
        pin_a = self.client.patch(f"/api/notes/{n_a['id']}", json={"is_pinned": True})
        self.assertEqual(pin_a.status_code, 200)
        self.assertTrue(pin_a.json()["is_pinned"])
        self.assertIsNotNone(pin_a.json()["pinned_at"])
        self.assertEqual(pin_a.json()["updated_at"], orig_updated_a)

        # Advance clock slightly by creating/reading or directly patching n_b next (now() is real UTC, ensure distinct).
        pin_b = self.client.patch(f"/api/notes/{n_b['id']}", json={"is_pinned": True})
        self.assertEqual(pin_b.status_code, 200)
        # Ensure deterministic ordering by pinned_at even if both calls land within the same microsecond.
        for row in self.db.rows["user_notes"]:
            if row["id"] == n_a["id"]:
                row["pinned_at"] = "2026-12-22T10:00:00+00:00"
            elif row["id"] == n_b["id"]:
                row["pinned_at"] = "2026-12-22T11:00:00+00:00"

        for sort_mode in ("updated_at", "created_at", "title"):
            ids = [n["id"] for n in self.client.get("/api/notes", params={"sort": sort_mode}).json()["notes"]]
            self.assertEqual(ids, [n_b["id"], n_a["id"], n_c["id"]], sort_mode)

        # Unpin n_b -> pinned_at becomes null, drops behind pinned n_a.
        unpin_b = self.client.patch(f"/api/notes/{n_b['id']}", json={"is_pinned": False})
        self.assertEqual(unpin_b.status_code, 200)
        self.assertFalse(unpin_b.json()["is_pinned"])
        self.assertIsNone(unpin_b.json()["pinned_at"])
        self.assertEqual([n["id"] for n in self.client.get("/api/notes", params={"sort": "title"}).json()["notes"]],
                         [n_a["id"], n_b["id"], n_c["id"]])

        # Combined PATCH with title/content/chapter + is_pinned.
        combo = self.client.patch(
            f"/api/notes/{n_c['id']}",
            json={"title": "C - Mới", "content": "Điều 117 BLTTHS", "chapter": "VII", "is_pinned": True},
        )
        self.assertEqual(combo.status_code, 200)
        self.assertTrue(combo.json()["is_pinned"])
        self.assertEqual(combo.json()["chapter"], "VII")
        self.assertEqual([c["dieu_number"] for c in combo.json()["cited_articles"]], ["117"])

        # Validation & ownership on PATCH.
        self.assertEqual(self.client.patch(f"/api/notes/{n_a['id']}", json={}).status_code, 422)
        self.assertEqual(self.client.patch(f"/api/notes/{n_a['id']}", json={"is_pinned": None}).status_code, 422)
        self.assertEqual(self.client.patch(f"/api/notes/{n_a['id']}", json={"content": None}).status_code, 422)
        self.as_user(USER_B)
        self.assertEqual(self.client.patch(f"/api/notes/{n_a['id']}", json={"is_pinned": False}).status_code, 404)


class BeforePinMigrationTest(RouteCase):
    migrated = True
    pin_migrated = False

    def test_v2_works_before_0018_and_pin_returns_503(self):
        n_b = self.create("Nội dung B", title="B - Tạm giam", chapter="VII")
        n_a = self.create("Nội dung A", title="A - Tạm giữ", chapter="VII")
        self.assertFalse(n_a["is_pinned"])
        self.assertIsNone(n_a["pinned_at"])

        # GET list with sort modes + GET detail + normal PATCH without is_pinned all return 200.
        self.assertEqual([n["id"] for n in self.client.get("/api/notes", params={"sort": "title"}).json()["notes"]],
                         [n_a["id"], n_b["id"]])
        detail = self.client.get(f"/api/notes/{n_a['id']}")
        self.assertEqual(detail.status_code, 200)
        self.assertFalse(detail.json()["is_pinned"])
        normal_patch = self.client.patch(f"/api/notes/{n_a['id']}", json={"title": "A - Đã sửa"})
        self.assertEqual(normal_patch.status_code, 200)
        self.assertEqual(normal_patch.json()["title"], "A - Đã sửa")

        # Toggling is_pinned before 0018 returns clean 503 notes_pin_unavailable.
        pin_resp = self.client.patch(f"/api/notes/{n_a['id']}", json={"is_pinned": True})
        self.assertEqual(pin_resp.status_code, 503)
        self.assertEqual(pin_resp.json()["error"]["code"], "notes_pin_unavailable")

        # Another user's note still returns 404 (not 503) to preserve ownership privacy.
        self.as_user(USER_B)
        self.assertEqual(self.client.patch(f"/api/notes/{n_a['id']}", json={"is_pinned": True}).status_code, 404)


if __name__ == "__main__":
    unittest.main()
