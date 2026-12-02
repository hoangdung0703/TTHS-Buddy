"""Logs never hold a student's text (docs/rule9-stream/THIET-KE.md, Q6).

Dynamic: POST /api/chat/query and POST /api/notes/ask run end to end (fake model, retrieval,
corpus and Supabase) through a rule 9 regeneration, a fallback and a mid-stream failure whose
exception message quotes the question; every captured log record (message and traceback) must be
free of the marker strings planted in the question, the passage and the model's answer. The query
understanding fallback that used to log the question with %r is covered too.

Static: no logging call anywhere in app/ passes a variable that holds user or model text
(question, answer, passage, text, ...) except through len()."""
from __future__ import annotations

import ast
import json
import logging
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

try:
    from fastapi.testclient import TestClient

    from app.api import chat as chat_api
    from app.api import notes as notes_api
    from app.core.config import get_settings
    from app.core.rate_limit import limiter
    from app.core.security import require_supabase_user
    from app.main import app
except Exception as error:  # no .env in a fresh clone: app.main cannot build its settings
    raise unittest.SkipTest(f"app not importable here: {type(error).__name__}")

from app.models.auth import AuthUser
from app.services import notes_ask_service, query_understanding_service, rag_service
from app.services.query_understanding_service import QueryUnderstandingResult
from tests.test_rag_rule9_flow import CORPUS, FakeModel, retrieval
from app.services.trial_config import BLTTHS_DOCUMENT

Q_MARK = "QMARK7f3a"
P_MARK = "PMARK91c2"
A_MARK = "AMARK5d0e"
MARKERS = (Q_MARK, P_MARK, A_MARK)
APP_DIR = Path(__file__).resolve().parents[1] / "app"


class CaptureAll(logging.Handler):
    def __init__(self):
        super().__init__(level=logging.DEBUG)
        self.texts: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        text = record.getMessage()
        if record.exc_info:
            text += logging.Formatter().formatException(record.exc_info)
        if record.exc_text:
            text += record.exc_text
        self.texts.append(text)


class RouteLogsTest(unittest.TestCase):
    def setUp(self):
        self.capture = CaptureAll()
        root = logging.getLogger()
        self.old_level = root.level
        root.setLevel(logging.DEBUG)
        root.addHandler(self.capture)
        self.addCleanup(root.removeHandler, self.capture)
        self.addCleanup(root.setLevel, self.old_level)

        app.dependency_overrides[require_supabase_user] = lambda: AuthUser(user_id="u-1", email=None, claims={})
        app.dependency_overrides[get_settings] = lambda: SimpleNamespace(
            gemini_chat_model="fake", resolved_complex_chat_model="fake", qdrant_collection="c")
        self.addCleanup(app.dependency_overrides.clear)
        app.state.qdrant_client = None
        app.state.supabase_client = object()
        limiter.enabled = False
        self.addCleanup(setattr, limiter, "enabled", True)
        self.client = TestClient(app)

        def exact(client, collection, dieu, document):
            return CORPUS.get((document, dieu), [])

        for target, attr, value in [
            (rag_service, "_retrieve_legal_exact", exact),
            (rag_service, "_build_suggested_followups", lambda *a, **k: []),
            (rag_service, "_retrieve_repealed_dieu", lambda *a, **k: None),
            (chat_api, "get_recent_turns", lambda *a, **k: []),
            (chat_api, "get_last_assistant_turn", lambda *a, **k: None),
            (chat_api, "log_chat_query", lambda *a, **k: True),
            (notes_api, "get_recent_turns", lambda *a, **k: []),
            (notes_api, "log_chat_query", lambda *a, **k: True),
        ]:
            patcher = mock.patch.object(target, attr, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def assert_no_markers(self):
        self.assertTrue(self.capture.texts, "nothing was logged - the capture is not wired")
        for text in self.capture.texts:
            for marker in MARKERS:
                self.assertNotIn(marker, text)

    def post_chat(self, model: FakeModel, retrieve=None):
        question = f"Hỏi về tạm giữ {Q_MARK} theo Điều 13?"
        rewrite = lambda q, *a, **k: QueryUnderstandingResult(rewritten_question=q, intent="legal_question")

        async def fake_retrieve(*_a, **_k):
            return retrieve() if callable(retrieve) else retrieval((BLTTHS_DOCUMENT, "13"))

        with mock.patch.object(chat_api, "rewrite_question", rewrite), \
                mock.patch.object(rag_service, "stream_generate_answer", model.stream), \
                mock.patch.object(rag_service, "retrieve_context", fake_retrieve):
            response = self.client.post("/api/chat/query", json={"question": question})
        self.assertEqual(response.status_code, 200)
        return response.text

    def test_chat_regeneration_and_fallback_log_no_text(self):
        self.post_chat(FakeModel(f"{A_MARK} Điều 298 BLTTHS ...", f"{A_MARK} Điều 13 BLTTHS ..."))
        self.post_chat(FakeModel(f"{A_MARK} Điều 999 BLTTHS ...", f"{A_MARK} Điều 998 BLTTHS ..."))
        self.assertTrue(any("Rule 9 (single)" in t for t in self.capture.texts))
        self.assert_no_markers()

    def test_chat_failure_whose_message_quotes_the_question_logs_no_text(self):
        def boom():
            raise RuntimeError(f"cannot handle {Q_MARK}")

        body = self.post_chat(FakeModel(), retrieve=boom)
        self.assertIn("event: error", body)
        self.assertTrue(any("RuntimeError" in t for t in self.capture.texts))
        self.assert_no_markers()

    def test_notes_regeneration_logs_no_text(self):
        model = FakeModel(f"{A_MARK} Điều 298 BLTTHS ...", f"{A_MARK} Điều 999 BLTTHS ...")

        async def fake_retrieve(*_a, **_k):
            return retrieval((BLTTHS_DOCUMENT, "13"))

        with mock.patch.object(rag_service, "stream_generate_answer", model.stream), \
                mock.patch.object(notes_ask_service, "retrieve_context", fake_retrieve):
            response = self.client.post("/api/notes/ask", json={
                "question": f"Đoạn này đúng không {Q_MARK}?", "passage": f"Theo Điều 412 BLTTHS {P_MARK} ..."})
        self.assertEqual(response.status_code, 200)
        self.assertTrue(any("Rule 9 (notes)" in t for t in self.capture.texts))
        self.assert_no_markers()

    def test_query_understanding_fallback_logs_lengths_only(self):
        malformed = json.dumps({"rewritten_question": "x" * 5000 + A_MARK, "intent": "legal_question"})
        with mock.patch.object(query_understanding_service, "generate_answer", lambda *a, **k: malformed):
            result = query_understanding_service.rewrite_question(f"Câu hỏi {Q_MARK}", [], SimpleNamespace())
        self.assertIn(Q_MARK, result.rewritten_question)
        self.assertTrue(any("original_chars=" in t for t in self.capture.texts))
        self.assert_no_markers()


# Names whose value is (or may be) a student's or the model's text. A logging call may pass them
# only inside len(...).
TEXT_NAMES = {"question", "rewritten", "rewritten_question", "answer", "answer_text", "passage", "masked_passage",
              "text", "body", "content", "utterance", "speech", "feedback", "scenario", "prompt", "user_prompt",
              "response_text", "note", "notes", "reply", "last_turn", "recent_turns"}
LOG_METHODS = {"debug", "info", "warning", "error", "exception", "critical", "log"}


class StaticLogArgumentsTest(unittest.TestCase):
    def test_no_logging_call_passes_text_variables(self):
        offenders = []
        for path in sorted(APP_DIR.rglob("*.py")):
            for node in ast.walk(ast.parse(path.read_text())):
                if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                        and node.func.attr in LOG_METHODS and isinstance(node.func.value, ast.Name)
                        and node.func.value.id in ("logger", "logging", "log")):
                    continue
                for arg in [*node.args[1:], *(k.value for k in node.keywords)]:
                    for name in self._bare_names(arg):
                        if name in TEXT_NAMES:
                            offenders.append(f"{path.relative_to(APP_DIR.parent)}:{node.lineno} {name}")
        self.assertEqual(offenders, [])

    @staticmethod
    def _bare_names(node: ast.AST) -> list[str]:
        """Names used in `node` outside a len(...) call."""
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "len":
            return []
        if isinstance(node, ast.Name):
            return [node.id]
        if isinstance(node, ast.Attribute):
            # `body.question` is text, `body.crime_key` is not: the attribute name decides.
            return [node.attr]
        names = []
        for child in ast.iter_child_nodes(node):
            names.extend(StaticLogArgumentsTest._bare_names(child))
        return names


if __name__ == "__main__":
    unittest.main()
