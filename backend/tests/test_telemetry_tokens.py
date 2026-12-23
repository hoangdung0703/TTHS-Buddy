"""Unit tests for token telemetry across gemini_client, request_telemetry, llm_usage_service,
all 3 product flows (Chat RAG, Vở ghi, Phiên tòa giả định), missing-migration resilience,
and evaluation/llm_usage_summary.py.

0 real Gemini calls; 0 real Supabase/Qdrant calls.
"""
from __future__ import annotations

import asyncio
import json
import logging
import sys
import unittest
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import httpx
from postgrest.exceptions import APIError

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from app.core import request_telemetry as telemetry
from app.services import gemini_client, llm_usage_service, trial_metrics
from app.services.trial_metrics import CallRecord
from evaluation.llm_usage_summary import (
    DEFAULT_LLM_PRICING_PER_1M_USD,
    aggregate_usage_rows,
    estimate_by_model_cost_usd,
    estimate_embed_rough_usd,
    estimate_model_cost_usd,
    format_summary,
    load_pricing_file,
    parse_args,
)


def _make_settings(**overrides):
    defaults = {
        "google_api_key": "fake-key",
        "gemini_chat_model": "gemini-flash-lite",
        "gemini_embedding_model": "gemini-embedding-001",
        "resolved_complex_chat_model": "gemini-pro-preview",
        "trial_case_model": None,
        "trial_court_name": None,
        "trial_enabled": True,
        "qdrant_collection": "tths",
        "environment": "test",
    }
    defaults.update(overrides)
    return SimpleNamespace(**defaults)


def _json_response(payload: dict, status_code: int = 200) -> httpx.Response:
    req = httpx.Request("POST", "https://generativelanguage.googleapis.com/v1beta/fake")
    return httpx.Response(status_code, json=payload, request=req)


class _FakeStreamResponse:
    def __init__(self, lines: list[str], status_code: int = 200, *, raise_after_lines: Exception | None = None):
        self._lines = lines
        self.status_code = status_code
        self._raise_after = raise_after_lines
        self.request = httpx.Request("POST", "https://generativelanguage.googleapis.com/v1beta/stream")

    async def aread(self) -> bytes:
        return b"error"

    async def aiter_lines(self):
        for line in self._lines:
            yield line
        if self._raise_after is not None:
            raise self._raise_after


class _FakeStreamContextManager:
    def __init__(self, response: _FakeStreamResponse):
        self._response = response

    async def __aenter__(self):
        return self._response

    async def __aexit__(self, exc_type, exc, tb):
        return False


class _FakeAsyncClient:
    def __init__(self, queue: list[_FakeStreamResponse]):
        self._queue = queue

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    def stream(self, method, url, **kwargs):
        return _FakeStreamContextManager(self._queue.pop(0))


class _FakeSupabaseInsertTable:
    def __init__(self, store: list[dict], error: Exception | None = None):
        self._store = store
        self._error = error
        self._pending: dict | None = None

    def insert(self, row: dict):
        self._pending = dict(row)
        return self

    def execute(self):
        if self._error is not None:
            raise self._error
        assert self._pending is not None
        self._store.append(self._pending)
        return SimpleNamespace(data=[self._pending])


class _FakeSupabaseClient:
    def __init__(self, error: Exception | None = None):
        self.inserted: dict[str, list[dict]] = {}
        self.error = error

    def table(self, name: str):
        bucket = self.inserted.setdefault(name, [])
        return _FakeSupabaseInsertTable(bucket, error=self.error)


class _LogCapture(logging.Handler):
    def __init__(self):
        super().__init__(level=logging.INFO)
        self.messages: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.messages.append(record.getMessage())


class GeminiClientUsageTests(unittest.TestCase):
    def test_generate_answer_records_usage_metadata(self):
        settings = _make_settings()
        req = telemetry.start_request(str(uuid.uuid4()), source="chat")
        payload = {
            "candidates": [{"content": {"parts": [{"text": "Xin chào"}]}}],
            "usageMetadata": {
                "promptTokenCount": 120,
                "candidatesTokenCount": 35,
                "thoughtsTokenCount": 10,
                "cachedContentTokenCount": 40,
            },
        }
        with mock.patch.object(gemini_client.httpx, "post", return_value=_json_response(payload)):
            out = gemini_client.generate_answer("sys", "usr", settings)
        self.assertEqual(out, "Xin chào")
        snap = telemetry.tokens_snapshot(req)
        self.assertEqual(snap, {
            "llm_calls": 1,
            "embed_calls": 0,
            "embed_chars": 0,
            "prompt_tokens": 120,
            "output_tokens": 35,
            "thinking_tokens": 10,
            "cached_tokens": 40,
            "by_model": {
                "gemini-flash-lite": {
                    "calls": 1,
                    "prompt_tokens": 120,
                    "output_tokens": 35,
                    "thinking_tokens": 10,
                    "cached_tokens": 40,
                }
            },
        })

    def test_embed_query_records_call_and_char_length(self):
        settings = _make_settings()
        req = telemetry.start_request(str(uuid.uuid4()), source="chat")
        payload = {"embedding": {"values": [0.1, 0.2]}}
        with mock.patch.object(gemini_client.httpx, "post", return_value=_json_response(payload)):
            vec = gemini_client.embed_query("Điều 173 BLHS", settings)
        self.assertEqual(vec, [0.1, 0.2])
        snap = telemetry.tokens_snapshot(req)
        self.assertEqual(snap["embed_calls"], 1)
        self.assertEqual(snap["embed_chars"], len("Điều 173 BLHS"))
        self.assertEqual(snap["llm_calls"], 0)

    def test_generate_json_with_usage_records_under_override_model(self):
        settings = _make_settings(trial_case_model="gemini-case-pro")
        req = telemetry.start_request(str(uuid.uuid4()), source="trial")
        payload = {
            "candidates": [{"content": {"parts": [{"text": '{"ok": true}'}]}, "finishReason": "STOP"}],
            "usageMetadata": {
                "promptTokenCount": 500,
                "candidatesTokenCount": 80,
                "thoughtsTokenCount": 45,
                "cachedContentTokenCount": 200,
            },
        }
        with mock.patch.object(gemini_client.httpx, "post", return_value=_json_response(payload)):
            result = gemini_client.generate_json_with_usage(
                "sys", "usr", settings, {"type": "OBJECT"}, model="gemini-case-pro"
            )
        self.assertEqual(result.model, "gemini-case-pro")
        self.assertEqual(result.prompt_tokens, 500)
        self.assertEqual(result.output_tokens, 80)
        self.assertEqual(result.thinking_tokens, 45)
        self.assertEqual(result.cached_tokens, 200)
        snap = telemetry.tokens_snapshot(req)
        self.assertEqual(snap["by_model"]["gemini-case-pro"]["calls"], 1)
        self.assertEqual(snap["thinking_tokens"], 45)

    def test_stream_generate_answer_deduplicates_cumulative_sse_usage(self):
        settings = _make_settings()
        req = telemetry.start_request(str(uuid.uuid4()), source="chat")
        lines = [
            "data: " + json.dumps({
                "candidates": [{"content": {"parts": [{"text": "Phần 1 "}]}}],
                "usageMetadata": {"promptTokenCount": 100, "candidatesTokenCount": 10, "thoughtsTokenCount": 5},
            }),
            "data: " + json.dumps({
                "candidates": [{"content": {"parts": [{"text": "Phần 2"}]}}],
                "usageMetadata": {"promptTokenCount": 100, "candidatesTokenCount": 25, "thoughtsTokenCount": 5},
            }),
            # Trailing usage-only chunk with no candidates (cumulative totals)
            "data: " + json.dumps({
                "usageMetadata": {
                    "promptTokenCount": 100,
                    "candidatesTokenCount": 28,
                    "thoughtsTokenCount": 5,
                    "cachedContentTokenCount": 30,
                },
            }),
        ]
        queue = [_FakeStreamResponse(lines)]

        async def run():
            out = []
            with mock.patch.object(gemini_client.httpx, "AsyncClient", lambda **kw: _FakeAsyncClient(queue)):
                async for delta in gemini_client.stream_generate_answer("sys", "usr", settings):
                    out.append(delta)
            return "".join(out)

        text = asyncio.run(run())
        self.assertEqual(text, "Phần 1 Phần 2")
        snap = telemetry.tokens_snapshot(req)
        self.assertEqual(snap["llm_calls"], 1)
        self.assertEqual(snap["prompt_tokens"], 100)
        self.assertEqual(snap["output_tokens"], 28)
        self.assertEqual(snap["thinking_tokens"], 5)
        self.assertEqual(snap["cached_tokens"], 30)

    def test_stream_generate_answer_records_midstream_error_and_fallback_attempts(self):
        settings = _make_settings()
        req = telemetry.start_request(str(uuid.uuid4()), source="chat")
        # Primary model sends a thought chunk with usage, then fails before any visible text token;
        # fallback model succeeds and returns its own usage.
        primary_lines = [
            "data: " + json.dumps({
                "candidates": [{"content": {"parts": [{"text": "thinking...", "thought": True}]}}],
                "usageMetadata": {"promptTokenCount": 300, "candidatesTokenCount": 0, "thoughtsTokenCount": 60},
            }),
        ]
        fallback_lines = [
            "data: " + json.dumps({
                "candidates": [{"content": {"parts": [{"text": "Trả lời dự phòng"}]}}],
                "usageMetadata": {"promptTokenCount": 300, "candidatesTokenCount": 42, "thoughtsTokenCount": 0},
            }),
        ]
        queue = [
            _FakeStreamResponse(primary_lines, raise_after_lines=httpx.ReadError("drop")),
            _FakeStreamResponse(fallback_lines),
        ]

        async def run():
            out = []
            with mock.patch.object(gemini_client.httpx, "AsyncClient", lambda **kw: _FakeAsyncClient(queue)):
                async for delta in gemini_client.stream_generate_answer(
                    "sys", "usr", settings,
                    model="gemini-pro-preview", fallback_model="gemini-flash-lite",
                ):
                    out.append(delta)
            return "".join(out)

        text = asyncio.run(run())
        self.assertEqual(text, "Trả lời dự phòng")
        snap = telemetry.tokens_snapshot(req)
        self.assertEqual(snap["llm_calls"], 2)
        self.assertEqual(snap["prompt_tokens"], 600)
        self.assertEqual(snap["output_tokens"], 42)
        self.assertEqual(snap["thinking_tokens"], 60)
        self.assertEqual(snap["by_model"]["gemini-pro-preview"]["calls"], 1)
        self.assertEqual(snap["by_model"]["gemini-pro-preview"]["thinking_tokens"], 60)
        self.assertEqual(snap["by_model"]["gemini-flash-lite"]["calls"], 1)
        self.assertEqual(snap["by_model"]["gemini-flash-lite"]["output_tokens"], 42)

        # Mid-stream failure AFTER tokens yielded: propagates error, still records usage once.
        req2 = telemetry.start_request(str(uuid.uuid4()), source="chat")
        broken_lines = [
            "data: " + json.dumps({
                "candidates": [{"content": {"parts": [{"text": "Một phần"}]}}],
                "usageMetadata": {"promptTokenCount": 90, "candidatesTokenCount": 12},
            }),
        ]
        queue2 = [_FakeStreamResponse(broken_lines, raise_after_lines=httpx.ReadError("mid-stream"))]

        async def run_broken():
            with mock.patch.object(gemini_client.httpx, "AsyncClient", lambda **kw: _FakeAsyncClient(queue2)):
                async for _ in gemini_client.stream_generate_answer("sys", "usr", settings):
                    pass

        with self.assertRaises(httpx.ReadError):
            asyncio.run(run_broken())
        snap2 = telemetry.tokens_snapshot(req2)
        self.assertEqual(snap2["llm_calls"], 1)
        self.assertEqual(snap2["prompt_tokens"], 90)
        self.assertEqual(snap2["output_tokens"], 12)


class RequestTelemetryThreadSafetyTests(unittest.TestCase):
    def test_concurrent_to_thread_accumulation_and_stdout_format(self):
        capture = _LogCapture()
        tel_logger = logging.getLogger("app.core.request_telemetry")
        tel_logger.addHandler(capture)
        tel_logger.setLevel(logging.INFO)
        self.addCleanup(tel_logger.removeHandler, capture)

        raw_user_id = str(uuid.uuid4())
        req = telemetry.start_request(raw_user_id, source="chat")
        telemetry.set_path("buffer")

        def worker(idx: int):
            model = "model-a" if idx % 2 == 0 else "model-b"
            telemetry.record_llm_usage(
                model, prompt_tokens=10, output_tokens=3, thinking_tokens=2, cached_tokens=1
            )
            telemetry.record_embed_usage(25)

        async def run():
            await asyncio.gather(*(asyncio.to_thread(worker, i) for i in range(40)))

        asyncio.run(run())
        telemetry.finish_request("ok")

        snap = telemetry.tokens_snapshot(req)
        self.assertEqual(snap["llm_calls"], 40)
        self.assertEqual(snap["embed_calls"], 40)
        self.assertEqual(snap["embed_chars"], 1000)
        self.assertEqual(snap["prompt_tokens"], 400)
        self.assertEqual(snap["output_tokens"], 120)
        self.assertEqual(snap["thinking_tokens"], 80)
        self.assertEqual(snap["cached_tokens"], 40)
        self.assertEqual(snap["by_model"]["model-a"]["calls"], 20)
        self.assertEqual(snap["by_model"]["model-b"]["calls"], 20)

        end_lines = [m for m in capture.messages if m.startswith("chat_request_end ")]
        self.assertEqual(len(end_lines), 1)
        self.assertNotIn(raw_user_id, end_lines[0])
        end_payload = json.loads(end_lines[0].split("chat_request_end ", 1)[1])
        self.assertEqual(end_payload["tokens"], snap)

    def test_zero_calls_skips_db_insert_and_omits_tokens_from_stdout(self):
        fake_db = _FakeSupabaseClient()
        req = telemetry.start_request(str(uuid.uuid4()), source="trial", trial_session_id=str(uuid.uuid4()))
        self.assertIsNone(telemetry.tokens_snapshot(req))
        saved = llm_usage_service.record_usage_event(fake_db, req, "ok")
        self.assertFalse(saved)
        self.assertEqual(fake_db.inserted, {})

    def test_missing_schema_error_is_tolerated(self):
        for code in ("PGRST205", "42P01"):
            fake_db = _FakeSupabaseClient(error=APIError({"code": code, "message": "relation not found"}))
            req = telemetry.start_request(str(uuid.uuid4()), source="chat")
            telemetry.record_llm_usage("gemini-flash-lite", prompt_tokens=50, output_tokens=10)
            self.assertFalse(llm_usage_service.record_usage_event(fake_db, req, "ok"))

    def test_call_record_backwards_compatible_default_model(self):
        # Positional construction without model (legacy scripts/tests) still works.
        legacy = CallRecord("dialogue", "khai_mac", 1, 0.5, 100, 20, 0, 0, None)
        self.assertEqual(legacy.model, "")
        self.assertTrue(legacy.accepted)


class UsageSummaryTests(unittest.TestCase):
    def test_aggregate_usage_rows_and_format_summary(self):
        sid1 = str(uuid.uuid4())
        sid2 = str(uuid.uuid4())
        rows = [
            {
                "source": "chat",
                "path": "buffer",
                "outcome": "ok",
                "trial_session_id": None,
                "llm_calls": 3,
                "embed_calls": 2,
                "embed_chars": 150,
                "prompt_tokens": 1000,
                "output_tokens": 200,
                "thinking_tokens": 0,
                "cached_tokens": 100,
                "by_model": {
                    "gemini-flash-lite": {
                        "calls": 3,
                        "prompt_tokens": 1000,
                        "output_tokens": 200,
                        "thinking_tokens": 0,
                        "cached_tokens": 100,
                    }
                },
            },
            {
                "source": "notes",
                "path": "notes_buffer",
                "outcome": "ok",
                "trial_session_id": None,
                "llm_calls": 2,
                "embed_calls": 2,
                "embed_chars": 300,
                "prompt_tokens": 800,
                "output_tokens": 150,
                "thinking_tokens": 90,
                "cached_tokens": 0,
                "by_model": {
                    "gemini-flash-lite": {
                        "calls": 2,
                        "prompt_tokens": 800,
                        "output_tokens": 150,
                        "thinking_tokens": 90,
                        "cached_tokens": 0,
                    }
                },
            },
            {
                "source": "trial",
                "path": "trial_create",
                "outcome": "ok",
                "trial_session_id": sid1,
                "llm_calls": 2,
                "embed_calls": 0,
                "embed_chars": 0,
                "prompt_tokens": 2000,
                "output_tokens": 600,
                "thinking_tokens": 120,
                "cached_tokens": 0,
                "by_model": {
                    "gemini-case-pro": {
                        "calls": 2,
                        "prompt_tokens": 2000,
                        "output_tokens": 600,
                        "thinking_tokens": 120,
                        "cached_tokens": 0,
                    }
                },
            },
            {
                "source": "trial",
                "path": "trial_buffer",
                "outcome": "ok",
                "trial_session_id": sid1,
                "llm_calls": 4,
                "embed_calls": 0,
                "embed_chars": 0,
                "prompt_tokens": 4000,
                "output_tokens": 800,
                "thinking_tokens": 40,
                "cached_tokens": 500,
                "by_model": {
                    "gemini-flash-lite": {
                        "calls": 4,
                        "prompt_tokens": 4000,
                        "output_tokens": 800,
                        "thinking_tokens": 40,
                        "cached_tokens": 500,
                    }
                },
            },
            {
                "source": "trial",
                "path": "trial_create",
                "outcome": "ok",
                "trial_session_id": sid2,
                "llm_calls": 2,
                "embed_calls": 0,
                "embed_chars": 0,
                "prompt_tokens": 2000,
                "output_tokens": 400,
                "thinking_tokens": 40,
                "cached_tokens": 100,
                "by_model": {
                    "gemini-case-pro": {
                        "calls": 2,
                        "prompt_tokens": 2000,
                        "output_tokens": 400,
                        "thinking_tokens": 40,
                        "cached_tokens": 100,
                    }
                },
            },
            {
                "source": "trial",
                "path": "trial_create",
                "outcome": "error",
                "trial_session_id": None,
                "llm_calls": 2,
                "embed_calls": 0,
                "embed_chars": 0,
                "prompt_tokens": 1500,
                "output_tokens": 300,
                "thinking_tokens": 20,
                "cached_tokens": 0,
                "by_model": {
                    "gemini-case-pro": {
                        "calls": 2,
                        "prompt_tokens": 1500,
                        "output_tokens": 300,
                        "thinking_tokens": 20,
                        "cached_tokens": 0,
                    }
                },
            },
        ]
        summary = aggregate_usage_rows(rows)
        self.assertEqual(summary["totals"]["requests"], 6)
        self.assertEqual(summary["totals"]["llm_calls"], 15)
        self.assertEqual(summary["totals"]["embed_calls"], 4)
        self.assertEqual(summary["totals"]["embed_chars"], 450)
        self.assertEqual(summary["by_source"]["chat"]["prompt_tokens"], 1000)
        self.assertEqual(summary["by_source"]["notes"]["thinking_tokens"], 90)
        self.assertEqual(summary["by_model"]["gemini-case-pro"]["calls"], 6)
        self.assertEqual(summary["by_model"]["gemini-flash-lite"]["calls"], 9)
        trial = summary["trial_per_session"]
        self.assertEqual(trial["sessions"], 2)
        self.assertEqual(trial["llm_calls_per_session"], 4.0)
        self.assertEqual(trial["prompt_tokens_per_session"], 4000.0)
        self.assertEqual(trial["output_tokens_per_session"], 900.0)
        self.assertEqual(trial["thinking_tokens_per_session"], 100.0)
        self.assertEqual(trial["cached_tokens_per_session"], 300.0)
        self.assertEqual(trial["requests_without_session_id"], 1)

        rendered = format_summary(summary, header="since all time: 6 rows")
        self.assertIn("[by_source]", rendered)
        self.assertIn("[by_model]", rendered)
        self.assertIn("[trial_per_session]", rendered)
        self.assertIn("sessions=2", rendered)

    def test_pricing_math_uncached_cached_output_thinking_exact(self):
        # gemini-3.1-flash-lite: input=0.25, cached_input=0.025, output=1.50, thinking=1.50
        # prompt=1_000_000 (cached=200_000 -> uncached=800_000), output=100_000, thinking=50_000
        # => (800k*0.25 + 200k*0.025 + 100k*1.50 + 50k*1.50) / 1M
        # => 0.20 + 0.005 + 0.15 + 0.075 = 0.4300 USD
        flash_stats = {
            "calls": 2,
            "prompt_tokens": 1_000_000,
            "cached_tokens": 200_000,
            "output_tokens": 100_000,
            "thinking_tokens": 50_000,
        }
        flash_usd = estimate_model_cost_usd(flash_stats, DEFAULT_LLM_PRICING_PER_1M_USD["gemini-3.1-flash-lite"])
        self.assertAlmostEqual(flash_usd, 0.43, places=9)

        # gemini-3.1-pro-preview: input=2.00, cached_input=0.20, output=12.00, thinking=12.00
        # prompt=500_000 (cached=100_000 -> uncached=400_000), output=50_000, thinking=25_000
        # => (400k*2.00 + 100k*0.20 + 50k*12.00 + 25k*12.00) / 1M
        # => 0.80 + 0.02 + 0.60 + 0.30 = 1.7200 USD
        pro_stats = {
            "calls": 1,
            "prompt_tokens": 500_000,
            "cached_tokens": 100_000,
            "output_tokens": 50_000,
            "thinking_tokens": 25_000,
        }
        pro_usd = estimate_model_cost_usd(pro_stats, DEFAULT_LLM_PRICING_PER_1M_USD["gemini-3.1-pro-preview"])
        self.assertAlmostEqual(pro_usd, 1.72, places=9)

        # Normalization of optional "models/" prefix works without treating as unknown
        combined = estimate_by_model_cost_usd({
            "models/gemini-3.1-flash-lite": flash_stats,
            "gemini-3.1-pro-preview": pro_stats,
        })
        self.assertFalse(combined["partial"])
        self.assertEqual(combined["unpriced_models"], [])
        self.assertAlmostEqual(combined["est_usd"], 2.15, places=9)

    def test_multi_model_request_and_unpriced_warning(self):
        rows = [
            {
                "source": "chat",
                "path": "buffer",
                "outcome": "ok",
                "trial_session_id": None,
                "llm_calls": 3,
                "embed_calls": 2,
                "embed_chars": 3000,  # ~1000 tokens @ $0.15/1M = $0.00015 (excluded from LLM est_usd)
                "prompt_tokens": 1_500_000,
                "output_tokens": 150_000,
                "thinking_tokens": 75_000,
                "cached_tokens": 300_000,
                "by_model": {
                    "gemini-3.1-flash-lite": {
                        "calls": 2,
                        "prompt_tokens": 1_000_000,
                        "cached_tokens": 200_000,
                        "output_tokens": 100_000,
                        "thinking_tokens": 50_000,
                    },
                    "gemini-3.1-pro-preview": {
                        "calls": 1,
                        "prompt_tokens": 500_000,
                        "cached_tokens": 100_000,
                        "output_tokens": 50_000,
                        "thinking_tokens": 25_000,
                    },
                },
            },
            {
                "source": "notes",
                "path": "notes_check",
                "outcome": "ok",
                "trial_session_id": None,
                "llm_calls": 1,
                "embed_calls": 0,
                "embed_chars": 0,
                "prompt_tokens": 4000,
                "output_tokens": 500,
                "thinking_tokens": 200,
                "cached_tokens": 1000,
                "by_model": {
                    "gemini-future-unknown": {
                        "calls": 1,
                        "prompt_tokens": 4000,
                        "cached_tokens": 1000,
                        "output_tokens": 500,
                        "thinking_tokens": 200,
                    }
                },
            },
        ]
        summary = aggregate_usage_rows(rows)
        # LLM est_usd is ONLY from the priced models (2.15), NOT embedding and NOT silently 0 without partial
        self.assertAlmostEqual(summary["totals"]["est_usd"], 2.15, places=9)
        self.assertTrue(summary["totals"]["partial"])
        self.assertEqual(summary["totals"]["unpriced_models"], ["gemini-future-unknown"])
        self.assertEqual(summary["totals"]["unpriced_calls"], 1)
        self.assertEqual(summary["totals"]["unpriced_tokens"], 4700)
        # Chat source has no unknown model -> partial=False; notes has unknown -> partial=True
        self.assertFalse(summary["by_source"]["chat"]["partial"])
        self.assertAlmostEqual(summary["by_source"]["chat"]["est_usd"], 2.15, places=9)
        self.assertTrue(summary["by_source"]["notes"]["partial"])
        self.assertIsNone(summary["by_model"]["gemini-future-unknown"]["est_usd"])
        self.assertFalse(summary["by_model"]["gemini-future-unknown"]["priced"])
        # Embedding rough estimate is separate and excluded from LLM est_usd
        self.assertAlmostEqual(summary["embed_rough_usd"], estimate_embed_rough_usd(3000), places=9)
        self.assertAlmostEqual(summary["embed_rough_usd"], 0.00015, places=9)

        rendered = format_summary(summary, header="since all time: 2 rows")
        self.assertIn("est_usd=$2.1500 (partial)", rendered)
        self.assertIn("embed_rough_usd=~$0.0001 (approx ~3 chars/token @ $0.15/1M, excluded from LLM est_usd)", rendered)
        self.assertIn("gemini-future-unknown:", rendered)
        self.assertIn("est_usd=N/A (unpriced)", rendered)
        self.assertIn("[WARNING] Missing pricing for models: gemini-future-unknown", rendered)

    def test_pricing_file_override_and_validation(self):
        import tempfile

        with tempfile.TemporaryDirectory() as tmpdir:
            good_path = Path(tmpdir) / "pricing.json"
            good_path.write_text(
                json.dumps({
                    "gemini-3.1-flash-lite": {
                        "input": 0.50,
                        "cached_input": 0.05,
                        "output": 2.00,
                        "thinking": 2.00,
                    },
                    "gemini-custom-test": {
                        "input": 1.00,
                        "cached_input": 0.10,
                        "output": 4.00,
                        "thinking": 4.00,
                    },
                }),
                encoding="utf-8",
            )
            merged = load_pricing_file(good_path)
            self.assertEqual(merged["gemini-3.1-flash-lite"]["input"], 0.50)
            self.assertEqual(merged["gemini-custom-test"]["output"], 4.00)
            # Untouched default remains available
            self.assertEqual(merged["gemini-3.1-pro-preview"]["input"], 2.00)

            res = estimate_by_model_cost_usd(
                {
                    "gemini-custom-test": {
                        "calls": 1,
                        "prompt_tokens": 1_000_000,
                        "cached_tokens": 0,
                        "output_tokens": 250_000,
                        "thinking_tokens": 0,
                    }
                },
                pricing=merged,
            )
            self.assertFalse(res["partial"])
            self.assertAlmostEqual(res["est_usd"], 2.0, places=9)

            bad_json = Path(tmpdir) / "bad.json"
            bad_json.write_text("{not valid json", encoding="utf-8")
            with self.assertRaises(ValueError):
                load_pricing_file(bad_json)

            bad_negative = Path(tmpdir) / "neg.json"
            bad_negative.write_text(
                json.dumps({"m": {"input": -1, "cached_input": 0, "output": 1, "thinking": 1}}),
                encoding="utf-8",
            )
            with self.assertRaises(ValueError):
                load_pricing_file(bad_negative)

            bad_missing_key = Path(tmpdir) / "missing.json"
            bad_missing_key.write_text(json.dumps({"m": {"input": 1, "output": 2}}), encoding="utf-8")
            with self.assertRaises(ValueError):
                load_pricing_file(bad_missing_key)

    def test_by_day_vietnam_timezone_boundary(self):
        # 2026-12-22T16:59:59Z -> 2026-12-22 23:59:59+07:00 (2026-12-22)
        # 2026-12-22T17:00:00Z -> 2026-12-23 00:00:00+07:00 (2026-12-23)
        rows = [
            {
                "created_at": "2026-12-22T16:59:59Z",
                "source": "chat",
                "path": "buffer",
                "outcome": "ok",
                "trial_session_id": None,
                "llm_calls": 1,
                "embed_calls": 0,
                "embed_chars": 0,
                "prompt_tokens": 100_000,
                "output_tokens": 10_000,
                "thinking_tokens": 0,
                "cached_tokens": 0,
                "by_model": {
                    "gemini-3.1-flash-lite": {
                        "calls": 1,
                        "prompt_tokens": 100_000,
                        "output_tokens": 10_000,
                        "thinking_tokens": 0,
                        "cached_tokens": 0,
                    }
                },
            },
            {
                "created_at": "2026-12-22T17:00:00+00:00",
                "source": "notes",
                "path": "notes_check",
                "outcome": "ok",
                "trial_session_id": None,
                "llm_calls": 1,
                "embed_calls": 0,
                "embed_chars": 0,
                "prompt_tokens": 200_000,
                "output_tokens": 20_000,
                "thinking_tokens": 0,
                "cached_tokens": 0,
                "by_model": {
                    "gemini-3.1-flash-lite": {
                        "calls": 1,
                        "prompt_tokens": 200_000,
                        "output_tokens": 20_000,
                        "thinking_tokens": 0,
                        "cached_tokens": 0,
                    }
                },
            },
        ]
        summary = aggregate_usage_rows(rows, by_day=True)
        self.assertEqual(list(summary["by_day"].keys()), ["2026-12-22", "2026-12-23"])
        self.assertEqual(summary["by_day"]["2026-12-22"]["requests"], 1)
        self.assertEqual(summary["by_day"]["2026-12-23"]["requests"], 1)
        # 100k*0.25 + 10k*1.50 = 40k / 1M = $0.04
        self.assertAlmostEqual(summary["by_day"]["2026-12-22"]["est_usd"], 0.04, places=9)
        # 200k*0.25 + 20k*1.50 = 80k / 1M = $0.08
        self.assertAlmostEqual(summary["by_day"]["2026-12-23"]["est_usd"], 0.08, places=9)

        rendered = format_summary(summary, header="since all time: 2 rows")
        self.assertIn("[by_day] (Asia/Ho_Chi_Minh)", rendered)
        self.assertIn("2026-12-22:", rendered)
        self.assertIn("2026-12-23:", rendered)

        args = parse_args(["--include-test", "--by-day", "--pricing-file", "p.json", "2026-12-22T00:00:00+00:00"])
        self.assertTrue(args.include_test)
        self.assertTrue(args.by_day)
        self.assertEqual(args.pricing_file, "p.json")
        self.assertEqual(args.since, "2026-12-22T00:00:00+00:00")


try:
    from fastapi.testclient import TestClient

    from app.api import chat as chat_api
    from app.api import notes as notes_api
    from app.api import trials as trials_api
    from app.core.config import get_settings
    from app.core.rate_limit import limiter
    from app.core.security import require_supabase_user
    from app.main import app
    from app.models.auth import AuthUser
    from app.services import notes_ask_service, rag_service, trial_case_service
    from app.services.trial_config import BLTTHS_DOCUMENT
    from app.services.trial_repository import InMemoryTrialRepository
    from tests.test_rag_rule9_flow import CORPUS, chunk, retrieval
    from tests.test_trial_routes import GOOD_SUMMARY, GOOD_TUYEN_AN, GOOD_VERDICT, sse
    from tests.trial_fixtures import pack_for, valid_case_file

    _APP_IMPORTABLE = True
except Exception:
    _APP_IMPORTABLE = False


@unittest.skipUnless(_APP_IMPORTABLE, "app not importable without .env")
class ThreeFlowsRouteTelemetryTests(unittest.TestCase):
    def setUp(self):
        self.user_id = str(uuid.uuid4())
        self.fake_db = _FakeSupabaseClient()
        self.repo = InMemoryTrialRepository()
        self.settings = _make_settings(trial_case_model="gemini-case-pro")
        app.dependency_overrides[require_supabase_user] = lambda: AuthUser(
            user_id=self.user_id, email=None, claims={}
        )
        app.dependency_overrides[get_settings] = lambda: self.settings
        app.dependency_overrides[trials_api.get_trial_repository] = lambda: self.repo
        self.addCleanup(app.dependency_overrides.clear)
        app.state.qdrant_client = None
        app.state.supabase_client = self.fake_db
        limiter.enabled = False
        self.addCleanup(setattr, limiter, "enabled", True)
        self.client = TestClient(app)

    def _patch_chat_and_notes_io(self):
        def exact(_client, _collection, dieu, document):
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

    def test_chat_flow_sums_rewrite_hyde_rerank_embed_and_rule9_retry(self):
        self._patch_chat_and_notes_io()
        # 4 sync HTTP calls via gemini_client: rewrite, HyDE, 2x embed, rerank
        post_calls: list[str] = []

        def fake_post(url, headers=None, json=None, timeout=None):
            post_calls.append(url)
            if ":embedContent" in url:
                return _json_response({"embedding": {"values": [0.1, 0.2]}})
            # Distinguish rewrite, HyDE, and rerank by responseMimeType / schema
            gen_cfg = (json or {}).get("generationConfig", {})
            schema = gen_cfg.get("responseSchema") or {}
            props = schema.get("properties") or {}
            if "rewritten_question" in props:
                body = {"rewritten_question": "Nguyên tắc suy đoán vô tội?", "intent": "legal_question"}
                return _json_response({
                    "candidates": [{"content": {"parts": [{"text": __import__("json").dumps(body)}]}}],
                    "usageMetadata": {"promptTokenCount": 110, "candidatesTokenCount": 20},
                })
            if "scores" in props:
                body = {"scores": [{"id": 1, "relevance_score": 0.9}, {"id": 2, "relevance_score": 0.8}]}
                return _json_response({
                    "candidates": [{"content": {"parts": [{"text": __import__("json").dumps(body)}]}}],
                    "usageMetadata": {"promptTokenCount": 130, "candidatesTokenCount": 15},
                })
            # HyDE
            return _json_response({
                "candidates": [{"content": {"parts": [{"text": "Điều 13 quy định nguyên tắc suy đoán vô tội."}]}}],
                "usageMetadata": {"promptTokenCount": 80, "candidatesTokenCount": 25},
            })

        # 2 SSE generation calls: first cites ungrounded Điều 298 BLTTHS -> triggers Rule 9 retry
        stream_queue = [
            _FakeStreamResponse([
                "data: " + json.dumps({
                    "candidates": [{"content": {"parts": [{"text": "Theo Điều 298 BLTTHS và Điều 13 BLTTHS."}]}}],
                    "usageMetadata": {"promptTokenCount": 400, "candidatesTokenCount": 30},
                }),
            ]),
            _FakeStreamResponse([
                "data: " + json.dumps({
                    "candidates": [{"content": {"parts": [{"text": "Theo Điều 13 BLTTHS, mọi người được coi là không có tội."}]}}],
                    "usageMetadata": {"promptTokenCount": 520, "candidatesTokenCount": 45},
                }),
            ]),
        ]
        c1 = chunk(BLTTHS_DOCUMENT, "13")
        c2 = chunk(BLTTHS_DOCUMENT, "15")

        with mock.patch.object(gemini_client.httpx, "post", side_effect=fake_post), \
                mock.patch.object(gemini_client.httpx, "AsyncClient", lambda **kw: _FakeAsyncClient(stream_queue)), \
                mock.patch.object(rag_service, "_retrieve_semantic", return_value=[c1, c2]), \
                mock.patch.object(rag_service, "_retrieve_academic", return_value=[]):
            response = self.client.post("/api/chat/query", json={"question": "Suy đoán vô tội là gì?"})

        self.assertEqual(response.status_code, 200)
        rows = self.fake_db.inserted.get("llm_usage_events", [])
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual(row["source"], "chat")
        self.assertEqual(row["outcome"], "ok")
        self.assertEqual(row["user_id"], self.user_id)
        self.assertIsNone(row["trial_session_id"])
        # 5 LLM calls: rewrite + HyDE + rerank + first generation + Rule 9 retry
        self.assertEqual(row["llm_calls"], 5)
        # 2 embeddings: raw question + HyDE passage
        self.assertEqual(row["embed_calls"], 2)
        self.assertGreater(row["embed_chars"], 0)
        self.assertEqual(row["prompt_tokens"], 110 + 80 + 130 + 400 + 520)
        self.assertEqual(row["output_tokens"], 20 + 25 + 15 + 30 + 45)
        self.assertEqual(row["by_model"]["gemini-flash-lite"]["calls"], 5)

    def test_notes_flow_records_thinking_and_tolerates_missing_0016(self):
        self._patch_chat_and_notes_io()
        self.fake_db.error = APIError({"code": "PGRST205", "message": "table llm_usage_events not found"})

        stream_queue = [
            _FakeStreamResponse([
                "data: " + json.dumps({
                    "candidates": [{"content": {"parts": [{"text": "Đoạn ghi chép đúng Điều 13 BLTTHS."}]}}],
                    "usageMetadata": {
                        "promptTokenCount": 350,
                        "candidatesTokenCount": 40,
                        "thoughtsTokenCount": 75,
                    },
                }),
            ]),
        ]

        async def fake_retrieve(q, settings, qdrant):
            telemetry.record_embed_usage(len(q))
            return retrieval((BLTTHS_DOCUMENT, "13"))

        capture = _LogCapture()
        tel_logger = logging.getLogger("app.core.request_telemetry")
        tel_logger.addHandler(capture)
        tel_logger.setLevel(logging.INFO)
        self.addCleanup(tel_logger.removeHandler, capture)

        with mock.patch.object(gemini_client.httpx, "AsyncClient", lambda **kw: _FakeAsyncClient(stream_queue)), \
                mock.patch.object(notes_ask_service, "retrieve_context", fake_retrieve):
            response = self.client.post(
                "/api/notes/ask",
                json={"question": "Đúng không?", "passage": "Theo Điều 13 BLTTHS, bị cáo được coi là không có tội."},
            )

        self.assertEqual(response.status_code, 200)
        self.assertIn("event: done", response.text)
        end_lines = [m for m in capture.messages if m.startswith("chat_request_end ")]
        self.assertEqual(len(end_lines), 1)
        payload = json.loads(end_lines[0].split("chat_request_end ", 1)[1])
        self.assertEqual(payload["source"], "notes")
        self.assertEqual(payload["tokens"]["thinking_tokens"], 75)
        self.assertEqual(payload["tokens"]["embed_calls"], 1)

    def test_trial_create_turn_retries_and_zero_llm_skip(self):
        # 1) Create trial: mock create_case to run 2 calls through real gemini_client.generate_json_with_usage
        #    (attempt 1 rejected, attempt 2 accepted) with trial_case_model set.
        capture = _LogCapture()
        trials_logger = logging.getLogger("app.api.trials")
        trials_logger.addHandler(capture)
        trials_logger.setLevel(logging.INFO)
        self.addCleanup(trials_logger.removeHandler, capture)

        case_attempt = {"n": 0}

        def fake_post_create(url, headers=None, json=None, timeout=None):
            case_attempt["n"] += 1
            return _json_response({
                "candidates": [{"content": {"parts": [{"text": '{"ok": true}'}]}, "finishReason": "STOP"}],
                "usageMetadata": {
                    "promptTokenCount": 700,
                    "candidatesTokenCount": 150,
                    "thoughtsTokenCount": 50,
                },
            })

        async def fake_create(options, settings, qdrant, recorder, *, pack=None, **_):
            # Simulate attempt 1 rejected + attempt 2 accepted through real TrialCallRecorder -> gemini_client
            _, r1 = await recorder.call(
                settings, call_type="case_generation", slot="case", attempt=1,
                system_prompt="s", user_prompt="u", response_schema={"type": "OBJECT"},
                thinking_level="low", temperature=0.8, model=settings.trial_case_model,
            )
            r1.accepted = False
            r1.guard_violations = ["bad_draft"]
            _, r2 = await recorder.call(
                settings, call_type="case_generation", slot="case", attempt=2,
                system_prompt="s", user_prompt="u", response_schema={"type": "OBJECT"},
                thinking_level="low", temperature=0.8, model=settings.trial_case_model,
            )
            case = valid_case_file(options)
            return trial_case_service.CaseCreation(
                case=case, pack=pack_for("blhs_173"), case_hash=trial_case_service.case_hash(case), attempts=2
            )

        async def fake_pack(crime, settings, qdrant):
            return pack_for("blhs_173")

        with mock.patch.object(gemini_client.httpx, "post", side_effect=fake_post_create), \
                mock.patch.object(trials_api, "create_case", fake_create), \
                mock.patch.object(trials_api, "load_pack_for_crime", fake_pack):
            resp = self.client.post("/api/trials", json={"crime_key": "blhs_173", "user_role": "ksv", "witness_count": 1})

        self.assertEqual(resp.status_code, 200)
        events = sse(resp)
        session_id = next(d["session_id"] for e, d in events if e == "session")
        state = next(d for e, d in reversed(events) if e == "state")

        # Verify actual trial_case_model saved on case row (bug fix)
        stored_case = next(iter(self.repo.cases.values()))
        self.assertEqual(stored_case["generation_model"], "gemini-case-pro")

        # Verify TRIAL_CALLS log kept all legacy keys and added "model"
        call_lines = [m for m in capture.messages if m.startswith("TRIAL_CALLS ")]
        self.assertEqual(len(call_lines), 1)
        logged_calls = json.loads(call_lines[0].split("TRIAL_CALLS ", 1)[1])
        self.assertEqual(len(logged_calls), 2)
        for item in logged_calls:
            for key in ("type", "slot", "attempt", "latency", "prompt", "output", "thinking", "cached", "accepted", "violations", "model"):
                self.assertIn(key, item)
            self.assertEqual(item["model"], "gemini-case-pro")

        # Verify llm_usage_events row has both attempts summed and trial_session_id populated
        rows = self.fake_db.inserted.get("llm_usage_events", [])
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["source"], "trial")
        self.assertEqual(rows[0]["path"], "trial_create")
        self.assertEqual(rows[0]["trial_session_id"], session_id)
        self.assertEqual(rows[0]["llm_calls"], 2)
        self.assertEqual(rows[0]["prompt_tokens"], 1400)
        self.assertEqual(rows[0]["output_tokens"], 300)
        self.assertEqual(rows[0]["thinking_tokens"], 100)
        self.assertIn("gemini-case-pro", rows[0]["by_model"])

        # 2) Turn with AI call (attempt 1 bad citation rejected, attempt 2 accepted) -> both counted
        turn_attempt = {"n": 0}

        def fake_post_turn(url, headers=None, json=None, timeout=None):
            turn_attempt["n"] += 1
            schema = (json or {}).get("generationConfig", {}).get("responseSchema", {})
            props = schema.get("properties", {})
            if "utterances" in props:
                speakers = props["utterances"]["items"]["properties"]["speaker_id"]["enum"]
                if turn_attempt["n"] == 1:
                    # Invalid invented citation -> rejected by Rule 9 guard -> triggers retry
                    out = {"utterances": [{"speaker_id": speakers[0], "text": "Theo Điều 999 BLHS."}], "new_facts": []}
                else:
                    out = {"utterances": [{"speaker_id": speakers[0], "text": "Khai mạc phiên tòa theo đúng thủ tục."}], "new_facts": []}
            elif "guilty" in props:
                out = GOOD_VERDICT
            elif "iv2" in props:
                out = GOOD_SUMMARY
            else:
                out = {"text": GOOD_TUYEN_AN}
            return _json_response({
                "candidates": [{"content": {"parts": [{"text": __import__("json").dumps(out, ensure_ascii=False)}]}, "finishReason": "STOP"}],
                "usageMetadata": {"promptTokenCount": 300, "candidatesTokenCount": 60, "thoughtsTokenCount": 0},
            })

        with mock.patch.object(gemini_client.httpx, "post", side_effect=fake_post_turn):
            turn_resp = self.client.post(
                f"/api/trials/{session_id}/turn",
                json={
                    "action": "advance",
                    "target_step": state["current_step"] + 1,
                    "expected_step": state["current_step"],
                    "expected_version": state["version"],
                },
            )
        self.assertEqual(turn_resp.status_code, 200)
        self.assertGreaterEqual(turn_attempt["n"], 2)
        rows = self.fake_db.inserted.get("llm_usage_events", [])
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[1]["trial_session_id"], session_id)
        self.assertEqual(rows[1]["path"], "trial_buffer")
        self.assertEqual(rows[1]["llm_calls"], turn_attempt["n"])
        self.assertEqual(rows[1]["prompt_tokens"], 300 * turn_attempt["n"])

        # 3) record_summary call goes through TrialCallRecorder -> gemini_client -> telemetry -> DB
        from app.services.trial_record_summary import summarise_record
        from app.services.trial_session_service import build_context

        case_row = self.repo.get_case(self.user_id, stored_case["id"])
        sess_row = self.repo.get_session(self.user_id, session_id)
        utts = self.repo.list_utterances(self.user_id, session_id)
        ctx = build_context(case_row, sess_row, utts, self.settings, trial_metrics.TrialCallRecorder())
        ctx.add("CHU_TOA", "Hỏi {BI_CAO} về hành vi phạm tội.", kind="speech")
        ctx.transcript[-1].step = 4
        ctx.add("KSV", "Trình bày luận tội theo hồ sơ vụ án.", kind="speech")
        ctx.transcript[-1].step = 6

        req_sum = telemetry.start_request(self.user_id, source="trial", trial_session_id=session_id)
        telemetry.set_path("trial_buffer")
        with mock.patch.object(
            gemini_client.httpx, "post",
            return_value=_json_response({
                "candidates": [{"content": {"parts": [{"text": json.dumps(GOOD_SUMMARY, ensure_ascii=False)}]}}],
                "usageMetadata": {"promptTokenCount": 420, "candidatesTokenCount": 85},
            }),
        ):
            asyncio.run(summarise_record(ctx))
        self.assertTrue(llm_usage_service.record_usage_event(self.fake_db, req_sum, "ok"))
        rows = self.fake_db.inserted.get("llm_usage_events", [])
        self.assertEqual(len(rows), 3)
        summary_calls = len(ctx.recorder.records)
        self.assertGreaterEqual(summary_calls, 1)
        self.assertEqual(rows[2]["trial_session_id"], session_id)
        self.assertEqual(rows[2]["llm_calls"], summary_calls)
        self.assertEqual(rows[2]["prompt_tokens"], 420 * summary_calls)
        self.assertEqual(rows[2]["output_tokens"], 85 * summary_calls)

        # 4) Zero-LLM student action (Chủ tọa procedural item) -> must NOT insert into llm_usage_events!
        self.fake_db.inserted.clear()
        with mock.patch.object(trials_api, "create_case", fake_create), \
                mock.patch.object(trials_api, "load_pack_for_crime", fake_pack), \
                mock.patch.object(gemini_client.httpx, "post", side_effect=fake_post_create):
            c_resp = self.client.post(
                "/api/trials", json={"crime_key": "blhs_173", "user_role": "chu_toa", "witness_count": 1}
            )
        c_events = sse(c_resp)
        c_sid = next(d["session_id"] for e, d in c_events if e == "session")
        c_state = next(d for e, d in reversed(c_events) if e == "state")
        before_count = len(self.fake_db.inserted.get("llm_usage_events", []))

        # Chủ tọa advance to step 2 + template procedural item -> 0 LLM calls -> no DB insert
        adv_resp = self.client.post(
            f"/api/trials/{c_sid}/turn",
            json={
                "action": "advance",
                "target_step": c_state["current_step"] + 1,
                "expected_step": c_state["current_step"],
                "expected_version": c_state["version"],
            },
        )
        self.assertEqual(adv_resp.status_code, 200)
        c_state2 = next(d for e, d in reversed(sse(adv_resp)) if e == "state")
        item_resp = self.client.post(
            f"/api/trials/{c_sid}/turn",
            json={
                "action": "item",
                "item": "khai_mac",
                "expected_step": c_state2["current_step"],
                "expected_version": c_state2["version"],
            },
        )
        self.assertEqual(item_resp.status_code, 200)
        self.assertEqual(len(self.fake_db.inserted.get("llm_usage_events", [])), before_count)

    def test_chat_and_trial_succeed_when_migration_0016_is_missing(self):
        self._patch_chat_and_notes_io()
        self.fake_db.error = APIError({"code": "42P01", "message": "relation llm_usage_events does not exist"})
        stream_queue = [
            _FakeStreamResponse([
                "data: " + json.dumps({
                    "candidates": [{"content": {"parts": [{"text": "Theo Điều 13 BLTTHS."}]}}],
                    "usageMetadata": {"promptTokenCount": 100, "candidatesTokenCount": 15},
                }),
            ]),
        ]

        async def fake_retrieve(*_a, **_k):
            return retrieval((BLTTHS_DOCUMENT, "13"))

        with mock.patch.object(
            chat_api, "rewrite_question",
            lambda q, *a, **k: __import__(
                "app.services.query_understanding_service", fromlist=["QueryUnderstandingResult"]
            ).QueryUnderstandingResult(rewritten_question=q, intent="legal_question"),
        ), mock.patch.object(gemini_client.httpx, "AsyncClient", lambda **kw: _FakeAsyncClient(stream_queue)), \
                mock.patch.object(rag_service, "retrieve_context", fake_retrieve):
            chat_resp = self.client.post("/api/chat/query", json={"question": "Điều 13 là gì?"})
        self.assertEqual(chat_resp.status_code, 200)
        self.assertIn("event: done", chat_resp.text)

        async def fake_pack(crime, settings, qdrant):
            return pack_for("blhs_173")

        async def fake_create(options, settings, qdrant, recorder, *, pack=None, **_):
            await recorder.call(
                settings, call_type="case_generation", slot="case", attempt=1,
                system_prompt="s", user_prompt="u", response_schema={"type": "OBJECT"},
                thinking_level="low", temperature=0.8,
            )
            case = valid_case_file(options)
            return trial_case_service.CaseCreation(
                case=case, pack=pack_for("blhs_173"), case_hash=trial_case_service.case_hash(case), attempts=1
            )

        with mock.patch.object(
            gemini_client.httpx, "post",
            return_value=_json_response({
                "candidates": [{"content": {"parts": [{"text": "{}"}]}}],
                "usageMetadata": {"promptTokenCount": 50, "candidatesTokenCount": 10},
            }),
        ), mock.patch.object(trials_api, "create_case", fake_create), \
                mock.patch.object(trials_api, "load_pack_for_crime", fake_pack):
            trial_resp = self.client.post(
                "/api/trials", json={"crime_key": "blhs_173", "user_role": "ksv", "witness_count": 1}
            )
        self.assertEqual(trial_resp.status_code, 200)
        self.assertIn("event: done", trial_resp.text)


if __name__ == "__main__":
    unittest.main()
