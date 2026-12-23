# Ước tính đợt sau: B7 (cờ "nên đối chiếu") và B8 (trắc nghiệm từ ghi chú)

2026-12-04. **Chỉ là ước tính, 0 lời gọi Gemini.** Mọi số không ghi "đo" là giả định.

## 1. Nguồn số liệu

| Số | Giá trị | Nguồn |
|---|---|---|
| Token bước sinh của `/api/notes/ask` | **~17.300 vào, ~1.400 thinking** (thinking `low`) | đo, n=5×4 ca, `requirements.md` (đợt 2, 2026-10) |
| Thời gian bước sinh, thinking `low` | **~4,9 s**; cả lượt hỏi trung vị **~9,7 s** | đo, `requirements.md` và docstring `NOTES_THINKING_LEVEL` |
| Số lời gọi mỗi lượt hỏi Vở ghi | HyDE 1 + re-rank 1 + sinh 1 (+1 nếu Rule 9 sinh lại) + 2 embedding | code `rag_service.retrieve_context`, `notes_ask_service` |
| Token HyDE, re-rank | ~1.800 và ~3.200 | **chưa đo**, ước theo code (re-rank gửi đoạn 220 ký tự mỗi ứng viên) |
| Token ra của câu trả lời | ~700 | **chưa đo** |
| System prompt Vở ghi | 16.807 ký tự | đếm offline |
| Một Điều BLTTHS/BLHS | trung vị 904, trung bình 1.202, p90 2.254 ký tự | đếm offline trên `chunks.json` |
| Quy đổi ký tự → token | **1 token ≈ 2 ký tự** tiếng Việt (giả định thận trọng) | chưa đo |
| **Đơn giá** | **~$0,20 / 1 triệu token (gộp vào + ra + thinking)** | suy ra từ con số tiền duy nhất trong repo: `docs/phien-toa-gia-dinh/THIET-KE.md` Mục 22 "vai Bị cáo (~1,6 lần phiên KSV) khoảng **$0,08 mỗi phiên**", phiên KSV ~214K vào, ~30K ra, ~9K thinking ⇒ 1,6 × 253K ≈ 404K token ⇒ $0,08 / 0,404M ≈ $0,198/M. Model `gemini-3.1-flash-lite` |

Hạn chế: repo **không có bảng giá theo token** (THIET-KE Mục 6.2 ghi "chưa quy đổi") và telemetry của Chat/Vở ghi **không ghi số token** (chỉ Phiên tòa có `usageMetadata`). Đơn giá gộp chỉ đúng khi tỉ lệ vào/ra giống phiên tòa (~85/15); B7 và B8 có tỉ lệ gần như vậy (B8 nhiều token ra hơn, xem rủi ro). Đổi đơn giá thì nhân tuyến tính.

Mốc so sánh: **một lượt "Hỏi AI" hiện tại ≈ 24.400 token ≈ $0,0049.**

## 2. Giả định sử dụng (mỗi sinh viên **hoạt động** mỗi tháng)

- 40 lần bấm Lưu (frontend không tự lưu; chỉ lưu khi bấm).
- 60% lần lưu có nhắc ít nhất một Điều ⇒ 24 lần.
- Lưu "đổi đáng kể và có nhắc Điều" (tập `cited_articles` đổi, hoặc nội dung đổi ≥ 20% ký tự): ~12 lần; cộng 4 lần bấm "Kiểm tra với luật" ⇒ **16 lần**.
- Tạo trắc nghiệm từ ghi chú: **6 lần**, mỗi lần 5 câu.
- Mức người dùng: 50, 200, 1000 sinh viên hoạt động.

## 3. B7: phát hiện ghi chú mâu thuẫn với luật khi lưu

Kết quả là một **cờ "nên đối chiếu"** (không phải kết luận), kèm Điều liên quan; bấm vào thì mở "Hỏi AI cả ghi chú" (B6) để xem chi tiết.

| Cách | Lời gọi mỗi lần | Token mỗi lần | $ mỗi lần | $/tháng 50 / 200 / 1000 SV | Độ trễ | Công sức |
|---|---|---|---|---|---|---|
| **A. Mỗi lần lưu, pipeline đầy đủ** (như Hỏi AI: HyDE + re-rank + sinh, có thể sinh lại) | 3 LLM (+1) + 2 embedding | ~24.400 | ~$0,0049 | **$9,8 / $39 / $196** (40 lần) | ~10 s, phải chạy nền sau khi lưu | 5–7 ngày (cần hàng đợi/chạy nền; Render Free ngủ thì mất việc dở) |
| **B. Mỗi lần lưu có nhắc Điều, 1 lời gọi** (ngữ cảnh = toàn văn các Điều trong `cited_articles`, tra chính xác từ Qdrant, không retrieval) | 1 LLM (+1 nếu Rule 9) | ~8.700 (prompt ~4K, ghi chú ~1K, 3 Điều ~1,8K, thinking 1,4K, ra 0,3K) | ~$0,0017 | **$2,0 / $8,2 / $41** (24 lần) | ~5 s, chạy sau khi lưu | 4–6 ngày |
| **C. Chỉ khi bấm, hoặc đổi đáng kể và có nhắc Điều** (cùng lời gọi như B) | như B | ~8.700 | ~$0,0017 | **$1,4 / $5,4 / $27** (16 lần) | ~5 s | 4–6 ngày (như B + quy tắc "đổi đáng kể", đã có `cited_articles` để so) |

Rủi ro:
- **Bắt oan** (cờ trên ghi chú đúng) là rủi ro chính. Lịch sử đo của Vở ghi: trước khi bật thinking, đoạn đúng có phép cộng thời hạn bị báo mâu thuẫn **10/10**; sau khi bật `low` là 0/30. Ở B7 cờ hiện ra mà người dùng không hỏi và ở lại trên ghi chú, nên một lần bắt oan có hại hơn một câu trả lời sai trong khung hỏi. Ghi chú thường ghi thiếu: chỉ được gắn cờ khi có ý KHÁC, không gắn khi ghi thiếu.
- **Báo sót**: B và C chỉ thấy các Điều ghi chú nêu đúng số. Ghi chú nêu sai số Điều (ví dụ ghi "Điều 117" cho thời hạn tạm giữ) thì được đối chiếu với Điều sai. Ghi chú không nêu Điều thì không được kiểm. A thấy rộng hơn nhưng đắt gấp ~3 và chậm gấp 2.
- A làm số dư trả trước dùng chung (Chat, Vở ghi, Phiên tòa) tụt nhanh nhất: ở 1000 SV, $196/tháng, gần 40 lần cách C.
- Cờ cũ: khi luật trong corpus đổi (Luật 99/2025) hoặc prompt đổi, các cờ đã lưu phải tính lại.

**Đề xuất: C**, cờ chỉ hiện dạng gợi ý ("Nên đối chiếu Điều 118"), không hiện câu kết luận.

## 4. B8: tạo câu hỏi trắc nghiệm từ ghi chú

| Cách | Lời gọi mỗi lần | Token mỗi lần | $ mỗi lần | $/tháng 50 / 200 / 1000 SV (6 lần) | Độ trễ | Công sức |
|---|---|---|---|---|---|---|
| **1. Một lời gọi, ngữ cảnh = Điều trong `cited_articles`** (JSON schema 5 câu, đáp án, giải thích có Điều) | 1 LLM, sinh lại ~20% | ~11.300 (vào ~6K, thinking 1,4K, ra ~2K; cộng 20% sinh lại) | ~$0,0023 | **$0,7 / $2,8 / $14** | ~8–12 s | 4–6 ngày (dùng lại bảng/giao diện Trắc nghiệm v2 nếu khớp dạng) |
| **2. Pipeline retrieval đầy đủ** (cho cả ghi chú không nêu Điều) | 3 LLM (+1) + 2 embedding | ~29.000 | ~$0,0058 | **$1,7 / $7,0 / $35** | ~12–16 s | 5–7 ngày |

Rủi ro:
- **Đáp án sai** hoặc câu hỏi có hai đáp án đúng. Với sinh viên luật, đây là lỗi nội dung, nặng hơn câu trả lời sai trong Chat vì đề có dạng "chính thức".
- Câu hỏi dựa vào chính chỗ sai của ghi chú: phải sinh từ **văn bản luật**, ghi chú chỉ dùng để chọn chủ đề.
- Giải thích dẫn Điều ngoài ngữ cảnh: dùng Rule 9 theo cặp như hiện có.
- Token ra nhiều hơn B7 nên đơn giá gộp có thể thấp hơn thực tế (nếu token ra đắt hơn token vào).

**Đề xuất: 1**, ghi chú không nêu Điều thì gợi ý người dùng gắn chương hoặc Điều trước.

## 5. Đo trước khi bật

1. **Thêm số token vào telemetry** của Chat/Vở ghi (prompt, ra, thinking, cache; chỉ số, không nội dung). Không tốn lời gọi, và thay được mọi số "chưa đo" ở trên.
2. **B7:** bộ đánh giá ~40 ghi chú tự viết từ BLTTHS. 20 ghi chú đúng: diễn đạt lại, lược chữ, cộng thời hạn, ghi thiếu. 20 ghi chú sai tinh tế: lấy từ các ca đã đo trong `requirements.md`. Chạy n=5 mỗi ca: ~200 lời gọi × ~8,7K ≈ 1,7M token ≈ **$0,35**. Ngưỡng bật: bắt oan ≤ 2% (≤ 2/100 lượt trên ghi chú đúng), bắt được ≥ 90%.
3. **B8:** 20 ghi chú × 3 lần ⇒ 60 lời gọi ≈ 0,7M token ≈ **$0,14**. Kiểm tự động: đáp án đúng phải có câu căn cứ trong Điều được dẫn (đối chiếu chuỗi với `chunks.json`), Rule 9 qua 100%. Nhóm luật duyệt tay 100 câu: ngưỡng ≤ 2% đáp án sai.
4. Cả hai: bật sau cờ môi trường, đặt trần mỗi người mỗi ngày (B7: 30 lần, B8: 5 lần), như hạn mức của Phiên tòa. Theo skill `gemini-live-run`: có trần, gặp 402/429 thì dừng.

## 6. Cập nhật thực tế sau triển khai (2026-12-23, mốc `main` `9181936`)

Các phần 1–5 phía trên giữ nguyên làm mốc ước tính ban đầu trước triển khai. Trạng thái thực tế đã lên `main`:

- **Telemetry token (`b26ffdc`, migration `0016`):** đã ghi nhận số token (vào, ra, thinking) cho các luồng LLM trong `llm_usage_events`. Đơn giá thực tế từ Google AI Studio **chưa** được gắn vào `llm_usage_summary.py`, nên mức `$0,20/1M` vẫn là đơn giá ước tính.
- **B8-1 Trắc nghiệm từ ghi chú (`df7d9d8`, migration `0017`):** đã triển khai theo đề xuất 1 (1 lời gọi từ các Điều trong `cited_articles`, kiểm guard MCQ + `evidence_quote` + Rule 9 theo cặp), bật sau cờ `NOTE_QUIZ_ENABLED`.
- **B7 Phát hiện ghi chú mâu thuẫn (`9181936`, migration `0019`):** đã triển khai theo cách C (chạy khi người dùng bấm nút, cache theo `(content_hash, prompt_version)`, chỉ trả cờ gợi ý đối chiếu `confidence: "high"`), bật sau cờ `NOTE_CHECK_ENABLED`.

**Đối chiếu ước tính với số đo thực tế B7 (Pha 2B, commit `73d3a2b`, 40 ghi chú × n=5 = 200 lượt):**

| Chỉ số | Ước tính / Ngưỡng bật (Mục 3 & 5) | Thực tế đo được (Pha 2B, `73d3a2b`) |
|---|---|---|
| FPR (bắt oan trên ghi chú đúng) | ≤ 2% (≤ 2/100) | **0/100 (0,0%)** trên 50 lượt `correct` + 50 lượt `trap_correct` |
| Recall | ≥ 90% | **100/100 (100,0%)** khớp đúng `expected_articles` |
| Rule 9 | — | **0/135** |
| Độ đồng nhất (5 lần lặp/ghi chú) | — | **40/40 (5/5)** |
| Token trung bình / lượt | ~8.700 token (~`$0,0017`) | **3.508 token/lượt** (~`$0,0007`/lượt ở đơn giá ước tính `$0,20/1M`) |
| Độ trễ trung vị | ~5 s | **2,47 s** |

**Hạng mục còn mở:** chưa chạy đợt UAT với sinh viên thật (chưa có dữ liệu sử dụng thực tế) và chưa gắn đơn giá thực tế từ AI Studio vào `llm_usage_summary.py`.
