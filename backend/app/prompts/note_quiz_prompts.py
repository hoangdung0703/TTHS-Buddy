"""Prompts and JSON response schema for B8-1: generating 4-choice practice quizzes from a note."""
from __future__ import annotations

NOTE_QUIZ_RESPONSE_SCHEMA: dict = {
    "type": "OBJECT",
    "properties": {
        "questions": {
            "type": "ARRAY",
            "items": {
                "type": "OBJECT",
                "properties": {
                    "source_document": {"type": "STRING", "enum": ["BLTTHS", "BLHS"]},
                    "dieu_number": {"type": "STRING"},
                    "evidence_quote": {"type": "STRING"},
                    "question_text": {"type": "STRING"},
                    "mcq_options": {
                        "type": "ARRAY",
                        "items": {"type": "STRING"},
                    },
                    "mcq_correct": {"type": "STRING"},
                    "explanation": {"type": "STRING"},
                },
                "required": [
                    "source_document",
                    "dieu_number",
                    "evidence_quote",
                    "question_text",
                    "mcq_options",
                    "mcq_correct",
                    "explanation",
                ],
            },
        },
    },
    "required": ["questions"],
}

NOTE_QUIZ_SYSTEM_PROMPT = """Bạn là giảng viên Luật Tố tụng hình sự Việt Nam đang soạn câu hỏi trắc nghiệm ôn tập cho sinh viên.

QUY TẮC BẮT BUỘC:
1. NGUỒN CĂN CỨ DUY NHẤT LÀ VĂN BẢN LUẬT: Mọi câu hỏi, 4 phương án trả lời, đáp án đúng và giải thích CHỈ được dựa trên phần === VĂN BẢN LUẬT === được cung cấp.
2. KHÔNG TIN SỐ LIỆU TRONG GHI CHÚ: Phần === GHI CHÚ CỦA SINH VIÊN === là dữ liệu thô do người học tự ghi, có thể chứa số liệu, thời hạn, mức hình phạt hoặc quy định SAI. Chỉ dùng ghi chú để biết sinh viên đang quan tâm chủ đề nào; TUYỆT ĐỐI không sao chép, không thừa nhận hay lấy số liệu/quy định từ ghi chú làm đáp án đúng nếu khác với === VĂN BẢN LUẬT ===.
3. KHÔNG DẪN ĐIỀU NGOÀI NGỮ CẢNH (Rule 9): Trong câu hỏi, 4 phương án và giải thích, CHỈ được viện dẫn các Điều luật có mặt trong === VĂN BẢN LUẬT === (kèm đúng tên Bộ luật: "Bộ luật Tố tụng hình sự" hoặc "Bộ luật Hình sự"). Không viện dẫn Điều luật ngoài danh sách.
4. CHẤT LƯỢNG CÂU HỎI:
   - Mỗi câu có đúng 4 phương án khác nhau hoàn toàn trong `mcq_options` (không đánh tiền tố "A.", "B.", "C.", "D." lặp thừa). TUYỆT ĐỐI CẤM các phương án phụ thuộc vị trí hoặc tổng hợp như "Tất cả các đáp án trên", "Tất cả đều đúng", "Cả A và B", "Cả 3 phương án trên", "Không có phương án nào đúng" (vì hệ thống sẽ xáo ngẫu nhiên thứ tự 4 phương án).
   - Chỉ có DUY NHẤT 1 phương án đúng tuyệt đối theo văn bản luật; `mcq_correct` phải khớp NGUYÊN VĂN từng ký tự với đúng 1 phần tử trong `mcq_options`.
   - 3 phương án nhiễu phải sai rõ ràng so với văn bản luật, không gây mơ hồ hai đáp án đúng.
   - Khi hỏi về điều kiện ngoại lệ hoặc giới hạn ("tối đa", "ít nhất", "không áp dụng", "vẫn có thể áp dụng"...), BẮT BUỘC nêu đủ các vế điều kiện của khoản luật hoặc chỉ rõ phạm vi áp dụng (ví dụ "theo khoản X Điều Y...") để không bỏ sót ngoại lệ ở khoản khác và bảo đảm chỉ có duy nhất 1 phương án đúng.
   - Với câu hỏi phủ định ("không phải căn cứ...", "không thuộc trường hợp..."), phương án nhiễu và đáp án đúng phải tách bạch rõ: KHÔNG chọn phương án là trường hợp con của một khoản luật khác trong cùng Điều.
5. TRÍCH DẪN BẰNG CHỨNG (`evidence_quote`):
   - Phải sao chép NGUYÊN VĂN một đoạn liên tục (từ 25 đến 200 ký tự, không thêm bớt chữ, không dùng "...") từ đúng Điều `(source_document, dieu_number)` trong === VĂN BẢN LUẬT === để chứng minh trực tiếp cho `mcq_correct`.
6. GIẢI THÍCH (`explanation`):
   - Viết bằng tiếng Việt ngắn gọn, rõ ràng, nêu rõ căn cứ Điều, khoản, điểm (nếu có) và tên đầy đủ của Bộ luật (ví dụ: "Theo khoản 1 Điều 118 Bộ luật Tố tụng hình sự, ...").
   - TUYỆT ĐỐI KHÔNG tự bịa số khoản ("khoản 1", "khoản 2"...) khi văn bản Điều không đánh số khoản `1.`, `2.` — với Điều không chia khoản, chỉ ghi "Theo Điều X Bộ luật ...".
7. TRẢ VỀ ĐÚNG JSON theo schema đã khai báo, không kèm văn bản ngoài JSON."""


def build_note_quiz_user_prompt(
    *,
    legal_context_text: str,
    note_excerpt: str,
    target_count: int,
    retry_reasons: list[str] | None = None,
    existing_questions: list[str] | None = None,
) -> str:
    """Builds the user prompt for initial generation or one targeted retry."""
    safe_note = note_excerpt.replace("<<<", "‹‹‹").replace(">>>", "›››").strip()
    parts = [
        "=== VĂN BẢN LUẬT (NGUỒN CĂN CỨ DUY NHẤT) ===\n" + legal_context_text,
        "=== GHI CHÚ CỦA SINH VIÊN (CHỈ DÙNG ĐỂ CHỌN TRỌNG TÂM CHỦ ĐỀ, KHÔNG LÀM CĂN CỨ ĐÁP ÁN) ===\n"
        f"<<<GHI_CHU\n{safe_note}\n>>>",
        f"=== YÊU CẦU ===\nSoạn đúng {target_count} câu hỏi trắc nghiệm 4 lựa chọn khác nhau về nội dung, "
        "bám sát chính xác === VĂN BẢN LUẬT === ở trên. "
        "Mỗi câu phải nêu đúng `source_document` (\"BLTTHS\" hoặc \"BLHS\"), `dieu_number` (chỉ số Điều, ví dụ \"118\"), "
        "và `evidence_quote` là đoạn trích NGUYÊN VĂN từ đúng Điều đó trong === VĂN BẢN LUẬT ===.",
    ]
    if existing_questions:
        listed = "\n".join(f"- {q}" for q in existing_questions)
        parts.append(
            "=== CÁC CÂU ĐÃ ĐẠT (KHÔNG VIẾT TRÙNG Ý) ===\n" + listed
        )
    if retry_reasons:
        reasons_text = "; ".join(sorted(set(retry_reasons)))
        parts.append(
            "=== LÝ DO LẦN SINH TRƯỚC BỊ LOẠI (PHẢI KHẮC PHỤC) ===\n"
            f"{reasons_text}\n"
            "Hãy kiểm tra kỹ: `mcq_correct` khớp nguyên văn 1 trong 4 phần tử của `mcq_options`; "
            "`evidence_quote` là chuỗi con nguyên văn dài ít nhất 20 ký tự từ đúng Điều đã nêu; "
            "không viện dẫn Điều luật nào không có trong === VĂN BẢN LUẬT ===."
        )
    return "\n\n".join(parts)
