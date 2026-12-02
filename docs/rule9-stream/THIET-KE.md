# Rule 9 cho câu trả lời gửi dần: đo và thiết kế (pha 1)

Ngày: 2026-12-02. Nhánh: `rule9-stream-design` (từ `origin/main` 3ff79d3). Pha này không đổi code ứng dụng.

Mục tiêu: không câu trả lời nào dẫn sai điều luật đến tay người học mà không bị chặn hoặc đánh dấu rõ.

## 1. Hiện trạng (đọc từ code)

### 1.1 Luồng Chat (`POST /api/chat/query`)

Route `backend/app/api/chat.py:134-312`: auth và rate limit ở ngoài generator; trong generator: `status` (marker 0) → đọc lịch sử (2 lệnh Supabase song song) → `rewrite_question` (1 lời gọi Gemini: viết lại, phân loại ý định, tách câu hỏi con, ẩn danh) → `rag_service.stream_answer_question` → `finally`: `log_chat_query` ghi `chat_query_logs`.

`stream_answer_question` (`backend/app/services/rag_service.py:1128`) rẽ nhánh:

| Nhánh | Dòng | Gửi xuống | Rule 9 |
|---|---|---|---|
| `out_of_scope`, `greeting` | 1243, 1259 | 1 `answer_delta` câu cố định | không cần (không có Điều) |
| `summarize_previous` | 1276 | 1 lời gọi LLM viết lại câu trả lời trước; chip **dùng lại** từ lượt trước | **không kiểm** |
| `explain_simpler` | 1309 | như trên, prompt "giải thích đơn giản hơn" | **không kiểm** |
| `request_scenario` | 1342 | tình huống do LLM viết (prompt cấm nêu tên Điều) | **không kiểm** |
| `answer_evaluation` | 1375 | nhận xét do LLM viết | **không kiểm** |
| Nhiều phần (`sub_questions` ≥ 2, không ẩn danh) | 1427-1557 | giữ lại toàn bộ, 1 `answer_delta` | chặn cứng, thay cả câu trả lời (1487) |
| Câu hỏi cấu trúc ("bao nhiêu chương"), Điều đã bãi bỏ | 1562-1618 | câu tất định từ payload Qdrant | không cần |
| Không có ngữ cảnh | 1625 | `FALLBACK_ANSWER` | không cần |
| Ẩn danh (`needs_anonymization`) | 1682-1712 | giữ lại toàn bộ, 1 `answer_delta` | **không kiểm**; ghi `rule9_ungrounded_dieu_numbers = []` (1776-1777), tức log nói "đã kiểm, sạch" dù không kiểm |
| Đường giữ lại (`buffer_for_rule9_risk`, có `academic_reference`) | 1666, 1713-1725 | giữ lại toàn bộ, 1 `answer_delta` | chặn cứng, thay cả câu trả lời bằng `RULE9_VIOLATION_FALLBACK_ANSWER` |
| Đường gửi dần (không có `academic_reference`, không ẩn danh) | 1690-1693, 1778-1785 | mỗi token một `answer_delta` | **chỉ ghi log** sau khi đã gửi (WARNING + cột `rule9_ungrounded_dieu_numbers`) |

Thứ tự sự kiện SSE cho câu hỏi luật: `status` (0..n) → `answer_delta` (1..n) → `citations` → `suggested_followups` → `done`; lỗi giữa chừng: `error`.

Hàm kiểm (`rag_service.py:879-922`):
- `_extract_cited_dieu_numbers`: regex `điều\s+(\d+[a-z]?)` (`rag_service.py:79`) trên toàn văn câu trả lời. **Chỉ lấy số Điều, không lấy tên văn bản.**
- `_rule9_allowed_dieu_numbers`: số Điều của mỗi chunk `legal_primary` cộng mọi số Điều xuất hiện trong nội dung chunk đó (dẫn chiếu chéo).
- Hệ quả: Rule 9 của Chat và Vở ghi là kiểm **theo số**, không theo cặp (Điều, văn bản). "Điều 13 Luật Tổ chức TAND" và "Điều 13 BLTTHS" là một. Phiên tòa đã có bản kiểm theo cặp riêng (`trial_rule9.py`, docstring dòng 1-6 nêu đúng lỗ này).

Đường gửi dần trên thực tế gần như không bao giờ được chọn: `used_academic_reference = bool(academic_chunks)` (`rag_service.py:1101`) với ngưỡng `ACADEMIC_SCORE_THRESHOLD = 0.5` (dòng 197), nên hầu như câu hỏi nào cũng có tài liệu tham khảo vượt ngưỡng và đi đường giữ lại (số đo ở Mục 2).

### 1.2 Chip trích dẫn ở frontend

- `frontend/src/lib/api.ts:159-171` chuyển sự kiện; `components/chat/ChatView.tsx:257-268` gán `citations` từ sự kiện `citations`; `ChatView.tsx:422-423` dựng `FormattedAnswer` (markdown thuần, không tự nhận diện Điều trong chữ) và `CitationList`.
- Chip **không** lấy từ chữ trong câu trả lời mà từ `legal_primary` đã truy xuất, lọc theo **số** Điều có trong chữ (`rag_service.py:1741-1755`, nhiều phần: 1529-1531). Do đó:
  - Điều dẫn sai (không có trong tài liệu) không có chip, nhưng **vẫn nằm nguyên trong chữ** người học đọc.
  - Điều cùng số ở văn bản khác được hiện chip sai. Đo được 1/9 câu (Mục 2.2): câu trả lời chỉ dẫn Điều 13 BLTTHS nhưng hiện thêm chip Điều 13 Luật Tổ chức TAND.
- Lịch sử hội thoại (`chat_query_logs.answer`) lưu đúng chữ đã gửi, nên câu dẫn sai cũng hiện lại khi tải lại trang.

### 1.3 Vở ghi (`POST /api/notes/ask`)

`backend/app/api/notes.py:80-154`, `backend/app/services/notes_ask_service.py:114-212`: **luôn giữ lại toàn bộ**, đoạn ghi chép được che số Điều chưa xác thực trước khi vào prompt (`_mask_unverified_dieu_numbers`, dòng 148), Rule 9 chặn cứng thay cả câu trả lời (dòng 175-183), rồi mới gửi 1 `answer_delta`. Không có lỗ gửi dần. Còn chung điểm yếu "chỉ theo số" và chip theo số.

### 1.4 Chỗ khác có dẫn luật

- Phiên tòa: giữ lại, kiểm theo cặp, sinh lại có giới hạn (`trial_rule9.py`, `trial_turn_service.py`). Không thuộc phạm vi.
- `scenario_service`, `scenario_grading_service`: chỉ được gọi từ các nhánh `request_scenario` / `answer_evaluation` ở trên.
- Trắc nghiệm, Tổng quan: không sinh văn bản dẫn luật bằng LLM.

### 1.5 Ghi chú phụ (ngoài phạm vi, nên sửa riêng)

Các dòng WARNING Rule 9 in `question=%r` (`rag_service.py:1489-1494`, `1717-1721`, `1781-1785`, và `1510-1514` của guard đủ phần), tức chữ của câu hỏi (đã viết lại) đi vào log Render. Telemetry của dự án cố ý chỉ ghi độ dài và số đếm.

## 2. Đo tỷ lệ

### 2.1 Production (`chat_query_logs`, chỉ đếm)

Script chỉ chọn các cột cờ (`is_fallback`, `used_academic_reference`, `rule9_ungrounded_dieu_numbers`, `multipart_missing_parts`, `source`, `retrieved_chunks` gồm metadata của chunk corpus), không chọn câu hỏi, câu trả lời hay trích dẫn. Bảng có 999 dòng (2026-07-30 đến 2026-12-01); cột Rule 9 có từ migration 0008 (giữa tháng 8).

| Đại lượng (từ khi có cột Rule 9, nguồn Chat) | Số |
|---|---|
| Lượt câu hỏi luật đã chạy Rule 9 | 122 |
| Có trả lời thật (không fallback) | 93, **tất cả** đi đường giữ lại (`used_academic_reference = true`) |
| **Đi đường gửi dần, không fallback** | **0** |
| Bị Rule 9 chặn cứng (đường giữ lại, đã thay bằng câu fallback) | 15 (14 trong tháng 8, 1 trong tháng 11), từ 4 tài khoản |
| Tỷ lệ bị chặn trên số lượt có câu trả lời (93 + 15) | 15/108 ≈ 14% |
| Đường nhiều phần | 1 (bị chặn vì thiếu phần, không phải Rule 9) |
| Fallback không có vi phạm (không có ngữ cảnh, mô hình tự từ chối) | 14 |
| Vở ghi: lượt đã kiểm / bị chặn | 13 / 0 |

Phân loại 20 Điều bị cờ trong 15 lượt bị chặn (chỉ dựa số Điều và metadata, không đọc chữ):

| Nhóm | Số |
|---|---|
| Số Điều có tồn tại trong BLTTHS hoặc BLHS của corpus | 20/20 |
| Không tồn tại trong corpus (dấu hiệu nhóm ii) | 0/20 |
| Số Điều xuất hiện trong chính văn bản `academic_reference` đã truy xuất cho lượt đó | 20/20 |

Phân bố: 13 lượt có 1 Điều bị cờ, 1 lượt 2 Điều, 1 lượt 5 Điều.

Giới hạn: không phân biệt được nhóm (i)/(iii)/(iv) vì phải đọc chữ câu trả lời (không được phép). 4 tài khoản có thể gồm tài khoản chạy `run_evaluation.py` (script đó cũng ghi vào bảng này). Mẫu nhỏ. Không có số liệu nào cho các nhánh `summarize_previous`/`explain_simpler`/ẩn danh vì chúng không chạy Rule 9.

Kết luận đo production: **lỗ gửi dần hiện không có lưu lượng** (0 lượt), còn chặn cứng thì đang **bỏ đi khoảng 14% câu trả lời**, và mọi Điều bị cờ đều có thật trong corpus và rò từ văn bản tài liệu tham khảo, khớp mô tả nhóm (i).

### 2.2 Offline (Gemini thật, câu hỏi mẫu của repo)

- Câu hỏi: `backend/evaluation/test_set.json` và `hyde_diagnostic_set.json` (câu do nhóm phát triển tự viết). Chọn theo thứ tự ưu tiên câu dễ dẫn nhiều Điều: t21 (CQĐT–VKS, biện pháp ngăn chặn), t20 (chứng cứ, nguồn chứng cứ), a1 (nghĩa vụ chứng minh, tình huống dài), a3 (không làm xấu hơn khi phúc thẩm), t17 (quan hệ Luật Hình sự – Luật TTHS, ca đã biết rò), b1 (đổi tội danh, có lượt trước, trộn BLHS và BLTTHS), t1, t0 (hỏi thẳng Điều 13), c1 (đồng phạm chưa bị khởi tố).
- Cách chạy: pipeline thật trong tiến trình (`rewrite_question` → `stream_answer_question`), không qua HTTP, không ghi Supabase; bộ đếm lời gọi bọc `httpx.Client.send`/`AsyncClient.send`, trần cứng trong code, dừng ngay khi 402/429, breaker 3 lỗi liên tiếp; giữ lại câu trả lời thô **trước** khi bị thay.
- Ước lượng trước: khoảng 6 lời gọi/câu (hiểu câu hỏi 1, HyDE 1, embedding 2, xếp hạng lại ≤ 1, sinh 1), dừng khi còn dưới 8 lời gọi → 9 câu. Thực tế: **54 lời gọi**, đúng 6/câu, không có 402/429, thời gian 8,8-15,1 giây/câu.

| Đại lượng | Số |
|---|---|
| Câu trả lời | 9 |
| Đi đường gửi dần | **0** (cả 9 đi đường giữ lại) |
| Lượt dẫn Điều (khử trùng theo (Điều, văn bản) trong mỗi câu) | 30 |
| Đúng cặp với `legal_primary` | 17 |
| Được phép qua dẫn chiếu chéo trong chunk (đã đối chiếu tiêu đề trong corpus, đúng) | 9 |
| Bị Rule 9 cờ | 4, cùng một câu (t17), câu đó bị thay cả bằng fallback |

Phân loại tay 4 lượt bị cờ (đối chiếu `chunks.json`):

| Dẫn trong câu trả lời | Tiêu đề trong corpus | Nhóm |
|---|---|---|
| Điều 13 BLTTHS, nguyên tắc suy đoán vô tội | BLTTHS Điều 13 "Suy đoán vô tội" | (i) |
| Điều 298 BLTTHS, giới hạn xét xử | BLTTHS Điều 298 "Giới hạn của việc xét xử" | (i) |
| Điều 368 BLHS, nói về thuật ngữ "người có tội" | BLHS Điều 368 "Tội truy cứu trách nhiệm hình sự người không có tội" | (i) |
| Điều 369 BLHS, như trên | BLHS Điều 369 "Tội không truy cứu trách nhiệm hình sự người có tội" | (i) |

Cả 4 số đều có trong văn bản `academic_reference` đã truy xuất.

| Nhóm | Số |
|---|---|
| (i) Điều đúng luật, không có trong tài liệu truy xuất | 4 |
| (ii) Điều sai hoặc không tồn tại | 0 |
| (iii) Sai tên văn bản trong chữ | 0 |
| (iv) Guard bắt oan (đúng và có trong tài liệu) | 0 |
| Lỗi ngược do kiểm theo số: chip sai văn bản | 1 câu (t0: chip Điều 13 Luật Tổ chức TAND cạnh Điều 13 BLTTHS) |

Đọc số: với định nghĩa Rule 9 hiện tại guard không bắt oan, nhưng câu bị thay (t17) là một câu trả lời **dẫn đúng**: chặn cứng cả câu đã làm mất nội dung đúng. Mẫu 9 câu, không suy ra tỷ lệ; chỉ đủ để thấy hướng (khớp với production: 20/20 Điều bị cờ có thật và rò từ tài liệu tham khảo).

Vì prompt hệ thống không phụ thuộc đường gửi (cùng `build_system_prompt`), tỷ lệ vi phạm của chữ sinh ra là như nhau ở hai đường. Số trên cũng là số sẽ lọt nếu các câu này đi đường gửi dần.

Đầu ra thô (ngoài repo, không commit): `/private/tmp/claude-501/-Users-macbook-Desktop-TTHS-Buddy/04ce4749-775c-4469-8ebd-8b25517edf75/scratchpad/rule9/` (`run1.jsonl`, `run1_review.txt`, script `offline_run.py`, `analyse.py`, `prod_count.py`, `prod_viol.py`).

## 3. Các lỗ cần bịt, theo mức nghiêm trọng thực tế

1. **Chặn cứng làm mất câu trả lời đúng** (đo được, khoảng 14% production): nhóm (i) đang bị xử lý như dẫn sai.
2. **Kiểm theo số, không theo cặp**: dẫn "Điều N" sai văn bản vẫn qua nếu N có ở văn bản khác; chip sai văn bản (đo được 1/9).
3. **Các nhánh không kiểm**: ẩn danh (lại ghi log là "sạch"), `summarize_previous`, `explain_simpler` (LLM viết lại có thể thêm Điều mới; chip dùng lại của lượt trước), `request_scenario`, `answer_evaluation`.
4. **Đường gửi dần chỉ ghi log**: lỗ đúng như mô tả nhưng đang có 0 lưu lượng; sẽ có lưu lượng ngay khi truy xuất tài liệu tham khảo trả rỗng (đổi ngưỡng, đổi corpus, câu hỏi hẹp).

## 4. Phương án

Ký hiệu chi phí: "lời gọi" = lời gọi Gemini thêm cho mỗi câu trả lời. Độ trễ so với hiện tại. Trường hợp vi phạm hiện nay hiếm, nên chi phí trung bình nhỏ; nêu cả trường hợp xấu.

### A. Giữ lại toàn bộ rồi mới gửi, cho mọi câu trả lời luật

- Độ trễ thêm: **0** với lưu lượng hiện nay (đã ~100% giữ lại); với câu nào sau này đi đường gửi dần thì mất cảm giác chữ chạy, chờ trọn câu (8-15 giây đo được, kể cả truy xuất).
- Lời gọi: 0.
- Trải nghiệm: như hiện tại (status "đang đối chiếu" rồi hiện cả câu).
- Độ phức tạp: thấp (bỏ nhánh gửi dần, đưa nhánh ẩn danh vào cùng bộ kiểm).
- Khi vi phạm: như hiện tại (thay cả câu) → vẫn mất câu đúng nhóm (i). A một mình không giải lỗ 1 và 2.

### B. Gửi dần theo câu, chỉ phát một câu khi mọi trích dẫn trong câu đã qua kiểm (code, 0 lời gọi)

- Độ trễ thêm: chữ đầu tiên xuất hiện sau câu đầu tiên (khoảng 1-2 giây sau token đầu), thay vì sau toàn bộ câu trả lời: **nhanh hơn rõ** so với hiện tại cho phần lớn lưu lượng.
- Lời gọi: 0.
- Trải nghiệm: chữ chạy theo câu; câu vi phạm bị giữ lại → câu trả lời có thể "thủng" một ý giữa chừng và không sinh lại được (các câu trước đã gửi). Phải hiện ghi chú "đã bỏ một câu có căn cứ chưa xác thực".
- Độ phức tạp: cao. Tách câu trên markdown (danh sách, in đậm, "khoản 1 Điều 173 và điểm s khoản 1 Điều 51 Bộ luật Hình sự" trải dài, tên văn bản đến sau số Điều nên phải giữ đuôi câu); dấu chấm trong "Điều 3." hay "TTLT 02/2017/TTLT-..."; guard đủ phần và guard tên thật cần toàn văn nên không áp dụng cho nhiều phần, ẩn danh.
- Bắt oan: như bộ kiểm dùng; không có cơ hội cứu nhóm (i) bằng sinh lại.
- Cần frontend: sự kiện mới (ví dụ `sentence_withheld`), hiển thị ghi chú, e2e cho trạng thái thủng.

### C. Gửi dần như cũ, kiểm khi `done`; vi phạm thì thay câu trả lời, gỡ hoặc đánh dấu, hoặc sinh lại

- Độ trễ thêm: 0 cho câu sạch; khi sinh lại: +1 lượt sinh (5-10 giây).
- Lời gọi: 0, hoặc +1 khi sinh lại.
- Trải nghiệm: người học **đã đọc** câu dẫn sai trước khi nó bị thay hay đánh dấu: chữ "nhảy" sau khi đã hiện. Không đạt mục tiêu "không đến tay người học mà không bị chặn hoặc đánh dấu" trong khoảng thời gian đọc. Sao chép giữa chừng mang theo câu sai.
- Độ phức tạp: trung bình (sự kiện `answer_replace` / `citation_flags`, frontend thay nội dung đã hiện, lịch sử phải lưu bản sau cùng).
- Bắt oan: như bộ kiểm.

### D (đề xuất). Giữ lại toàn bộ + kiểm theo cặp + tra bổ sung và sinh lại có giới hạn cho nhóm (i)

1. Mọi câu trả lời luật của Chat đi đường giữ lại (A), kể cả nhánh ẩn danh. Vở ghi giữ nguyên đường giữ lại.
2. Một module kiểm dùng chung cho Chat và Vở ghi, theo **cặp** (văn bản, Điều): dùng lại bộ tách trích dẫn của `trial_rule9.extract_citations` (đã xử lý khoản/điểm đứng trước, thừa kế tên văn bản, tên văn bản khác). Mỗi trích dẫn được xếp:
   - **có căn cứ**: cặp nằm trong `legal_primary`, hoặc số Điều được dẫn chiếu chéo trong một chunk cùng văn bản;
   - **(i) bổ sung được**: cặp (BLTTHS/BLHS, Điều) có trong corpus nhưng không trong tài liệu truy xuất. Tra Điều đó từ corpus bằng tra cứu chính xác đã có (`_retrieve_legal_exact`, Qdrant, 0 lời gọi), thêm vào ngữ cảnh, **sinh lại 1 lần** rồi kiểm lại;
   - **(ii)/(iii) sai**: Điều không tồn tại trong văn bản được nêu, hoặc không nêu văn bản mà số đó mơ hồ giữa nhiều văn bản trong tài liệu → sinh lại 1 lần với chỉ dẫn bỏ trích dẫn đó;
   - Văn bản khác (Thông tư, Nghị định, Quyết định...): giữ mức kiểm như nay (theo số, trong các chunk văn bản khác đã truy xuất), mức **mềm**: không chặn, ghi log. Lý do: tên các văn bản này viết nhiều kiểu, khớp tên chưa đủ tin cậy để chặn cứng (skill `legal-citation-check`: mơ hồ thì cảnh báo mềm).
3. Sau 1 lần sinh lại vẫn vi phạm → thay cả câu bằng câu fallback như nay (không vá từng chỗ, giữ đúng quyết định đã có).
4. Chip dựng theo **cặp**, bỏ lỗi chip sai văn bản. Chip của Điều bổ sung là chip bình thường (nó đã thật sự nằm trong ngữ cảnh).
5. Các nhánh viết lại (`summarize_previous`, `explain_simpler`): tập được phép = các cặp có trong câu trả lời lượt trước (đã qua kiểm) và chip lượt trước; có Điều mới → dùng lại câu trả lời gốc của lượt trước (đã là đường lùi sẵn có của hai nhánh này), 0 lời gọi. `request_scenario`, `answer_evaluation`: có bất kỳ "Điều N" nào → ghi log mềm (prompt đã cấm; chưa có số đo nên chưa chặn).
6. Log: không in câu hỏi; lưu loại vi phạm theo nhóm trong telemetry; cột `rule9_ungrounded_dieu_numbers` giữ kiểu danh sách chuỗi, không cần migration. Nhánh ẩn danh ghi đúng kết quả kiểm thật.

- Độ trễ thêm: 0 với câu sạch (đã giữ lại sẵn); +1 lượt sinh (đo 8-15 giây cả lượt, phần sinh khoảng 5-10 giây) với khoảng 14% câu hiện bị chặn.
- Lời gọi: +1 cho các câu đó, trung bình khoảng +0,14 lời gọi/câu hỏi luật theo số production; không thêm embedding (tra chính xác).
- Trải nghiệm: như hiện tại, status thêm "Đang đối chiếu lại căn cứ..." khi sinh lại (dùng sự kiện `status` sẵn có). Thay vì nhận câu fallback, phần lớn người học nhận câu trả lời đúng có chip đầy đủ.
- Độ phức tạp: trung bình, chủ yếu ở backend; frontend gần như không đổi.
- Bắt oan: giảm (nhóm i được cứu); thêm rủi ro mới ở bộ tách cặp (thiếu tên văn bản, viết tắt lạ) → các trường hợp mơ hồ để mức mềm.

### E (phương án khác, có thể làm sau D). D + gửi dần theo câu chỉ cho câu sạch

Dùng B nhưng chỉ phát câu đã kiểm; gặp câu đầu tiên có trích dẫn không có căn cứ thì chuyển sang giữ lại phần còn lại và xử lý như D. Lấy lại cảm giác chữ chạy cho đa số câu hỏi. Độ phức tạp cao như B, và các câu đã gửi không sinh lại được. Chỉ nên làm khi người dùng coi độ trễ là ưu tiên.

### Bảng so sánh

| | Độ trễ thêm (so với hiện tại) | Lời gọi thêm | Câu dẫn sai đến người học | Mất câu đúng nhóm (i) | Độ phức tạp | Frontend |
|---|---|---|---|---|---|---|
| A | 0 | 0 | không | có (~14%) | thấp | không đổi |
| B | âm (nhanh hơn) | 0 | không (câu bị giữ) | mất câu, câu trả lời thủng | cao | sự kiện mới + ghi chú |
| C | 0 / +5-10 s khi sinh lại | 0 / +1 | **có, trong lúc đọc** | tùy cách xử lý | trung bình | thay nội dung đã hiện |
| **D** | 0 / +5-10 s cho ~14% | +0,14 trung bình | không | không (trừ khi sinh lại vẫn sai) | trung bình | status mới (không đổi sự kiện) |
| E | âm cho câu sạch | như D | không | một phần | cao | như B |

## 5. Đề xuất

**Chọn D.** Lý do từ số đo:
- Lỗ gửi dần có 0 lưu lượng production (0/93 câu trả lời) và 0/9 offline. Bịt bằng A gần như không tốn gì, nên không cần đến B hay C cho mục tiêu an toàn.
- Vấn đề có lưu lượng thật là chặn cứng làm mất câu trả lời: 15/108 lượt production; mọi Điều bị cờ đều có thật trong BLTTHS/BLHS và rò từ tài liệu tham khảo; offline 4/4 là nhóm (i). D cứu nhóm này mà vẫn giữ Rule 9: mọi Điều được dẫn đều nằm trong văn bản luật đã đưa vào ngữ cảnh (chỉ là ngữ cảnh được bổ sung có chủ đích).
- Kiểm theo cặp sửa lỗi chip sai văn bản đã đo được (1/9) và lỗ (iii) mà Phiên tòa đã gặp.

### Kế hoạch pha 2

Thay đổi:
- `backend/app/services/rag_citation_guard.py` (mới): kiểm theo cặp cho Chat và Vở ghi, dùng lại `trial_rule9.extract_citations`; trả danh sách phân nhóm (có căn cứ / bổ sung được / sai / mềm).
- `backend/app/services/rag_service.py`: bỏ nhánh gửi dần (mọi câu luật giữ lại); vòng "kiểm → tra bổ sung → sinh lại 1 lần → fallback" cho đơn câu, nhiều phần, ẩn danh; chip theo cặp; kiểm cho `summarize_previous`/`explain_simpler`; log mềm cho `request_scenario`/`answer_evaluation`; bỏ `question=%r` khỏi các dòng log Rule 9.
- `backend/app/services/notes_ask_service.py`: dùng module mới (vẫn giữ lại; thêm tra bổ sung + sinh lại 1 lần).
- `backend/app/core/request_telemetry.py`: đếm theo nhóm vi phạm, số lần sinh lại, kết quả sau sinh lại.
- `backend/app/prompts/rag_prompts.py`: chỉ dẫn ngắn cho lượt sinh lại (nêu Điều đã bổ sung, Điều phải bỏ).
- Frontend: chỉ thêm chữ status nếu cần (`ChatView`, `NotesAskPanel` đã hiện mọi `status`). Không đổi kiểu sự kiện.
- Tài liệu: `CLAUDE.md` (đoạn Rule 9 trong Kiến trúc), `requirements.md`.

Test (unittest, không mạng, LLM giả):
- Bảng ca cho bộ kiểm theo cặp, hai chiều: đúng cặp; dẫn chiếu chéo; "Điều 13" có ở hai văn bản và câu trả lời nêu BLTTHS (chip chỉ BLTTHS, ca t0); Điều tồn tại nhưng ngoài tài liệu (nhóm i, ca t17 rút gọn); Điều không tồn tại trong văn bản được nêu (ii); số đúng của văn bản khác (iii); khoản/điểm đứng trước; tên văn bản thừa kế; văn bản khác (mềm). Ca căn cứ lấy từ `chunks.json`, tự skip khi thiếu file như các test luật hiện có.
- `stream_answer_question` với LLM giả: sạch (0 sinh lại); nhóm i → tra bổ sung → sinh lại sạch → câu trả lời được gửi, chip có Điều bổ sung; sinh lại vẫn sai → fallback; ẩn danh có vi phạm → bị kiểm; `explain_simpler` thêm Điều mới → trả câu gốc; trần 1 lần sinh lại.
- Vở ghi: các ca tương ứng.
- E2e frontend (`frontend-e2e`): 1 ca backend giả gửi status "Đang đối chiếu lại căn cứ..." rồi câu trả lời; kiểm chip theo cặp hiển thị đúng. Backend giả đổi cùng lúc với hợp đồng nếu thêm status.

Đo trước/sau:
- Trước: `run1.jsonl` của pha này (9 câu, 54 lời gọi). Sau: cùng script, cùng 9 câu, cùng thứ tự; thêm 3-4 câu để có thêm ca nhóm (i) (ví dụ t14, t12, a2). Phần ngẫu nhiên còn lại: đầu ra LLM.
- Chỉ số: số câu bị thay bằng fallback, số lần sinh lại, nhóm vi phạm trước/sau sinh lại, chip sai văn bản, độ trễ trung vị và p90.
- Trần đề xuất: **80 lời gọi** (khoảng 12 câu × 6 + sinh lại).
- Production: sau khi deploy, đếm lại `chat_query_logs` sau 2 tuần (tỷ lệ fallback do Rule 9) và telemetry sinh lại.

### Câu hỏi cần người dùng quyết

1. **Đổi bất biến**: CLAUDE.md ghi "an answer may only cite Điều numbers that retrieval returned" và vi phạm thì thay cả câu. D mở rộng "retrieval" thành truy xuất + tra bổ sung chính xác theo (văn bản, Điều), có sinh lại 1 lần trước khi thay. Đồng ý không?
2. **Bỏ hẳn đường gửi dần** cho câu hỏi luật của Chat (A trong D) hay giữ lại và làm E sau? Hiện đường này có 0 lưu lượng.
3. Ngân sách: chấp nhận +1 lời gọi sinh lại cho khoảng 14% câu hỏi luật (số dư dùng chung Chat, Vở ghi, Phiên tòa)?
4. Văn bản ngoài BLTTHS/BLHS: chấp nhận mức mềm (chỉ log) trong pha 2?
5. `request_scenario`/`answer_evaluation`: chỉ log mềm, hay chặn (thay bằng câu cố định) khi có "Điều N"?
6. Có cho sửa luôn việc bỏ `question=%r` khỏi log Rule 9 trong pha 2 không (ngoài phạm vi Rule 9 nhưng cùng chỗ)?

## Giả định đã dùng

- Phân đường trong `chat_query_logs` suy từ cờ (không có cột đường): `multipart_missing_parts` khác null → nhiều phần; `is_fallback` và có vi phạm → giữ lại bị chặn; `used_academic_reference` → giữ lại; còn lại → gửi dần hoặc ẩn danh. Cột `used_academic_reference` bị xóa về false khi fallback, nên 14 lượt fallback không vi phạm không biết đường.
- "Điều tồn tại trong corpus" so trong mọi văn bản `legal_text`; số Điều ở production không có tên văn bản đi kèm.
- Phân loại offline: tên văn bản lấy trong cùng câu, tối đa 90 ký tự sau "Điều N"; đã đọc tay mọi lượt bị cờ và các lượt "dẫn chiếu chéo".
- Không chạy `explain_simpler`/`summarize_previous` offline (cần lượt trước có thật, và trần lời gọi ưu tiên câu hỏi dẫn nhiều Điều).
