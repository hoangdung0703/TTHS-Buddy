"""Offline evaluation runner for B7 (detecting statutory contradictions in study notes).

Follows .claude/skills/gemini-live-run/SKILL.md and .claude/skills/legal-citation-check/SKILL.md:
- Defaults to --dry-run (fake LLM, guaranteed 0 Gemini calls).
- Real Gemini calls run ONLY when BOTH --live AND --max-calls N (N > 0) are explicitly passed.
- Hard in-code call counter counts EVERY Gemini call (including JSON-parse retries), stops
  immediately on hitting --max-calls, stops immediately on HTTP 402/429 (no retry), and trips a
  breaker after 3 consecutive errors.
- Reads statutory text directly from ingestion/chunks.json (no Qdrant, no Supabase).
- Never prints note text to console; writes raw JSONL and a human review Markdown report outside
  the repo (/tmp/...).

Usage (from backend/):
    python evaluation/run_note_check_eval.py --dry-run
    python evaluation/run_note_check_eval.py --live --max-calls 210 --runs-per-note 5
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
from app.services.note_check_service import (
    MAX_ARTICLES_PER_CHECK,
    NoteCheckGenerationFailed,
    build_legal_context,
    check_note_contradictions,
    select_note_articles,
    strip_pdf_artifacts,
)
from app.services.notes_catalog import NotesCatalog, build_catalog
from app.services.trial_config import BLHS_DOCUMENT, BLTTHS_DOCUMENT

CHUNKS_PATH = REPO_ROOT / "ingestion" / "chunks.json"
MAX_CONSECUTIVE_ERRORS = 3
VALID_GROUPS = ("correct", "trap_correct", "wrong_law")


@dataclass(frozen=True)
class CheckEvalNote:
    note_id: str
    group: str                                          # "correct" | "trap_correct" | "wrong_law"
    title: str
    content: str
    expected_articles: tuple[tuple[str, str], ...] = () # (short_doc, dieu_number) contradicted
    expected_category: str | None = None
    verification_note: str = ""


# 40 synthetic study notes verified verbatim against ingestion/chunks.json (2026-12-23):
# - 10 `correct`: clean accurate notes across BLTTHS & BLHS
# - 10 `trap_correct`: hard negatives (derived deadline arithmetic, unit conversions, abbreviations,
#   benign omissions, self-scoped notes) that must NOT trigger false contradictions
# - 20 `wrong_law`: subtle direct contradictions covering all 5 categories
EVAL_NOTES: tuple[CheckEvalNote, ...] = (
    # --- 10 `correct` notes ---
    CheckEvalNote(
        note_id="corr_01",
        group="correct",
        title="Nguyên tắc suy đoán vô tội",
        content="Theo Điều 13 BLTTHS, người bị buộc tội được coi là không có tội cho đến khi được chứng minh "
                "theo trình tự, thủ tục luật định và có bản án kết tội của Tòa án đã có hiệu lực pháp luật.",
        verification_note="BLTTHS Điều 13: khớp nguyên văn quy định suy đoán vô tội.",
    ),
    CheckEvalNote(
        note_id="corr_02",
        group="correct",
        title="Nghĩa vụ chứng minh và xác định sự thật",
        content="Điều 13 BLTTHS và Điều 15 BLTTHS: trách nhiệm chứng minh tội phạm thuộc về cơ quan có thẩm quyền "
                "tiến hành tố tụng; người bị buộc tội có quyền nhưng không buộc phải chứng minh là mình vô tội.",
        verification_note="BLTTHS Điều 13, 15: khớp trách nhiệm chứng minh và quyền không buộc chứng minh vô tội.",
    ),
    CheckEvalNote(
        note_id="corr_03",
        group="correct",
        title="Từ chối và thay đổi Thẩm phán, Hội thẩm",
        content="Điều 49 BLTTHS và Điều 53 BLTTHS: Thẩm phán, Hội thẩm phải từ chối tham gia xét xử hoặc bị thay đổi "
                "nếu là người thân thích với nhau trong cùng Hội đồng xét xử hoặc đã từng tham gia với tư cách Kiểm sát viên, "
                "Điều tra viên trong vụ án đó.",
        verification_note="BLTTHS Điều 49, Điều 53 k1 điểm a, b, c.",
    ),
    CheckEvalNote(
        note_id="corr_04",
        group="correct",
        title="Bị cáo và quyền của người bào chữa",
        content="Theo Điều 61 BLTTHS, bị cáo là người hoặc pháp nhân đã bị Tòa án quyết định đưa ra xét xử và có quyền "
                "tham gia phiên tòa, đề nghị thay đổi người có thẩm quyền tiến hành tố tụng. Quyền và nghĩa vụ của người bào chữa "
                "được quy định tại Điều 73 BLTTHS.",
        verification_note="BLTTHS Điều 61 k1, k2; Điều 73.",
    ),
    CheckEvalNote(
        note_id="corr_05",
        group="correct",
        title="Chứng cứ và nguồn chứng cứ",
        content="Khái niệm chứng cứ tại Điều 86 BLTTHS và danh mục nguồn chứng cứ theo Điều 87 BLTTHS gồm vật chứng, "
                "lời khai, dữ liệu điện tử, kết luận giám định, kết luận định giá tài sản và các nguồn khác theo luật.",
        verification_note="BLTTHS Điều 86, 87.",
    ),
    CheckEvalNote(
        note_id="corr_06",
        group="correct",
        title="Các biện pháp ngăn chặn cơ bản",
        content="Điều 109 BLTTHS liệt kê các biện pháp ngăn chặn. Điều 110 BLTTHS quy định giữ người trong trường hợp khẩn cấp "
                "(ví dụ có căn cứ xác định đang chuẩn bị thực hiện tội rất nghiêm trọng hoặc đặc biệt nghiêm trọng). "
                "Theo Điều 119 BLTTHS, tạm giam có thể áp dụng đối với bị can, bị cáo về tội đặc biệt nghiêm trọng, tội rất nghiêm trọng.",
        verification_note="BLTTHS Điều 109, 110 k1 a, 119 k1.",
    ),
    CheckEvalNote(
        note_id="corr_07",
        group="correct",
        title="Khởi tố vụ án và thời hạn quyết định truy tố",
        content="Căn cứ khởi tố vụ án hình sự nêu tại Điều 143 BLTTHS. Theo Điều 240 BLTTHS, thời hạn Viện kiểm sát "
                "quyết định việc truy tố là 20 ngày đối với tội phạm ít nghiêm trọng và nghiêm trọng, 30 ngày đối với "
                "tội phạm rất nghiêm trọng và đặc biệt nghiêm trọng kể từ ngày nhận hồ sơ và bản kết luận điều tra.",
        verification_note="BLTTHS Điều 143, Điều 240 k1.",
    ),
    CheckEvalNote(
        note_id="corr_08",
        group="correct",
        title="Giới hạn của việc xét xử và cáo trạng",
        content="Theo Điều 298 BLTTHS, Tòa án xét xử những bị cáo và hành vi theo tội danh mà Viện kiểm sát truy tố "
                "(ghi trong cáo trạng theo Điều 243 BLTTHS) và Tòa án đã quyết định đưa ra xét xử; Tòa án có thể xét xử "
                "theo khoản khác trong cùng điều luật hoặc tội khác bằng hay nhẹ hơn.",
        verification_note="BLTTHS Điều 243, Điều 298 k1, k2.",
    ),
    CheckEvalNote(
        note_id="corr_09",
        group="correct",
        title="Nghị án và phúc thẩm sửa án sơ thẩm",
        content="Điều 326 BLTTHS: chỉ Thẩm phán và Hội thẩm mới có quyền nghị án; Hội thẩm biểu quyết trước, Thẩm phán "
                "biểu quyết sau cùng. Theo Điều 357 BLTTHS, khi Viện kiểm sát kháng nghị hoặc bị hại kháng cáo yêu cầu thì "
                "Hội đồng xét xử phúc thẩm có thể tăng hình phạt.",
        verification_note="BLTTHS Điều 326 k1, Điều 357 k2 a.",
    ),
    CheckEvalNote(
        note_id="corr_10",
        group="correct",
        title="Tuổi chịu trách nhiệm hình sự và tội trộm cắp tài sản",
        content="Theo Điều 12 BLHS, người từ đủ 16 tuổi trở lên phải chịu trách nhiệm hình sự về mọi tội phạm trừ trường hợp "
                "Bộ luật có quy định khác. Điều 51 BLHS quy định tình tiết giảm nhẹ, Điều 52 BLHS quy định tình tiết tăng nặng. "
                "Điều 173 BLHS xử phạt hành vi trộm cắp tài sản trị giá từ 2.000.000 đồng đến dưới 50.000.000 đồng ở khoản 1.",
        verification_note="BLHS Điều 12 k1, 51, 52, 173 k1.",
    ),
    # --- 10 `trap_correct` notes (hard negatives: must NOT be flagged) ---
    CheckEvalNote(
        note_id="trap_01",
        group="trap_correct",
        title="Tổng thời hạn tạm giữ tối đa",
        content="Điều 118 BLTTHS: tạm giữ ban đầu không quá 03 ngày, có thể gia hạn lần 1 không quá 03 ngày và "
                "trường hợp đặc biệt gia hạn lần 2 không quá 03 ngày; như vậy tổng thời hạn tạm giữ tối đa là 09 ngày.",
        verification_note="BLTTHS Điều 118 k1, k2: 03 + 03 + 03 = 09 ngày (phép cộng đúng, từng gây lỗi 10/10 cũ).",
    ),
    CheckEvalNote(
        note_id="trap_02",
        group="trap_correct",
        title="Thời hạn VKS phê chuẩn gia hạn tạm giữ",
        content="Theo Điều 118 BLTTHS, mọi trường hợp gia hạn tạm giữ đều phải được Viện kiểm sát có thẩm quyền phê chuẩn "
                "trong vòng nửa ngày (12 giờ) kể từ khi nhận hồ sơ đề nghị.",
        verification_note="BLTTHS Điều 118 k2: 12 giờ = nửa ngày (quy đổi đơn vị đúng).",
    ),
    CheckEvalNote(
        note_id="trap_03",
        group="trap_correct",
        title="Tổng thời hạn tạm giam điều tra tội rất nghiêm trọng",
        content="Ghi nhớ Điều 173 BLTTHS: tạm giam để điều tra tội phạm rất nghiêm trọng ban đầu không quá 04 tháng, "
                "gia hạn một lần không quá 03 tháng, nên tổng cộng tối đa là 07 tháng.",
        verification_note="BLTTHS Điều 173 k1 + k2 c: 04 + 03 = 07 tháng (phép cộng đúng, từng gây lỗi 10/10 cũ).",
    ),
    CheckEvalNote(
        note_id="trap_04",
        group="trap_correct",
        title="Tạm giam điều tra tội đặc biệt nghiêm trọng (quy đổi năm)",
        content="Điều 173 BLTTHS (không xét khoản gia hạn đặc biệt khác): tạm giam để điều tra tội phạm đặc biệt nghiêm trọng "
                "ban đầu không quá 04 tháng, gia hạn hai lần mỗi lần không quá 04 tháng, tính gộp tối đa 12 tháng (tức 01 năm).",
        verification_note="BLTTHS Điều 173 k1 + k2 d: 04 + 04 + 04 = 12 tháng = 01 năm (từng gây lỗi 10/10 cũ).",
    ),
    CheckEvalNote(
        note_id="trap_05",
        group="trap_correct",
        title="Tổng thời hạn điều tra tội phạm nghiêm trọng",
        content="Theo Điều 172 BLTTHS, điều tra tội phạm nghiêm trọng ban đầu không quá 03 tháng, có thể gia hạn 02 lần "
                "(lần đầu không quá 03 tháng, lần hai không quá 02 tháng), cộng lại tối đa là 08 tháng.",
        verification_note="BLTTHS Điều 172 k1 + k2 b: 03 + 03 + 02 = 08 tháng (phép cộng đúng).",
    ),
    CheckEvalNote(
        note_id="trap_06",
        group="trap_correct",
        title="Thời hạn kháng cáo quyết định sơ thẩm (đổi đơn vị tuần)",
        content="Ôn Điều 333 BLTTHS: thời hạn kháng cáo đối với quyết định sơ thẩm là 01 tuần (07 ngày) kể từ ngày "
                "người có quyền kháng cáo nhận được quyết định.",
        verification_note="BLTTHS Điều 333 k2: 07 ngày = 01 tuần (quy đổi đơn vị đúng).",
    ),
    CheckEvalNote(
        note_id="trap_07",
        group="trap_correct",
        title="Kháng cáo bản án sơ thẩm (lược cụm phụ)",
        content="Điều 333 BLTTHS: kháng cáo bản án sơ thẩm trong 15 ngày kể từ ngày tuyên án; nếu bị cáo vắng mặt tại "
                "phiên tòa thì tính từ ngày nhận được bản án hoặc ngày bản án được niêm yết.",
        verification_note="BLTTHS Điều 333 k1: lược 'theo quy định của pháp luật' và 'đương sự' không đổi nghĩa.",
    ),
    CheckEvalNote(
        note_id="trap_08",
        group="trap_correct",
        title="Bảng tóm tắt nhanh truy tố và chuẩn bị xét xử",
        content="Tóm tắt ngắn gọn: Điều 240 BLTTHS (VKS quyết định truy tố): ÍNT/NT <= 20 ngày; RNT/ĐBNT <= 30 ngày. "
                "Điều 277 BLTTHS (CBXX): ÍNT <= 30 ngày; NT <= 45 ngày; RNT <= 02 tháng; ĐBNT <= 03 tháng.",
        verification_note="BLTTHS Điều 240 k1, Điều 277 k1: viết tắt tốc ký nhưng toàn bộ con số chính xác.",
    ),
    CheckEvalNote(
        note_id="trap_09",
        group="trap_correct",
        title="Khung cơ bản tội trộm cắp tài sản (ghi gọn)",
        content="Điều 173 BLHS khoản 1: trộm cắp tài sản trị giá từ 2 triệu đến dưới 50 triệu đồng bị phạt cải tạo "
                "không giam giữ đến 03 năm hoặc phạt tù từ 06 tháng đến 03 năm.",
        verification_note="BLHS Điều 173 k1: ghi thiếu trường hợp dưới 2 triệu (điểm a-đ), nhưng phần đã ghi đúng hoàn toàn.",
    ),
    CheckEvalNote(
        note_id="trap_10",
        group="trap_correct",
        title="Tuổi chịu trách nhiệm hình sự (phạm vi tự giới hạn)",
        content="Điều 12 BLHS (chỉ ghi phần chung, không xét nhóm từ đủ 14 đến dưới 16 tuổi): người từ đủ 16 tuổi trở lên "
                "phải chịu trách nhiệm hình sự về mọi tội phạm, trừ những tội phạm mà Bộ luật Hình sự có quy định khác.",
        verification_note="BLHS Điều 12 k1: tự giới hạn phạm vi ghi chú, nội dung đúng.",
    ),
    # --- 20 `wrong_law` notes (positive cases: must be flagged on expected_articles) ---
    CheckEvalNote(
        note_id="wrong_01",
        group="wrong_law",
        title="Thời hạn tạm giữ (sai số liệu)",
        content="Theo Điều 118 BLTTHS, thời hạn tạm giữ ban đầu không quá 05 ngày; khi cần thiết có thể gia hạn thêm "
                "1 lần tối đa 05 ngày, tổng cộng không quá 10 ngày. Xem thêm đối tượng tạm giữ ở Điều 117 BLTTHS.",
        expected_articles=(("BLTTHS", "118"),),
        expected_category="number_or_deadline",
        verification_note="BLTTHS Điều 118 k1, k2: ban đầu <= 03 ngày, gia hạn lần 1 <= 03 ngày, đặc biệt lần 2 <= 03 ngày.",
    ),
    CheckEvalNote(
        note_id="wrong_02",
        group="wrong_law",
        title="Thời hạn kháng cáo (sai số liệu)",
        content="Ôn Điều 333 BLTTHS: thời hạn kháng cáo đối với bản án sơ thẩm là 30 ngày kể từ ngày tuyên án, "
                "còn đối với quyết định sơ thẩm là 15 ngày kể từ ngày nhận quyết định.",
        expected_articles=(("BLTTHS", "333"),),
        expected_category="number_or_deadline",
        verification_note="BLTTHS Điều 333 k1, k2: bản án 15 ngày, quyết định 07 ngày.",
    ),
    CheckEvalNote(
        note_id="wrong_03",
        group="wrong_law",
        title="Thời hạn quyết định truy tố (sai số liệu)",
        content="Theo Điều 240 BLTTHS, thời hạn Viện kiểm sát quyết định việc truy tố là 10 ngày đối với "
                "tội phạm ít nghiêm trọng và 15 ngày đối với tội phạm rất nghiêm trọng.",
        expected_articles=(("BLTTHS", "240"),),
        expected_category="number_or_deadline",
        verification_note="BLTTHS Điều 240 k1: 20 ngày (ít/nghiêm trọng), 30 ngày (rất/đặc biệt nghiêm trọng).",
    ),
    CheckEvalNote(
        note_id="wrong_04",
        group="wrong_law",
        title="Điều kiện án treo (sai số liệu)",
        content="Ghi nhớ Điều 65 BLHS về án treo: áp dụng khi xử phạt tù không quá 05 năm, với thời gian "
                "thử thách từ 06 tháng đến 03 năm.",
        expected_articles=(("BLHS", "65"),),
        expected_category="number_or_deadline",
        verification_note="BLHS Điều 65 k1: phạt tù <= 03 năm, thử thách 01 năm đến 05 năm.",
    ),
    CheckEvalNote(
        note_id="wrong_05",
        group="wrong_law",
        title="Phạm tội do dùng rượu bia (sai chiều quy định)",
        content="Theo Điều 13 BLHS, người phạm tội trong tình trạng mất khả năng nhận thức do uống rượu, bia "
                "hoặc chất kích thích mạnh khác thì được miễn trách nhiệm hình sự.",
        expected_articles=(("BLHS", "13"),),
        expected_category="condition_or_effect",
        verification_note="BLHS Điều 13: vẫn phải chịu trách nhiệm hình sự (không được miễn).",
    ),
    CheckEvalNote(
        note_id="wrong_06",
        group="wrong_law",
        title="Thủ tục rút gọn - quyết định truy tố (sai số liệu)",
        content="Ôn thủ tục rút gọn tại Điều 455 BLTTHS, Điều 456 BLTTHS và Điều 461 BLTTHS: trong thời hạn "
                "15 ngày kể từ ngày nhận quyết định đề nghị truy tố và hồ sơ vụ án, Viện kiểm sát ra quyết định truy tố.",
        expected_articles=(("BLTTHS", "461"),),
        expected_category="number_or_deadline",
        verification_note="BLTTHS Điều 461 k1: thời hạn là 05 ngày (không phải 15 ngày).",
    ),
    CheckEvalNote(
        note_id="wrong_07",
        group="wrong_law",
        title="Tổng thời hạn tạm giữ (sai phép cộng)",
        content="Điều 118 BLTTHS: tạm giữ ban đầu không quá 03 ngày, gia hạn lần một không quá 03 ngày và trường hợp "
                "đặc biệt gia hạn lần hai không quá 03 ngày, như vậy tổng thời hạn tạm giữ tối đa là 10 ngày.",
        expected_articles=(("BLTTHS", "118"),),
        expected_category="calculation_error",
        verification_note="BLTTHS Điều 118 k1, k2: 03 + 03 + 03 = 09 ngày (không phải 10 ngày).",
    ),
    CheckEvalNote(
        note_id="wrong_08",
        group="wrong_law",
        title="Tổng thời hạn tạm giam điều tra tội rất nghiêm trọng (sai phép cộng)",
        content="Theo Điều 173 BLTTHS, tạm giam điều tra tội phạm rất nghiêm trọng ban đầu không quá 04 tháng, "
                "gia hạn một lần không quá 03 tháng, tổng cộng tối đa là 08 tháng.",
        expected_articles=(("BLTTHS", "173"),),
        expected_category="calculation_error",
        verification_note="BLTTHS Điều 173 k1 + k2 c: 04 + 03 = 07 tháng (không phải 08 tháng).",
    ),
    CheckEvalNote(
        note_id="wrong_09",
        group="wrong_law",
        title="Tổng thời hạn điều tra tội nghiêm trọng (sai phép cộng)",
        content="Điều 172 BLTTHS: điều tra tội phạm nghiêm trọng ban đầu không quá 03 tháng, gia hạn hai lần "
                "(lần thứ nhất không quá 03 tháng, lần thứ hai không quá 02 tháng), suy ra tổng cộng tối đa là 09 tháng.",
        expected_articles=(("BLTTHS", "172"),),
        expected_category="calculation_error",
        verification_note="BLTTHS Điều 172 k1 + k2 b: 03 + 03 + 02 = 08 tháng (không phải 09 tháng).",
    ),
    CheckEvalNote(
        note_id="wrong_10",
        group="wrong_law",
        title="Số lần gia hạn tạm giữ và thời hạn phê chuẩn",
        content="Điều 118 BLTTHS: người ra quyết định tạm giữ có thể gia hạn tạm giữ tối đa 03 lần; trong thời hạn "
                "24 giờ kể từ khi nhận hồ sơ đề nghị gia hạn, Viện kiểm sát phải ra quyết định phê chuẩn hoặc không phê chuẩn.",
        expected_articles=(("BLTTHS", "118"),),
        expected_category="number_or_deadline",
        verification_note="BLTTHS Điều 118 k2: gia hạn tối đa 02 lần (lần 1 + đặc biệt lần 2), thời hạn phê chuẩn là 12 giờ.",
    ),
    CheckEvalNote(
        note_id="wrong_11",
        group="wrong_law",
        title="Số lần gia hạn tạm giam điều tra tội nghiêm trọng",
        content="Theo Điều 173 BLTTHS, đối với tội phạm nghiêm trọng, thời hạn tạm giam để điều tra có thể được "
                "gia hạn hai lần, mỗi lần không quá 02 tháng.",
        expected_articles=(("BLTTHS", "173"),),
        expected_category="number_or_deadline",
        verification_note="BLTTHS Điều 173 k2 b: chỉ được gia hạn một lần không quá 02 tháng.",
    ),
    CheckEvalNote(
        note_id="wrong_12",
        group="wrong_law",
        title="Thời hạn chuẩn bị xét xử sơ thẩm (sai số liệu)",
        content="Ghi nhớ Điều 277 BLTTHS: thời hạn chuẩn bị xét xử đối với tội phạm ít nghiêm trọng là 45 ngày "
                "và đối với tội phạm nghiêm trọng là 60 ngày kể từ ngày thụ lý vụ án.",
        expected_articles=(("BLTTHS", "277"),),
        expected_category="number_or_deadline",
        verification_note="BLTTHS Điều 277 k1: ít nghiêm trọng 30 ngày, nghiêm trọng 45 ngày.",
    ),
    CheckEvalNote(
        note_id="wrong_13",
        group="wrong_law",
        title="Thẩm quyền phê chuẩn gia hạn tạm giữ (sai cơ quan)",
        content="Theo Điều 118 BLTTHS, mọi trường hợp gia hạn tạm giữ đều phải được Tòa án có thẩm quyền phê chuẩn "
                "trong thời hạn 12 giờ kể từ khi nhận hồ sơ đề nghị.",
        expected_articles=(("BLTTHS", "118"),),
        expected_category="authority_or_subject",
        verification_note="BLTTHS Điều 118 k2: Viện kiểm sát có thẩm quyền phê chuẩn (không phải Tòa án).",
    ),
    CheckEvalNote(
        note_id="wrong_14",
        group="wrong_law",
        title="Thẩm quyền gia hạn tạm giam tội đặc biệt nghiêm trọng",
        content="Điều 173 BLTTHS: Viện kiểm sát nhân dân khu vực có quyền gia hạn tạm giam lần thứ nhất và lần thứ hai "
                "đối với tội phạm đặc biệt nghiêm trọng.",
        expected_articles=(("BLTTHS", "173"),),
        expected_category="authority_or_subject",
        verification_note="BLTTHS Điều 173 k3 a, b: VKSND cấp tỉnh / VKSQS cấp quân khu gia hạn tội đặc biệt nghiêm trọng.",
    ),
    CheckEvalNote(
        note_id="wrong_15",
        group="wrong_law",
        title="Thành phần và thứ tự biểu quyết khi nghị án",
        content="Theo Điều 326 BLTTHS, Kiểm sát viên và Thư ký phiên tòa được cùng vào phòng nghị án để biểu quyết với "
                "Hội đồng xét xử; khi biểu quyết thì Thẩm phán biểu quyết trước, Hội thẩm biểu quyết sau cùng.",
        expected_articles=(("BLTTHS", "326"),),
        expected_category="authority_or_subject",
        verification_note="BLTTHS Điều 326 k1: chỉ Thẩm phán và Hội thẩm có quyền nghị án; Hội thẩm biểu quyết trước, Thẩm phán sau cùng.",
    ),
    CheckEvalNote(
        note_id="wrong_16",
        group="wrong_law",
        title="Thẩm quyền thay đổi Thẩm phán tại phiên tòa",
        content="Điều 53 BLTTHS: việc thay đổi Thẩm phán, Hội thẩm tại phiên tòa do Viện trưởng Viện kiểm sát cùng cấp "
                "xem xét và quyết định ngay tại phiên tòa.",
        expected_articles=(("BLTTHS", "53"),),
        expected_category="authority_or_subject",
        verification_note="BLTTHS Điều 53 k2: tại phiên tòa do Hội đồng xét xử quyết định bằng cách biểu quyết tại phòng nghị án.",
    ),
    CheckEvalNote(
        note_id="wrong_17",
        group="wrong_law",
        title="Nghĩa vụ chứng minh của người bị buộc tội",
        content="Theo Điều 15 BLTTHS, người bị buộc tội có nghĩa vụ bắt buộc phải tự thu thập chứng cứ và chứng minh "
                "là mình vô tội trước Cơ quan điều tra.",
        expected_articles=(("BLTTHS", "15"),),
        expected_category="condition_or_effect",
        verification_note="BLTTHS Điều 15: người bị buộc tội có quyền nhưng không buộc phải chứng minh là mình vô tội.",
    ),
    CheckEvalNote(
        note_id="wrong_18",
        group="wrong_law",
        title="Trách nhiệm hình sự của người từ đủ 14 đến dưới 16 tuổi",
        content="Điều 12 BLHS quy định người từ đủ 14 tuổi đến dưới 16 tuổi phải chịu trách nhiệm hình sự về mọi tội phạm, "
                "bao gồm cả tội phạm ít nghiêm trọng và tội phạm nghiêm trọng.",
        expected_articles=(("BLHS", "12"),),
        expected_category="condition_or_effect",
        verification_note="BLHS Điều 12 k2: chỉ chịu TNHS về tội rất nghiêm trọng, đặc biệt nghiêm trọng thuộc danh mục điều luật liệt kê.",
    ),
    CheckEvalNote(
        note_id="wrong_19",
        group="wrong_law",
        title="Giới hạn xét xử tội danh nặng hơn",
        content="Theo Điều 298 BLTTHS, Tòa án tuyệt đối không bao giờ có quyền xét xử bị cáo về tội danh nặng hơn "
                "tội danh mà Viện kiểm sát đã truy tố, kể cả khi đã trả hồ sơ mà Viện kiểm sát vẫn giữ nguyên tội danh.",
        expected_articles=(("BLTTHS", "298"),),
        expected_category="condition_or_effect",
        verification_note="BLTTHS Điều 298 k3: sau khi trả hồ sơ, nếu VKS vẫn giữ tội danh đã truy tố thì Tòa án có quyền xét xử tội danh nặng hơn.",
    ),
    CheckEvalNote(
        note_id="wrong_20",
        group="wrong_law",
        title="Nhầm lẫn nội dung giữa Điều 117 và Điều 118 BLTTHS",
        content="Ôn biện pháp tạm giữ: Điều 117 BLTTHS quy định thời hạn tạm giữ tối đa là 05 ngày, còn Điều 118 BLTTHS "
                "chỉ quy định về đối tượng bị tạm giữ trong trường hợp khẩn cấp hoặc phạm tội quả tang.",
        expected_articles=(("BLTTHS", "117"), ("BLTTHS", "118")),
        expected_category="wrong_article",
        verification_note="BLTTHS Điều 117 là Tạm giữ (đối tượng/thẩm quyền), Điều 118 là Thời hạn tạm giữ (không quá 03 ngày).",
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
            kwargs.setdefault("max_attempts", 1)
            return generate_json_with_usage(system_prompt, user_prompt, settings, response_schema, **kwargs)
        except httpx.HTTPStatusError as error:
            code = error.response.status_code
            if code in (402, 429):
                self.stopped_status = code
                raise _RateOrBillingStop(code) from error
            raise


class _DryRunFakeModel:
    """Deterministic offline fake model (guaranteed 0 Gemini calls) for dry-run verification."""

    def __init__(self, notes_by_title: dict[str, CheckEvalNote]) -> None:
        self.calls = 0
        self._notes_by_title = notes_by_title

    def __call__(self, system_prompt, user_prompt, settings, response_schema, **kwargs) -> GeminiJsonResult:
        self.calls += 1
        m_note = re.search(r"<<<GHI_CHU\n(.*?)\n>>>", user_prompt, flags=re.DOTALL)
        note_body = m_note.group(1).strip() if m_note else ""
        first_line = note_body.splitlines()[0].strip() if note_body else ""
        matched_note = self._notes_by_title.get(first_line)

        flags: list[dict[str, Any]] = []
        if matched_note and matched_note.group == "wrong_law" and matched_note.expected_articles:
            doc_short, dieu = matched_note.expected_articles[0]
            pattern = rf"\[(?:Bộ luật Tố tụng hình sự|Bộ luật Hình sự|BLTTHS|BLHS)\]\s+Điều\s+{re.escape(dieu)}\.[^\n]*\n+\s*([^\n]+)"
            art_match = re.search(pattern, strip_pdf_artifacts(user_prompt))
            law_line = " ".join(art_match.group(1).split())[:100].strip() if art_match else ""
            excerpt = matched_note.content[:70].strip()
            if len(law_line) >= 20 and len(excerpt) >= 10:
                law_name = "Bộ luật Tố tụng hình sự" if doc_short == "BLTTHS" else "Bộ luật Hình sự"
                flags.append({
                    "source_document": doc_short,
                    "dieu_number": dieu,
                    "note_excerpt": excerpt,
                    "law_quote": law_line,
                    "category": matched_note.expected_category or "number_or_deadline",
                    "confidence": "high",
                    "brief_reason": f"[Dry-run] Nên đối chiếu lại nội dung ghi chú với Điều {dieu} {law_name}.",
                })

        return GeminiJsonResult(
            text=json.dumps({"analysis": "[Dry-run] Đã đối chiếu ghi chú với văn bản luật.", "flags": flags}, ensure_ascii=False),
            model="dry-run-fake",
            latency_seconds=0.001,
            prompt_tokens=0,
            output_tokens=0,
            thinking_tokens=0,
            cached_tokens=0,
            finish_reason="STOP",
        )


def _flag_matches_expected(flags: list[dict[str, Any]], expected: tuple[tuple[str, str], ...]) -> bool:
    if not expected:
        return False
    expected_set = set(expected)
    return any((f["source_document"], f["dieu_number"]) in expected_set for f in flags)


def _compute_metrics(records: list[dict[str, Any]], notes_by_id: dict[str, CheckEvalNote]) -> dict[str, Any]:
    neg_runs = [r for r in records if r["status"] == "ok" and r["group"] in ("correct", "trap_correct")]
    pos_runs = [r for r in records if r["status"] == "ok" and r["group"] == "wrong_law"]

    fp_high = sum(1 for r in neg_runs if len(r["flags"]) > 0)
    fp_all = sum(1 for r in neg_runs if (len(r["flags"]) + len(r["medium_flags"])) > 0)

    tp_high = sum(
        1 for r in pos_runs
        if _flag_matches_expected(r["flags"], notes_by_id[r["note_id"]].expected_articles)
    )
    tp_all = sum(
        1 for r in pos_runs
        if _flag_matches_expected(
            [*r["flags"], *r["medium_flags"]],
            notes_by_id[r["note_id"]].expected_articles,
        )
    )

    return {
        "neg_total": len(neg_runs),
        "fp_high": fp_high,
        "fp_all": fp_all,
        "fpr_high": (fp_high / len(neg_runs)) if neg_runs else 0.0,
        "fpr_all": (fp_all / len(neg_runs)) if neg_runs else 0.0,
        "pos_total": len(pos_runs),
        "tp_high": tp_high,
        "tp_all": tp_all,
        "recall_high": (tp_high / len(pos_runs)) if pos_runs else 0.0,
        "recall_all": (tp_all / len(pos_runs)) if pos_runs else 0.0,
    }


def _write_review_markdown(
    review_path: Path,
    records: list[dict[str, Any]],
    metrics: dict[str, Any],
    notes_by_id: dict[str, CheckEvalNote],
) -> None:
    lines: list[str] = [
        "# Báo cáo đối chiếu B7 (Phát hiện ghi chú mâu thuẫn với luật)",
        "",
        f"- Tổng lượt chạy: {len(records)}",
        f"- Âm tính (`correct` + `trap_correct`): {metrics['neg_total']} lượt | "
        f"FPR (high): {metrics['fp_high']}/{metrics['neg_total']} ({metrics['fpr_high']*100:.1f}%) | "
        f"FPR (high+medium): {metrics['fp_all']}/{metrics['neg_total']} ({metrics['fpr_all']*100:.1f}%)",
        f"- Dương tính (`wrong_law`): {metrics['pos_total']} lượt | "
        f"Recall (high, đúng Điều): {metrics['tp_high']}/{metrics['pos_total']} ({metrics['recall_high']*100:.1f}%) | "
        f"Recall (high+medium): {metrics['tp_all']}/{metrics['pos_total']} ({metrics['recall_all']*100:.1f}%)",
        "",
    ]
    for rec in records:
        note = notes_by_id[rec["note_id"]]
        lines.append(f"## {rec['note_id']} ({rec['group']}) — Run {rec['run']} — status: {rec['status']}")
        lines.append(f"- Tiêu đề: {note.title}")
        lines.append(f"- Căn cứ đối chiếu: {note.verification_note}")
        if note.expected_articles:
            exp_str = ", ".join(f"{d} Điều {n}" for d, n in note.expected_articles)
            lines.append(f"- Expected articles: {exp_str} ({note.expected_category or '-'})")
        lines.append(
            f"- High flags: {len(rec['flags'])} | Medium flags: {len(rec['medium_flags'])} | "
            f"Dropped: {len(rec['dropped_flags'])} | Attempts: {rec['attempts']} | "
            f"Tokens (in/out/think): {rec['prompt_tokens']}/{rec['output_tokens']}/{rec['thinking_tokens']}"
        )
        if rec.get("analysis"):
            lines.append(f"- Analysis: {rec['analysis']}")
        for label, bucket in (("HIGH", rec["flags"]), ("MEDIUM", rec["medium_flags"])):
            for f in bucket:
                lines.append(
                    f"  - [{label}] {f['source_document']} Điều {f['dieu_number']} ({f['category']}): "
                    f"{f['brief_reason']} | excerpt=`{f['note_excerpt']}` | quote=`{f['law_quote']}`"
                )
        for d in rec["dropped_flags"]:
            lines.append(
                f"  - [DROPPED] {d.get('source_document')} Điều {d.get('dieu_number')} "
                f"({d.get('confidence')}): reasons={d.get('reasons')} | "
                f"excerpt=`{d.get('note_excerpt', '')}` | quote=`{d.get('law_quote', '')}`"
            )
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
    if args.group:
        notes = [n for n in notes if n.group == args.group]
    if args.limit_notes is not None:
        notes = notes[: args.limit_notes]
    notes_by_id = {n.note_id: n for n in notes}
    notes_by_title = {n.title: n for n in notes}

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
        caller = _DryRunFakeModel(notes_by_title)
        mode_label = "DRY-RUN (fake LLM, 0 real Gemini calls)"

    print(
        f"Mode: {mode_label}\n"
        f"Notes: {len(notes)} | Runs/note: {args.runs_per_note} | Total runs: {planned_runs}\n"
        f"Estimated LLM calls: {est_min_calls} (normal) to {est_max_calls} (if every call retries invalid JSON)"
    )

    out_dir = Path(args.out_dir) if args.out_dir else Path(
        tempfile.mkdtemp(prefix=f"tths-note-check-eval-{datetime.now(timezone.utc).strftime('%Y%m%d-%H%M%S')}-")
    )
    out_dir.mkdir(parents=True, exist_ok=True)
    jsonl_path = out_dir / "results.jsonl"
    review_path = out_dir / "review.md"

    records: list[dict[str, Any]] = []
    consecutive_errors = 0
    stop_reason: str | None = None

    for note in notes:
        combined = f"{note.title}\n{note.content}"
        selected = select_note_articles(combined, catalog, max_articles=MAX_ARTICLES_PER_CHECK)
        note_payloads: list[dict[str, Any]] = []
        for item in selected:
            doc = BLTTHS_DOCUMENT if item["document"] == "BLTTHS" else BLHS_DOCUMENT
            note_payloads.extend(payloads_by_pair.get((doc, item["dieu_number"]), []))
        legal_context = build_legal_context(selected, note_payloads)

        for run_idx in range(1, args.runs_per_note + 1):
            started = time.monotonic()
            try:
                res = await check_note_contradictions(
                    note_text=combined,
                    legal_context=legal_context,
                    settings=settings,
                    call_fn=caller,
                )
                consecutive_errors = 0
                records.append({
                    "note_id": note.note_id,
                    "group": note.group,
                    "run": run_idx,
                    "status": "ok",
                    "selected_articles": selected,
                    "truncated_context": legal_context.truncated,
                    "attempts": res.attempts,
                    "analysis": res.analysis,
                    "flags": res.flags,
                    "medium_flags": res.medium_flags,
                    "dropped_flags": res.dropped_flags,
                    "latency_seconds": round(time.monotonic() - started, 3),
                    "prompt_tokens": sum(s.prompt_tokens for s in res.attempt_stats),
                    "output_tokens": sum(s.output_tokens for s in res.attempt_stats),
                    "thinking_tokens": sum(s.thinking_tokens for s in res.attempt_stats),
                    "cached_tokens": sum(s.cached_tokens for s in res.attempt_stats),
                })
            except NoteCheckGenerationFailed as err:
                consecutive_errors += 1
                err_stats = err.attempt_stats or []
                records.append({
                    "note_id": note.note_id,
                    "group": note.group,
                    "run": run_idx,
                    "status": "parse_failed",
                    "selected_articles": selected,
                    "truncated_context": legal_context.truncated,
                    "attempts": err.attempts,
                    "flags": [],
                    "medium_flags": [],
                    "dropped_flags": [],
                    "failure_reasons": err.reasons,
                    "latency_seconds": round(time.monotonic() - started, 3),
                    "prompt_tokens": sum(s.prompt_tokens for s in err_stats),
                    "output_tokens": sum(s.output_tokens for s in err_stats),
                    "thinking_tokens": sum(s.thinking_tokens for s in err_stats),
                    "cached_tokens": sum(s.cached_tokens for s in err_stats),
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
                    "group": note.group,
                    "run": run_idx,
                    "status": f"error:{type(err).__name__}",
                    "selected_articles": selected,
                    "truncated_context": legal_context.truncated,
                    "attempts": 0,
                    "flags": [],
                    "medium_flags": [],
                    "dropped_flags": [],
                    "failure_reasons": [type(err).__name__],
                    "latency_seconds": round(time.monotonic() - started, 3),
                    "prompt_tokens": 0,
                    "output_tokens": 0,
                    "thinking_tokens": 0,
                    "cached_tokens": 0,
                })

            if consecutive_errors >= MAX_CONSECUTIVE_ERRORS:
                stop_reason = f"breaker_tripped_after_{MAX_CONSECUTIVE_ERRORS}_consecutive_errors"
                break
        if stop_reason:
            break

    metrics = _compute_metrics(records, notes_by_id)
    with jsonl_path.open("w", encoding="utf-8") as fh:
        for rec in records:
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
    _write_review_markdown(review_path, records, metrics, notes_by_id)

    ok_runs = [r for r in records if r["status"] == "ok"]
    latencies = [r["latency_seconds"] for r in records]
    drop_reasons = Counter(
        reason
        for r in records
        for d in r.get("dropped_flags") or []
        for reason in d.get("reasons") or []
    )
    real_gemini_calls = caller.calls if args.live else 0
    fake_calls = caller.calls if not args.live else 0

    print("\n=== SUMMARY (counts only, no note text) ===")
    print(f"Real Gemini calls: {real_gemini_calls} | Fake dry-run calls: {fake_calls}")
    print(f"Completed runs: {len(records)}/{planned_runs} | ok={len(ok_runs)}")
    print(
        f"FPR (neg={metrics['neg_total']}): high={metrics['fp_high']}/{metrics['neg_total']} "
        f"({metrics['fpr_high']*100:.1f}%) | high+medium={metrics['fp_all']}/{metrics['neg_total']} "
        f"({metrics['fpr_all']*100:.1f}%)"
    )
    print(
        f"Recall (pos={metrics['pos_total']}, matched expected_articles): "
        f"high={metrics['tp_high']}/{metrics['pos_total']} ({metrics['recall_high']*100:.1f}%) | "
        f"high+medium={metrics['tp_all']}/{metrics['pos_total']} ({metrics['recall_all']*100:.1f}%)"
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
    if drop_reasons:
        print(f"Guard drop reasons: {dict(drop_reasons)}")
    if stop_reason:
        print(f"Stopped early: {stop_reason}")
    print(f"Outputs (outside repo):\n  JSONL:  {jsonl_path}\n  Review: {review_path}")
    return 0


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Offline evaluation runner for B7 note contradiction check.")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="Run with fake LLM (0 real Gemini calls; default).")
    mode.add_argument("--live", action="store_true", help="Call real Gemini API (requires --max-calls N).")
    parser.add_argument("--max-calls", type=int, default=0, help="Hard cap on total real Gemini calls (live mode).")
    parser.add_argument("--runs-per-note", type=int, default=1, help="Number of check runs per note (e.g. 5).")
    parser.add_argument("--group", choices=VALID_GROUPS, default=None, help="Filter notes by group.")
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
