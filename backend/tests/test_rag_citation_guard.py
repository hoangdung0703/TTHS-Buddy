"""Rule 9 by (văn bản, Điều) pair for Chat and Vở ghi (app/services/rag_citation_guard.py,
docs/rule9-stream/THIET-KE.md). Cases in both directions: what must pass and what must be caught.
Pure functions, no network. The corpus cases at the end read ingestion/chunks.json and skip
without it."""
from __future__ import annotations

import json
import unittest
from pathlib import Path

from app.services import rag_citation_guard as guard
from app.services.trial_config import BLHS_DOCUMENT, BLTTHS_DOCUMENT

LTCTAND = "Luật Tổ chức TAND 2024.pdf"
TTLT_01 = "TTLT 01-2026.pdf"
ND_250 = "Nghị định 250-2025.pdf"
VERSIONS = {
    BLTTHS_DOCUMENT: "BLTTHS 2015 (số 101/2015/QH13, sửa đổi bổ sung 2021)",
    BLHS_DOCUMENT: "BLHS - Văn bản hợp nhất năm 2025",
    LTCTAND: "Luật Tổ chức Tòa án nhân dân số 34/2024/QH15 (sửa đổi, bổ sung đến 2025)",
    TTLT_01: "Thông tư liên tịch 01/2026/TTLT-VKSNDTC-BCA-BQP",
    ND_250: "Nghị định 250/2025/NĐ-CP",
}
CHUNKS_PATH = Path(__file__).resolve().parents[2] / "ingestion" / "chunks.json"


def p(document: str, dieu: str, text: str = "") -> dict:
    return {"source_document": document, "dieu_number": dieu, "law_version": VERSIONS[document],
            "dieu_title": None, "chunk_text": text or f"Điều {dieu}. Nội dung."}


def kinds(result: guard.CheckResult) -> tuple[list[str], list[str]]:
    return sorted(f.kind for f in result.hard), sorted(f.kind for f in result.soft)


class PairCheckTest(unittest.TestCase):
    def test_grounded_citation_with_law_name_passes(self):
        g = guard.grounding_from_payloads([p(BLTTHS_DOCUMENT, "13")])
        self.assertTrue(guard.check("Theo Điều 13 Bộ luật Tố tụng hình sự, người bị buộc tội ...", g).ok)

    def test_bare_mention_after_a_named_one_takes_its_law(self):
        g = guard.grounding_from_payloads([p(BLTTHS_DOCUMENT, "13"), p(LTCTAND, "13")])
        result = guard.check("Theo Điều 13 BLTTHS ... trái với nguyên tắc suy đoán vô tội (Điều 13).", g)
        self.assertEqual(kinds(result), ([], []))

    def test_core_pair_outside_grounding_that_corpus_has_is_supplementable(self):
        g = guard.grounding_from_payloads([p(BLTTHS_DOCUMENT, "13")])
        text = "gây khó khăn cho việc áp dụng Điều 298 BLTTHS năm 2015 về giới hạn xét xử"
        self.assertEqual(guard.ungrounded_core_pairs(text, g), [(BLTTHS_DOCUMENT, "298")])
        result = guard.check(text, g, {(BLTTHS_DOCUMENT, "298")})
        self.assertEqual(kinds(result), (["supplementable"], []))
        self.assertEqual(result.supplementable_pairs(), [(BLTTHS_DOCUMENT, "298")])
        self.assertEqual(result.hard_dieu_numbers(), ["298"])

    def test_core_pair_the_corpus_does_not_have_is_not_in_corpus(self):
        g = guard.grounding_from_payloads([p(BLTTHS_DOCUMENT, "13")])
        result = guard.check("Theo Điều 999 Bộ luật Tố tụng hình sự ...", g, set())
        self.assertEqual(kinds(result), (["not_in_corpus"], []))
        self.assertEqual(result.supplementable_pairs(), [])

    def test_same_number_in_the_other_code_that_exists_is_supplemented_and_marked(self):
        # Only BLTTHS 13 was given; "Điều 13 Bộ luật Hình sự" exists (another article entirely).
        # Measured 2026-12-02 (eval s1): the student asked about both, so forbidding it would block
        # a correct comparison. It is supplemented, marked so the retry names both titles.
        g = guard.grounding_from_payloads([p(BLTTHS_DOCUMENT, "13")])
        result = guard.check("Điều 13 Bộ luật Hình sự quy định ...", g, {(BLHS_DOCUMENT, "13")})
        self.assertEqual(kinds(result), (["supplementable_same_number"], []))
        self.assertEqual(result.supplementable_pairs(), [(BLHS_DOCUMENT, "13")])
        self.assertEqual(result.same_number_pairs(), [(BLHS_DOCUMENT, "13")])

    def test_right_number_wrong_code_that_does_not_exist_is_wrong_law(self):
        g = guard.grounding_from_payloads([p(BLTTHS_DOCUMENT, "456")])
        result = guard.check("Theo Điều 456 Bộ luật Hình sự, thủ tục rút gọn ...", g, set())
        self.assertEqual(kinds(result), (["wrong_law"], []))
        self.assertEqual(result.supplementable_pairs(), [])

    def test_cross_reference_keeps_the_law_named_inside_the_chunk(self):
        text = ("Điều 155. Chỉ được khởi tố vụ án hình sự về tội phạm quy định tại khoản 1 các điều 134, 135, "
                "136 của Bộ luật Hình sự khi có yêu cầu của bị hại")
        g = guard.grounding_from_payloads([p(BLTTHS_DOCUMENT, "155", text)])
        self.assertTrue(guard.check("tội cố ý gây thương tích tại khoản 1 Điều 134 Bộ luật Hình sự", g).ok)
        self.assertEqual(kinds(guard.check("Điều 134 Bộ luật Tố tụng hình sự", g)), (["wrong_law"], []))

    def test_cross_reference_without_law_belongs_to_the_chunks_own_code(self):
        g = guard.grounding_from_payloads([p(BLTTHS_DOCUMENT, "86", "Điều 86. Chứng cứ ... theo Điều 87 của Bộ luật này")])
        self.assertTrue(guard.check("Nguồn chứng cứ theo Điều 87 Bộ luật Tố tụng hình sự", g).ok)

    def test_line_wrapped_cross_reference_in_corpus_text_is_still_its_own_code(self):
        # Measured 2026-12-02 (eval p2): Điều 153 BLTTHS's text is wrapped as "Điều 164 của Bộ luật\nnày";
        # the parser stopped at the newline, read "luật" as another statute, and flagged Điều 164.
        text = "2. Cơ quan ... ra quyết định khởi tố vụ án hình sự trong trường hợp quy định tại Điều 164 của Bộ luật\nnày."
        g = guard.grounding_from_payloads([p(BLTTHS_DOCUMENT, "153", text)])
        self.assertTrue(guard.check("trong trường hợp quy định tại Điều 164 BLTTHS 2015", g, set()).ok)

    def test_dieu_luat_common_noun_is_not_another_statute(self):
        g = guard.grounding_from_payloads([p(BLHS_DOCUMENT, "21")])
        result = guard.check("(Điều 21 là điều luật quy định về tình trạng không có năng lực trách nhiệm hình sự)", g)
        self.assertEqual(kinds(result), ([], []))
        self.assertEqual(guard.cited_pairs("(Điều 21 là điều luật quy định ...)", [p(BLHS_DOCUMENT, "21")]),
                         {(BLHS_DOCUMENT, "21")})

    def test_lists_and_khoan_diem_prefixes_parse_per_number(self):
        g = guard.grounding_from_payloads([p(BLHS_DOCUMENT, "51"), p(BLHS_DOCUMENT, "52"), p(BLTTHS_DOCUMENT, "280")])
        self.assertTrue(guard.check("Áp dụng Điều 51, 52 Bộ luật Hình sự", g).ok)
        self.assertTrue(guard.check("điểm c khoản 1 Điều 280 Bộ luật Tố tụng hình sự", g).ok)
        self.assertEqual(kinds(guard.check("Áp dụng Điều 51, 53 Bộ luật Hình sự", g, set())), (["not_in_corpus"], []))

    def test_bare_number_nobody_gave_is_hard(self):
        g = guard.grounding_from_payloads([p(BLTTHS_DOCUMENT, "13")])
        self.assertEqual(kinds(guard.check("như quy định tại Điều 77.", g)), (["unknown_bare"], []))

    def test_bare_number_given_in_two_documents_is_soft(self):
        g = guard.grounding_from_payloads([p(BLTTHS_DOCUMENT, "13"), p(LTCTAND, "13")])
        result = guard.check("nguyên tắc tại Điều 13 rất quan trọng", g)
        self.assertTrue(result.ok)
        self.assertEqual(kinds(result), ([], ["ambiguous_law"]))

    def test_other_documents_are_soft_only(self):
        g = guard.grounding_from_payloads([p(TTLT_01, "6")])
        self.assertEqual(kinds(guard.check("Theo Điều 6 Thông tư liên tịch 01/2026/TTLT-VKSNDTC-BCA-BQP", g)), ([], []))
        result = guard.check("Theo Điều 40 Thông tư liên tịch 01/2026/TTLT-VKSNDTC-BCA-BQP", g)
        self.assertTrue(result.ok)
        self.assertEqual(kinds(result), ([], ["other_law_ungrounded"]))

    def test_same_finding_counted_once(self):
        g = guard.grounding_from_payloads([p(BLTTHS_DOCUMENT, "13")])
        result = guard.check("Điều 999 BLTTHS ... lại Điều 999 BLTTHS", g, set())
        self.assertEqual(len(result.hard), 1)


class ChipPairTest(unittest.TestCase):
    def test_chip_matches_the_cited_code_not_every_document_with_that_number(self):
        # Measured in pha 1 (t0): "Điều 13 Bộ luật Tố tụng Hình sự" also produced a chip for Điều 13
        # of Luật Tổ chức TAND, because chips were matched by number.
        payloads = [p(BLTTHS_DOCUMENT, "13"), p(LTCTAND, "13"), p(BLTTHS_DOCUMENT, "15")]
        cited = guard.cited_pairs("Theo Điều 13 Bộ luật Tố tụng Hình sự 2015, người bị buộc tội ...", payloads)
        self.assertEqual(cited, {(BLTTHS_DOCUMENT, "13")})

    def test_ambiguous_bare_number_gets_no_chip(self):
        payloads = [p(BLTTHS_DOCUMENT, "13"), p(LTCTAND, "13")]
        self.assertEqual(guard.cited_pairs("theo Điều 13.", payloads), set())

    def test_bare_number_of_one_given_document_gets_its_chip(self):
        payloads = [p(BLTTHS_DOCUMENT, "119"), p(LTCTAND, "13")]
        self.assertEqual(guard.cited_pairs("(theo khoản 1 Điều 119)", payloads), {(BLTTHS_DOCUMENT, "119")})

    def test_other_document_chip_is_picked_by_its_number_or_kind(self):
        payloads = [p(TTLT_01, "6"), p(ND_250, "6")]
        self.assertEqual(guard.cited_pairs("Theo Điều 6 Thông tư liên tịch 01/2026/TTLT-VKSNDTC-BCA-BQP", payloads),
                         {(TTLT_01, "6")})
        self.assertEqual(guard.cited_pairs("Theo Điều 6 Nghị định 250, Hội đồng ...", payloads), {(ND_250, "6")})
        self.assertEqual(guard.cited_pairs("Theo Điều 6 của văn bản hướng dẫn", payloads), set())

    def test_core_citation_never_matches_a_chunk_of_the_other_code(self):
        payloads = [p(BLTTHS_DOCUMENT, "298")]
        self.assertEqual(guard.cited_pairs("Điều 298 Bộ luật Hình sự", payloads), set())


class MaskTest(unittest.TestCase):
    PLACEHOLDER = "[X]"

    def test_masks_only_ungrounded_pairs(self):
        g = guard.grounding_from_payloads([p(BLTTHS_DOCUMENT, "13")])
        masked, count = guard.mask_unverified_citations(
            "Điều 412 BLTTHS quy định quyền bào chữa; Điều 13 BLTTHS là suy đoán vô tội.", g, self.PLACEHOLDER)
        self.assertEqual(count, 1)
        # Only the "Điều N" phrase is replaced (as the trial's mask and the old one did).
        self.assertTrue(masked.startswith("[X] BLTTHS quy định"))
        self.assertIn("Điều 13 BLTTHS", masked)

    def test_right_number_in_the_wrong_code_is_masked(self):
        # The number-only mask let this through because 13 was "allowed".
        g = guard.grounding_from_payloads([p(BLTTHS_DOCUMENT, "13")])
        masked, count = guard.mask_unverified_citations("Theo Điều 13 Bộ luật Hình sự ...", g, self.PLACEHOLDER)
        self.assertEqual(count, 1)
        self.assertNotIn("Điều 13", masked)

    def test_clean_passage_is_unchanged(self):
        g = guard.grounding_from_payloads([p(BLTTHS_DOCUMENT, "118")])
        text = "Thời hạn tạm giữ theo Điều 118 Bộ luật Tố tụng hình sự là 03 ngày."
        self.assertEqual(guard.mask_unverified_citations(text, g, self.PLACEHOLDER), (text, 0))


class PreviousAnswerGroundingTest(unittest.TestCase):
    def test_extend_text_takes_resolved_core_pairs(self):
        g = guard.Grounding().extend_text("Theo Điều 13 BLTTHS ... (Điều 13) và Điều 6 Thông tư 01/2026")
        self.assertEqual(g.pairs, {(BLTTHS_DOCUMENT, "13")})

    def test_core_document_for_law_version(self):
        self.assertEqual(guard.core_document_for_law_version(VERSIONS[BLTTHS_DOCUMENT]), BLTTHS_DOCUMENT)
        self.assertEqual(guard.core_document_for_law_version(VERSIONS[BLHS_DOCUMENT]), BLHS_DOCUMENT)
        self.assertIsNone(guard.core_document_for_law_version(VERSIONS[LTCTAND]))
        self.assertIsNone(guard.core_document_for_law_version(None))


@unittest.skipUnless(CHUNKS_PATH.exists(), "ingestion/chunks.json not on this machine")
class CorpusBasisTest(unittest.TestCase):
    """The Điều and quotes this module and its design doc rely on exist in the corpus as stated."""

    @classmethod
    def setUpClass(cls):
        chunks = json.loads(CHUNKS_PATH.read_text())
        cls.by_pair: dict[tuple[str, str], list[dict]] = {}
        for c in chunks:
            if c["source_type"] == "legal_text" and c["dieu_number"]:
                cls.by_pair.setdefault((c["source_document"], c["dieu_number"]), []).append(c)

    def title(self, document: str, dieu: str) -> str:
        return self.by_pair[(document, dieu)][0]["dieu_title"]

    def test_titles_used_in_the_design_doc(self):
        self.assertEqual(self.title(BLTTHS_DOCUMENT, "13"), "Suy đoán vô tội")
        self.assertEqual(self.title(BLTTHS_DOCUMENT, "298"), "Giới hạn của việc xét xử")
        self.assertEqual(self.title(BLHS_DOCUMENT, "368"), "Tội truy cứu trách nhiệm hình sự người không có tội")
        self.assertEqual(self.title(BLHS_DOCUMENT, "369"), "Tội không truy cứu trách nhiệm hình sự người có tội")
        # Same number, different article: why "Điều 298 BLHS" for BLTTHS 298 is wrong_law.
        self.assertNotEqual(self.title(BLHS_DOCUMENT, "298"), self.title(BLTTHS_DOCUMENT, "298"))

    def test_real_article_155_cross_references_blhs_pairs(self):
        chunks = self.by_pair[(BLTTHS_DOCUMENT, "155")]
        self.assertIn("khoản 1 các điều 134, 135, 136, 138, 139, 141, 143, 155 và 156 của Bộ luật Hình sự",
                      " ".join(" ".join(c["chunk_text"] for c in chunks).split()))
        g = guard.grounding_from_payloads(chunks)
        for dieu in ("134", "135", "136", "138", "139", "141", "143", "155", "156"):
            self.assertIn((BLHS_DOCUMENT, dieu), g.cross_refs)
        self.assertNotIn((BLTTHS_DOCUMENT, "134"), g.cross_refs)


if __name__ == "__main__":
    unittest.main()
