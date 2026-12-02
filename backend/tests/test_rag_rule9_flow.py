"""Rule 9 flow in Chat (rag_service.stream_answer_question) and Vở ghi (notes_ask_service) with a
fake model, fake retrieval and a fake corpus lookup - no Gemini, no Qdrant, no Supabase
(docs/rule9-stream/THIET-KE.md, pha 2). Checks: every legal answer is buffered (one answer_delta,
after the check); a hard finding gets ONE regeneration with the supplemented Điều in the context;
the status "Đang kiểm lại trích dẫn..." is sent while it runs; a second failure falls back; chips
match by (văn bản, Điều) pair, supplemented Điều included; every branch that shows generated law
is checked; the anonymised branch logs whether it was checked."""
from __future__ import annotations

import asyncio
import unittest
import uuid
from types import SimpleNamespace
from unittest import mock

from app.prompts.rag_prompts import (
    ANONYMIZATION_DISCLAIMER,
    ANONYMIZATION_LEAK_FALLBACK_ANSWER,
    RULE9_GRADING_FEEDBACK_FALLBACK,
    RULE9_VIOLATION_FALLBACK_ANSWER,
)
from app.services import notes_ask_service, rag_service
from app.services.rag_service import (
    STATUS_RECHECKING,
    RagAnswer,
    RetrievalResult,
    RetrievedChunk,
)
from app.services.rubric_grading_service import PositionalGradingResult
from app.services.scenario_service import ScenarioResult
from app.services.trial_config import BLHS_DOCUMENT, BLTTHS_DOCUMENT

LTCTAND = "Luật Tổ chức TAND 2024.pdf"
VERSIONS = {BLTTHS_DOCUMENT: "BLTTHS 2015 (số 101/2015/QH13, sửa đổi bổ sung 2021)",
            BLHS_DOCUMENT: "BLHS - Văn bản hợp nhất năm 2025",
            LTCTAND: "Luật Tổ chức Tòa án nhân dân số 34/2024/QH15"}
TITLES = {(BLTTHS_DOCUMENT, "13"): "Suy đoán vô tội", (BLTTHS_DOCUMENT, "15"): "Xác định sự thật của vụ án",
          (BLTTHS_DOCUMENT, "298"): "Giới hạn của việc xét xử", (LTCTAND, "13"): "Nguyên tắc",
          (BLHS_DOCUMENT, "298"): "Tội vi phạm quy định về xây dựng"}
SETTINGS = SimpleNamespace(gemini_chat_model="fake", resolved_complex_chat_model="fake-complex",
                           qdrant_collection="c")
QUESTION = "Câu hỏi mẫu về nguyên tắc tố tụng"


def chunk(document: str, dieu: str) -> RetrievedChunk:
    return RetrievedChunk(point_id=f"{document}:{dieu}", score=0.9, is_exact_match=False, payload={
        "source_type": "legal_text", "source_document": document, "law_version": VERSIONS[document],
        "dieu_number": dieu, "dieu_title": TITLES.get((document, dieu)), "khoan_number": None,
        "chunk_text": f"Điều {dieu}. {TITLES.get((document, dieu), 'Nội dung')}."})


# The fake corpus: what the exact lookup finds.
CORPUS = {key: [chunk(*key)] for key in TITLES}


def retrieval(*keys: tuple[str, str]) -> RetrievalResult:
    legal = [chunk(*key) for key in keys]
    blocks = [rag_service._legal_context_block(c.payload) for c in legal] + ["[TÀI LIỆU HỌC THUẬT - x]\nĐiều 298."]
    return RetrievalResult(context_blocks=blocks, legal_primary=legal, legal_related=[], all_retrieved=legal,
                           used_academic_reference=True)


class FakeModel:
    """Answers in order from `answers`; records every (system_prompt, user_prompt)."""

    def __init__(self, *answers: str):
        self.answers = list(answers)
        self.calls: list[tuple[str, str]] = []

    async def stream(self, system_prompt, user_prompt, settings, **_):
        self.calls.append((system_prompt, user_prompt))
        yield self.answers.pop(0)

    def sync(self, system_prompt, user_prompt, settings, **_):
        self.calls.append((system_prompt, user_prompt))
        return self.answers.pop(0)


class FlowCase(unittest.TestCase):
    def setUp(self):
        self.lookups: list[tuple[str, str]] = []

        def exact(client, collection, dieu, document):
            self.lookups.append((document, dieu))
            return CORPUS.get((document, dieu), [])

        patches = [
            mock.patch.object(rag_service, "_retrieve_legal_exact", exact),
            mock.patch.object(rag_service, "_build_suggested_followups", lambda *a, **k: []),
            mock.patch.object(rag_service, "_retrieve_repealed_dieu", lambda *a, **k: None),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def run_chat(self, model: FakeModel, retrieved: RetrievalResult | None = None, **kwargs):
        result = RagAnswer(answer="", citations=[], related_articles=[], suggested_followups=[], is_fallback=False,
                           retrieved_chunks=[], used_academic_reference=False)

        async def fake_retrieve(*_a, **_k):
            return retrieved

        async def fake_retrieve_sub(questions, *_a, **_k):
            return [retrieved for _ in questions]

        async def go():
            events = []
            with mock.patch.object(rag_service, "stream_generate_answer", model.stream), \
                    mock.patch.object(rag_service, "generate_answer", model.sync), \
                    mock.patch.object(rag_service, "retrieve_context", fake_retrieve), \
                    mock.patch.object(rag_service, "retrieve_context_for_subquestions", fake_retrieve_sub):
                async for name, payload in rag_service.stream_answer_question(
                    kwargs.pop("question", QUESTION), uuid.uuid4(), SETTINGS, None, result, **kwargs
                ):
                    events.append((name, payload))
            return events

        return asyncio.run(go()), result

    @staticmethod
    def names(events) -> list[str]:
        return [n for n, _ in events]

    @staticmethod
    def statuses(events) -> list[str]:
        return [p.message for n, p in events if n == "status"]

    @staticmethod
    def answer(events) -> str:
        return "".join(p.delta for n, p in events if n == "answer_delta")

    @staticmethod
    def chips(events) -> list[tuple[str | None, str]]:
        return [(c.law_version, c.dieu_number) for n, p in events if n == "citations" for c in p.citations]


class SingleQuestionTest(FlowCase):
    def test_clean_answer_is_sent_once_after_the_check_with_pair_chips(self):
        model = FakeModel("Theo Điều 13 Bộ luật Tố tụng hình sự, người bị buộc tội được coi là không có tội.")
        events, result = self.run_chat(model, retrieval((BLTTHS_DOCUMENT, "13"), (LTCTAND, "13")))
        self.assertEqual(self.names(events).count("answer_delta"), 1)
        self.assertLess(self.names(events).index("status"), self.names(events).index("answer_delta"))
        self.assertNotIn(STATUS_RECHECKING, self.statuses(events))
        # Only the BLTTHS chip: the Luật Tổ chức TAND Điều 13 chip of pha 1's t0 is gone.
        self.assertEqual(self.chips(events), [(VERSIONS[BLTTHS_DOCUMENT], "13")])
        self.assertEqual(result.rule9_ungrounded_dieu_numbers, [])
        self.assertFalse(result.is_fallback)
        self.assertEqual(len(model.calls), 1)

    def test_answer_without_academic_reference_is_buffered_too(self):
        r = retrieval((BLTTHS_DOCUMENT, "13"))
        r.used_academic_reference = False
        r.context_blocks = r.context_blocks[:1]
        events, _ = self.run_chat(FakeModel("Phần một. Theo Điều 13 BLTTHS ..."), r)
        self.assertEqual(self.names(events).count("answer_delta"), 1)
        self.assertIn(rag_service.STATUS_CROSS_CHECKING, self.statuses(events))

    def test_supplementable_dieu_is_added_and_the_answer_rescued(self):
        model = FakeModel(
            "Theo Điều 13 BLTTHS ... và Điều 298 BLTTHS về giới hạn xét xử.",
            "Theo Điều 13 Bộ luật Tố tụng hình sự ... và Điều 298 Bộ luật Tố tụng hình sự về giới hạn của việc xét xử.",
        )
        events, result = self.run_chat(model, retrieval((BLTTHS_DOCUMENT, "13")))
        self.assertEqual(len(model.calls), 2)
        retry_system, retry_user = model.calls[1]
        self.assertIn("Điều 298 BLTTHS (Giới hạn của việc xét xử)", retry_system)
        self.assertIn("[QUY ĐỊNH PHÁP LUẬT - Điều 298 Giới hạn của việc xét xử", retry_user)
        # The supplemented block sits with the legal blocks, ahead of the academic one.
        self.assertLess(retry_user.index("Điều 298 Giới hạn"), retry_user.index("TÀI LIỆU HỌC THUẬT"))
        self.assertIn(STATUS_RECHECKING, self.statuses(events))
        self.assertIn("giới hạn của việc xét xử", self.answer(events))
        # The supplemented Điều is a chip like a retrieved one.
        self.assertEqual(sorted(d for _, d in self.chips(events)), ["13", "298"])
        self.assertEqual(result.rule9_ungrounded_dieu_numbers, ["298"])
        self.assertFalse(result.is_fallback)

    def test_recheck_status_comes_before_the_answer(self):
        model = FakeModel("Điều 298 BLTTHS ...", "Điều 13 BLTTHS ...")
        events, _ = self.run_chat(model, retrieval((BLTTHS_DOCUMENT, "13")))
        order = [(n, getattr(p, "message", None)) for n, p in events]
        self.assertLess(order.index(("status", STATUS_RECHECKING)), self.names(events).index("answer_delta"))

    def test_second_failure_falls_back_and_never_regenerates_twice(self):
        model = FakeModel("Điều 999 BLTTHS quy định ...", "Vẫn là Điều 998 BLTTHS ...", "unused")
        events, result = self.run_chat(model, retrieval((BLTTHS_DOCUMENT, "13")))
        self.assertEqual(len(model.calls), 2)
        self.assertEqual(self.answer(events), RULE9_VIOLATION_FALLBACK_ANSWER)
        self.assertTrue(result.is_fallback)
        self.assertEqual(result.rule9_ungrounded_dieu_numbers, ["999"])
        self.assertEqual(self.chips(events), [])

    def test_dieu_not_in_corpus_is_forbidden_not_supplemented(self):
        model = FakeModel("Điều 999 BLTTHS quy định ...", "Theo Điều 13 BLTTHS ...")
        events, result = self.run_chat(model, retrieval((BLTTHS_DOCUMENT, "13")))
        retry_system, retry_user = model.calls[1]
        self.assertIn("Không được nêu: Điều 999 BLTTHS", retry_system)
        self.assertNotIn("Đã bổ sung", retry_system)
        self.assertNotIn("Điều 999", retry_user)
        self.assertFalse(result.is_fallback)

    def test_same_number_other_code_is_supplemented_with_both_titles_named(self):
        model = FakeModel("Theo Điều 298 Bộ luật Hình sự, Tòa án xét xử ...",
                          "Theo Điều 298 Bộ luật Tố tụng hình sự, Tòa án xét xử ...")
        events, result = self.run_chat(model, retrieval((BLTTHS_DOCUMENT, "298")))
        retry_system, retry_user = model.calls[1]
        self.assertIn("Tội vi phạm quy định về xây dựng", retry_user)
        self.assertIn("Điều 298 BLHS (Tội vi phạm quy định về xây dựng) - khác với Điều 298 BLTTHS", retry_system)
        # The model corrected the code: only the BLTTHS chip, not the supplemented BLHS one.
        self.assertEqual(self.chips(events), [(VERSIONS[BLTTHS_DOCUMENT], "298")])
        self.assertFalse(result.is_fallback)

    def test_wrong_code_the_corpus_lacks_is_forbidden(self):
        model = FakeModel("Theo Điều 15 Bộ luật Hình sự ...", "Theo Điều 15 Bộ luật Tố tụng hình sự ...")
        events, result = self.run_chat(model, retrieval((BLTTHS_DOCUMENT, "15")))
        self.assertIn("Không được nêu: Điều 15 BLHS", model.calls[1][0])
        self.assertEqual(self.chips(events), [(VERSIONS[BLTTHS_DOCUMENT], "15")])
        self.assertFalse(result.is_fallback)

    def test_partial_refusal_is_still_checked(self):
        # Measured 2026-12-02 (eval s1): an answer that refuses one part but cites law in another
        # used to skip rule 9 because it contains the refusal phrase.
        partial = ("1. Theo Điều 13 BLTTHS ... 2. Xin lỗi, tôi không tìm thấy nội dung liên quan ... "
                   "Điều 999 BLTTHS không tồn tại.")
        model = FakeModel(partial, "1. Theo Điều 13 BLTTHS ... 2. Xin lỗi, tôi không tìm thấy nội dung liên quan.")
        events, result = self.run_chat(model, retrieval((BLTTHS_DOCUMENT, "13")))
        self.assertEqual(len(model.calls), 2)
        self.assertEqual(result.rule9_ungrounded_dieu_numbers, ["999"])
        self.assertNotIn("999", self.answer(events))

    def test_failed_regeneration_call_fails_closed(self):
        class Broken(FakeModel):
            async def stream(self, system_prompt, user_prompt, settings, **_):
                self.calls.append((system_prompt, user_prompt))
                if len(self.calls) == 2:
                    raise RuntimeError("model unavailable")
                yield self.answers.pop(0)

        events, result = self.run_chat(Broken("Điều 999 BLTTHS ..."), retrieval((BLTTHS_DOCUMENT, "13")))
        self.assertEqual(self.answer(events), RULE9_VIOLATION_FALLBACK_ANSWER)
        self.assertTrue(result.is_fallback)

    def test_refusal_is_not_checked(self):
        events, result = self.run_chat(FakeModel(rag_service.FALLBACK_ANSWER), retrieval((BLTTHS_DOCUMENT, "13")))
        self.assertIsNone(result.rule9_ungrounded_dieu_numbers)
        self.assertTrue(result.is_fallback)


class AnonymisedTest(FlowCase):
    def kwargs(self):
        return {"needs_anonymization": True, "anonymized_names": ["Nguyễn Văn Thật"]}

    def test_anonymised_answer_is_rule9_checked_and_logged_as_checked(self):
        model = FakeModel("A phạm tội; Điều 298 BLTTHS ...", "A phạm tội; Điều 13 BLTTHS ...")
        events, result = self.run_chat(model, retrieval((BLTTHS_DOCUMENT, "13")), **self.kwargs())
        self.assertEqual(len(model.calls), 2)
        self.assertEqual(result.rule9_ungrounded_dieu_numbers, ["298"])
        self.assertTrue(self.answer(events).endswith(ANONYMIZATION_DISCLAIMER))

    def test_clean_anonymised_answer_records_an_empty_check(self):
        _, result = self.run_chat(FakeModel("A ... Điều 13 BLTTHS ..."), retrieval((BLTTHS_DOCUMENT, "13")),
                                  **self.kwargs())
        self.assertEqual(result.rule9_ungrounded_dieu_numbers, [])

    def test_leak_is_replaced_and_logged_as_not_checked(self):
        events, result = self.run_chat(FakeModel("Nguyễn Văn Thật ... Điều 999 BLTTHS"),
                                       retrieval((BLTTHS_DOCUMENT, "13")), **self.kwargs())
        self.assertEqual(self.answer(events), ANONYMIZATION_LEAK_FALLBACK_ANSWER)
        self.assertIsNone(result.rule9_ungrounded_dieu_numbers)

    def test_regeneration_that_leaks_falls_back(self):
        model = FakeModel("A ... Điều 298 BLTTHS", "Nguyễn Văn Thật ... Điều 13 BLTTHS")
        events, result = self.run_chat(model, retrieval((BLTTHS_DOCUMENT, "13")), **self.kwargs())
        self.assertEqual(self.answer(events), RULE9_VIOLATION_FALLBACK_ANSWER)
        self.assertNotIn("Nguyễn Văn Thật", self.answer(events))


class MultipartTest(FlowCase):
    def test_multipart_supplement_reaches_every_part_and_is_rescued(self):
        model = FakeModel("PHẦN 1: Điều 13 BLTTHS. PHẦN 2: Điều 15 BLTTHS.",
                          "PHẦN 1: Điều 13 BLTTHS. PHẦN 2: Điều 15 Bộ luật Tố tụng hình sự.")
        events, result = self.run_chat(model, retrieval((BLTTHS_DOCUMENT, "13")),
                                       sub_questions=["câu một", "câu hai"])
        self.assertEqual(len(model.calls), 2)
        self.assertEqual(model.calls[1][1].count("Điều 15 Xác định sự thật"), 2)
        self.assertEqual(sorted(d for _, d in self.chips(events)), ["13", "15"])
        self.assertEqual(result.rule9_ungrounded_dieu_numbers, ["15"])
        self.assertEqual(result.multipart_missing_parts, [])

    def test_multipart_regeneration_missing_a_part_still_fails_closed(self):
        model = FakeModel("PHẦN 1: Điều 15 BLTTHS. PHẦN 2: x", "PHẦN 1: Điều 13 BLTTHS.")
        events, result = self.run_chat(model, retrieval((BLTTHS_DOCUMENT, "13")),
                                       sub_questions=["câu một", "câu hai"])
        self.assertEqual(self.answer(events), RULE9_VIOLATION_FALLBACK_ANSWER)
        self.assertEqual(result.multipart_missing_parts, [2])


class ConversationalBranchTest(FlowCase):
    LAST = {"answer": "Theo Điều 13 Bộ luật Tố tụng hình sự, ... (Điều 13).",
            "citations": [{"dieu_number": "13", "dieu_title": "Suy đoán vô tội", "law_version": VERSIONS[BLTTHS_DOCUMENT]},
                          {"dieu_number": "13", "dieu_title": "Nguyên tắc", "law_version": VERSIONS[LTCTAND]}]}

    def test_summary_that_adds_a_dieu_is_regenerated(self):
        model = FakeModel("Tóm tắt: Điều 13 BLTTHS và Điều 298 BLTTHS.", "Tóm tắt: Điều 13 BLTTHS.")
        events, result = self.run_chat(model, intent="summarize_previous", last_turn=self.LAST)
        self.assertEqual(len(model.calls), 2)
        self.assertIn("câu trả lời gốc", model.calls[1][0])
        self.assertEqual(self.answer(events), "Tóm tắt: Điều 13 BLTTHS.")
        self.assertEqual(result.rule9_ungrounded_dieu_numbers, ["298"])
        # Previous chips filtered by pair: the Luật Tổ chức TAND chip does not survive.
        self.assertEqual(self.chips(events), [(VERSIONS[BLTTHS_DOCUMENT], "13")])

    def test_explain_simpler_that_keeps_adding_falls_back_to_the_original_answer(self):
        model = FakeModel("Dễ hiểu: Điều 298 BLTTHS ...", "Dễ hiểu: vẫn Điều 298 BLTTHS ...")
        events, result = self.run_chat(model, intent="explain_simpler", last_turn=self.LAST)
        self.assertEqual(self.answer(events), self.LAST["answer"])
        self.assertFalse(result.is_fallback)
        self.assertIn(STATUS_RECHECKING, self.statuses(events))

    def test_clean_rewrite_needs_one_call(self):
        model = FakeModel("Ngắn gọn: Điều 13 Bộ luật Tố tụng hình sự.")
        _, result = self.run_chat(model, intent="summarize_previous", last_turn=self.LAST)
        self.assertEqual(len(model.calls), 1)
        self.assertEqual(result.rule9_ungrounded_dieu_numbers, [])

    def test_scenario_citing_a_dieu_the_conversation_never_did_falls_back(self):
        calls = []

        def fake_scenario(recent_turns, question, settings, system_addendum=""):
            calls.append(system_addendum)
            return ScenarioResult(scenario="A bị khởi tố theo Điều 999 BLTTHS.", key_points=["ý 1"])

        with mock.patch.object(rag_service, "generate_scenario", fake_scenario):
            events, result = self.run_chat(FakeModel(), intent="request_scenario",
                                           recent_turns=[{"question": "q", "answer": self.LAST["answer"]}])
        self.assertEqual(len(calls), 2)
        self.assertEqual(self.answer(events), rag_service.NO_SCENARIO_CONTEXT_MESSAGE)
        self.assertIsNone(result.scenario_key_points)
        self.assertEqual(result.rule9_ungrounded_dieu_numbers, ["999"])

    def test_scenario_key_points_are_checked_too(self):
        outputs = [ScenarioResult(scenario="Tình huống.", key_points=["Áp dụng Điều 298 BLTTHS"]),
                   ScenarioResult(scenario="Tình huống.", key_points=["Áp dụng Điều 13 BLTTHS"])]
        with mock.patch.object(rag_service, "generate_scenario", lambda *a, **k: outputs.pop(0)):
            events, result = self.run_chat(FakeModel(), intent="request_scenario",
                                           recent_turns=[{"question": "q", "answer": self.LAST["answer"]}])
        self.assertEqual(result.scenario_key_points, ["Áp dụng Điều 13 BLTTHS"])
        self.assertEqual(self.answer(events), "Tình huống.")

    def test_grading_feedback_with_ungrounded_dieu_gets_fixed_feedback_and_keeps_points(self):
        graded = PositionalGradingResult(matched=["ý 1"], missing=["ý 2"], feedback="Bạn nên nêu Điều 999 BLTTHS.",
                                         missing_points_display=["ý 2"])
        last = {"answer": "Tình huống về Điều 13 BLTTHS.", "scenario_key_points": ["ý 1", "ý 2"]}
        with mock.patch.object(rag_service, "grade_scenario_answer", lambda *a, **k: graded):
            events, result = self.run_chat(FakeModel(), intent="answer_evaluation", last_turn=last,
                                           question="Bài làm của sinh viên")
        self.assertEqual(self.answer(events), RULE9_GRADING_FEEDBACK_FALLBACK)
        grading = [p for n, p in events if n == "grading_result"][0]
        self.assertEqual((grading.matched_points, grading.missing_points), (["ý 1"], ["ý 2"]))
        self.assertIsNone(grading.missing_points_display)
        self.assertEqual(result.rule9_ungrounded_dieu_numbers, ["999"])


class NotesTest(FlowCase):
    def run_notes(self, model: FakeModel, retrieved: RetrievalResult, passage: str):
        result = RagAnswer(answer="", citations=[], related_articles=[], suggested_followups=[], is_fallback=False,
                           retrieved_chunks=[], used_academic_reference=False)

        async def fake_retrieve(*_a, **_k):
            return retrieved

        async def go():
            events = []
            with mock.patch.object(rag_service, "stream_generate_answer", model.stream), \
                    mock.patch.object(notes_ask_service, "retrieve_context", fake_retrieve):
                async for name, payload in notes_ask_service.stream_answer_about_passage(
                    QUESTION, passage, uuid.uuid4(), SETTINGS, None, result
                ):
                    events.append((name, payload))
            return events

        return asyncio.run(go()), result

    def test_passage_wrong_code_is_masked_before_the_prompt(self):
        model = FakeModel("Đoạn bạn chọn đúng với Điều 13 BLTTHS.")
        events, _ = self.run_notes(model, retrieval((BLTTHS_DOCUMENT, "13")),
                                   "Theo Điều 13 Bộ luật Hình sự, bị cáo được coi là vô tội.")
        self.assertNotIn("Điều 13 Bộ luật Hình sự", model.calls[0][1])
        self.assertIn(rag_service.UNVERIFIED_PASSAGE_DIEU_PLACEHOLDER, model.calls[0][1])

    def test_notes_answer_is_rescued_by_supplement(self):
        model = FakeModel("Đoạn này sai, xem Điều 298 BLTTHS.", "Đoạn này sai, xem Điều 298 Bộ luật Tố tụng hình sự.")
        events, result = self.run_notes(model, retrieval((BLTTHS_DOCUMENT, "13")), "Một đoạn ghi chép.")
        self.assertEqual(len(model.calls), 2)
        self.assertIn(STATUS_RECHECKING, self.statuses(events))
        self.assertEqual(self.chips(events), [(VERSIONS[BLTTHS_DOCUMENT], "298")])
        self.assertEqual(result.rule9_ungrounded_dieu_numbers, ["298"])
        self.assertFalse(result.is_fallback)

    def test_notes_second_failure_falls_back(self):
        model = FakeModel("Điều 999 BLTTHS.", "Điều 998 BLTTHS.")
        events, result = self.run_notes(model, retrieval((BLTTHS_DOCUMENT, "13")), "Một đoạn ghi chép.")
        self.assertEqual(self.answer(events), RULE9_VIOLATION_FALLBACK_ANSWER)
        self.assertTrue(result.is_fallback)


if __name__ == "__main__":
    unittest.main()
