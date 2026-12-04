# Vở ghi v2 — hợp đồng API (backend B2–B6)

Nhánh `notes-v2-backend`, 2026-12-04. Mọi route cần `Authorization: Bearer <Supabase JWT>` như các route `/api/notes` hiện có. Route cũ giữ nguyên hành vi; mọi trường mới là **thêm vào**, client cũ bỏ qua được.

Tiêu đề tự động: làm ở frontend, backend không đổi gì về `title`.

## 0. Quy ước chung

**Lỗi** (giống toàn app):

```json
{ "error": { "code": "http_error", "message": "Note not found" } }
```

| HTTP | `error.code` | Khi nào |
|---|---|---|
| 401 | `http_error` | thiếu hoặc sai token |
| 404 | `http_error` | ghi chú / mục lịch sử không tồn tại **hoặc không phải của người gọi** (không bao giờ 403) |
| 422 | `validation_error` | body/query sai dạng (thông điệp cố định, không lặp lại nội dung gửi lên) |
| 422 | `invalid_chapter` | `chapter` không có trong danh mục chương (mục 1) |
| 422 | `note_too_long` | hỏi AI cả ghi chú dài quá `limits.note_ask_max_chars` (mục 6) |
| 429 | `rate_limit_exceeded` | 60/phút cho route thường, 10/phút cho `POST /api/notes/ask` (như cũ) |
| 503 / 500 | `data_unavailable` / `data_read_failed` | Supabase lỗi |

**Khi migration 0015 chưa chạy** (`features.note_fields` / `features.ai_history` = `false` ở mục 1): mọi route vẫn chạy. `chapter`, `cited_articles`, `suggested_chapter` trả `null`; lưu `chapter` không báo lỗi nhưng không được giữ; tìm `q` vẫn đúng (lọc trong backend); lọc `chapter=<số>` trả rỗng; lịch sử hỏi AI không được lưu, `GET` lịch sử trả `available: false`. Sau khi chạy migration, backend tự nhận, không cần khởi động lại.

**Dữ liệu sinh viên**: backend không ghi log nội dung ghi chú, câu hỏi, câu trả lời, đoạn chọn. Đoạn bôi đen (`passage`) không bao giờ được lưu.

## 1. `GET /api/notes/config` (mới)

Danh mục chương BLTTHS (lấy từ corpus, không viết tay), cờ tính năng và giới hạn. Gọi một lần khi mở trang.

```json
{
  "chapters": [
    { "number": "I", "title": "PHẠM VI ĐIỀU CHỈNH, NHIỆM VỤ, HIỆU LỰC CỦA BỘ LUẬT TỐ TỤNG HÌNH SỰ",
      "dieu_from": "1", "dieu_to": "6", "dieu_count": 6 },
    { "number": "VII", "title": "BIỆN PHÁP NGĂN CHẶN, BIỆN PHÁP CƯỠNG CHẾ",
      "dieu_from": "109", "dieu_to": "130", "dieu_count": 22 }
  ],
  "features": { "chapters": true, "note_fields": true, "ai_history": true },
  "limits": { "content_max_chars": 20000, "passage_max_chars": 3000,
              "note_ask_max_chars": 3000, "list_page_max": 100 }
}
```

- 35 chương, theo thứ tự Điều. **Không có chương XXVIII** (corpus không có Điều 413–430; chương này đã bị bãi bỏ theo chú thích trong corpus). Ba chương cùng tên "NHỮNG QUY ĐỊNH CHUNG" (XVIII, XX, XXXV): hiển thị kèm số chương và khoảng Điều, ví dụ "Chương XVIII · Những quy định chung (Điều 236–242)".
- `title` viết hoa như trong văn bản luật; giao diện tự đổi kiểu chữ nếu cần.
- `features.chapters = false` (Qdrant không đọc được): `chapters` rỗng, ẩn bộ chọn chương; lưu ghi chú vẫn được.

## 2. Ghi chú: trường mới

`NoteOut` (dùng cho mọi route trả ghi chú):

```json
{
  "id": "6f1c…", "title": "Biện pháp ngăn chặn", "content": "…", "tag": "ôn thi",
  "created_at": "2026-12-04T08:00:00+00:00", "updated_at": "2026-12-04T08:10:00+00:00",
  "chapter": "VII",
  "cited_articles": [
    { "document": "BLTTHS", "law_version": "BLTTHS 2015 (số 101/2015/QH13, sửa đổi bổ sung 2021)",
      "dieu_number": "117", "dieu_title": "Tạm giữ", "chapter": "VII" },
    { "document": "BLHS", "law_version": "BLHS - Văn bản hợp nhất năm 2025",
      "dieu_number": "173", "dieu_title": "Tội trộm cắp tài sản", "chapter": null }
  ],
  "suggested_chapter": "VII"
}
```

| Trường | Kiểu | Ý nghĩa |
|---|---|---|
| `chapter` | `string \| null` | Chương người dùng **tự chọn** (số La Mã từ mục 1). `null` = chưa xếp chương. |
| `cited_articles` | `array \| null` | Các Điều BLTTHS/BLHS ghi chú nhắc tới **và có thật trong corpus**, theo thứ tự xuất hiện, không trùng cặp (văn bản, Điều), tối đa 60. `null` = chưa tính được (Qdrant lỗi lúc lưu, hoặc migration chưa chạy); backend tự tính lại ở lần đọc danh sách sau. `[]` = không nhắc Điều nào. |
| `suggested_chapter` | `string \| null` | Gợi ý bằng code: chương chứa nhiều Điều BLTTHS nhất trong `cited_articles` (hòa thì lấy chương nhắc trước). Chỉ là gợi ý: **không bao giờ tự gán** vào `chapter`. `null` khi không nhắc Điều BLTTHS nào. |

Cách tách Điều (`cited_articles`): bộ tách trích dẫn dùng chung với Rule 9.
- "Điều 117 BLTTHS", "khoản 2 Điều 118 Bộ luật Tố tụng hình sự", "Điều 51, 52 BLHS" đều nhận được.
- "Điều N" không nêu tên bộ luật: lấy bộ luật mà chính ghi chú đã nêu cho Điều N ở chỗ khác; nếu không có thì **mặc định BLTTHS**.
- Điều của văn bản khác (Thông tư, Nghị định, Luật Tổ chức TAND…): không đưa vào.
- Điều không có trong corpus (Điều 999, Điều 420 BLTTHS…) hoặc chỉ còn dạng đã bãi bỏ: không đưa vào.
- `law_version` + `dieu_number` dùng thẳng cho `GET /api/legal/articles/{dieu_number}?law_version=…` (xem toàn văn).

## 3. `GET /api/notes` (mở rộng)

Query (đều tùy chọn):

| Tham số | Ràng buộc | Ý nghĩa |
|---|---|---|
| `q` | ≤ 200 ký tự | Tìm trong tiêu đề + nhãn + nội dung, **không phân biệt dấu và hoa thường** (`tam giu` khớp "Tạm giữ", `đ` = `d`). Mỗi từ phải xuất hiện (AND), ở bất kỳ đâu, kể cả giữa từ ("giu khan" khớp "tạm giữ … khẩn cấp"). Dấu câu bị bỏ qua. Tối đa 8 từ đầu được dùng. |
| `chapter` | ≤ 8 ký tự | Số chương (`VII`) hoặc `none` = ghi chú chưa xếp chương. |
| `limit` | 1–100 | Cỡ trang. **Bỏ trống = cách gọi cũ**: trả tối đa 500 ghi chú. |
| `offset` | 0–10000 | Vị trí bắt đầu. |

Sắp xếp: `updated_at` mới nhất trước.

```json
{ "notes": [ /* NoteOut */ ], "has_more": true, "next_offset": 20 }
```

Trang sau: gọi lại với `offset = next_offset`. Chỉ trả ghi chú của chính người gọi.

## 4. `GET /api/notes/{note_id}` (mới)

Trả một `NoteOut`. 404 nếu không phải của người gọi.

## 5. `POST /api/notes`, `PUT /api/notes/{note_id}` (mở rộng)

Body thêm `chapter` (tùy chọn):

```json
{ "title": "Biện pháp ngăn chặn", "content": "Tạm giữ: Điều 117…", "tag": null, "chapter": "VII" }
```

- `chapter` phải là một `number` của mục 1, hoặc `null` để bỏ chương; sai thì 422 `invalid_chapter`. (Khi `features.chapters = false`, backend chỉ kiểm dạng số La Mã.)
- **PUT không gửi trường `chapter` thì giữ nguyên chương đã lưu** (trang cũ không biết trường này). Muốn bỏ chương: gửi `"chapter": null`.
- Trả `NoteOut` đã có `cited_articles` và `suggested_chapter` tính từ nội dung vừa lưu (không gọi LLM).

## 6. `POST /api/notes/analyze` (mới)

Tính `cited_articles` và `suggested_chapter` cho nội dung **chưa lưu** (ô soạn thảo), cùng cách như khi lưu. Không lưu gì, không gọi LLM. Nên gọi có debounce (ví dụ 800 ms) và không quá 60/phút.

```json
// request
{ "title": null, "content": "Tạm giữ theo Điều 117, thời hạn Điều 118." }
// response
{ "cited_articles": [ { "document": "BLTTHS", "dieu_number": "117", "…": "…" } ], "suggested_chapter": "VII" }
```

`cited_articles: null` khi Qdrant không đọc được.

## 7. `POST /api/notes/ask` (mở rộng, SSE)

Luồng sự kiện **không đổi**: `status` → (`status` "Đang kiểm lại trích dẫn..." nếu sinh lại) → `answer_delta` (đúng một lần, đã qua Rule 9 theo cặp và các guard) → `citations` → `done`; hoặc `error` rồi đóng.

Body:

| Trường | Ghi chú |
|---|---|
| `question` | bắt buộc, 1–2000 ký tự (như cũ) |
| `passage` | 1–3000 ký tự. **Bắt buộc** khi `scope = "selection"`; **không được gửi** khi `scope = "note"` |
| `conversation_id` | như cũ |
| `note_id` (mới) | ghi chú đang hỏi. Có trường này thì câu trả lời được **lưu vào lịch sử của ghi chú** (mục 8). Không phải của người gọi: 404 (trước khi stream) |
| `scope` (mới) | `"selection"` (mặc định, như cũ) hoặc `"note"` = hỏi **cả ghi chú**, cần `note_id` |

Ví dụ hỏi cả ghi chú (không cần bôi đen):

```json
{ "question": "Ghi chú này có đúng với luật không?", "scope": "note", "note_id": "6f1c…",
  "conversation_id": null }
```

- Backend đọc ghi chú (tiêu đề + nội dung) làm "đoạn" và đối chiếu y như đoạn bôi đen: cùng prompt, cùng che Điều chưa xác thực, cùng Rule 9 theo cặp (1 lần sinh lại, vẫn sai thì câu thay thế cố định), cùng guard chép nguyên văn.
- Giới hạn: tiêu đề + nội dung ≤ `limits.note_ask_max_chars` (3000, bằng giới hạn đoạn bôi đen; cùng cỡ prompt, cùng độ trễ đã đo). Dài hơn: **422 `note_too_long`**, mô hình không được gọi. Giao diện nên: tắt nút "Hỏi AI cả ghi chú" khi `title.length + 1 + content.length > 3000` (khi không có tiêu đề: `content.length > 3000`) và nhắc "Ghi chú dài quá 3000 ký tự. Hãy bôi đen phần muốn kiểm tra." Câu trả lời vẫn gọi phần được kiểm là "đoạn bạn chọn" (prompt không đổi).
- Tần suất: cùng route, cùng 10/phút.
- Request không có `note_id` chạy y hệt trước (không đọc thêm gì).

## 8. Lịch sử hỏi AI theo ghi chú (mới)

### `GET /api/notes/{note_id}/ai-history?limit=50`

`limit` 1–50, mới nhất trước. 404 nếu ghi chú không phải của người gọi.

```json
{
  "available": true,
  "items": [
    {
      "id": "a91e…", "note_id": "6f1c…", "scope": "selection",
      "question": "Đoạn này đúng không?",
      "answer": "Sai. Đoạn bạn chọn ghi …, nhưng theo Điều 118 Bộ luật Tố tụng hình sự quy định là … - bạn nên kiểm tra lại.",
      "citations": [ { "dieu_number": "118", "dieu_title": "Thời hạn tạm giữ",
                       "law_version": "BLTTHS 2015 (số 101/2015/QH13, sửa đổi bổ sung 2021)" } ],
      "is_fallback": false, "conversation_id": "0b7d…", "created_at": "2026-12-04T08:12:00+00:00"
    }
  ]
}
```

- `answer` là đúng câu trả lời sinh viên đã thấy (sau Rule 9). `citations` cùng dạng chip của Chat.
- `scope = "selection"`: chỉ lưu là đã hỏi một đoạn; **nội dung đoạn không được lưu**.
- Mục mới xuất hiện sau sự kiện `done` của `/ask`: gọi lại `GET` này sau `done`.
- `available: false` (migration chưa chạy): `items` rỗng, ẩn khung lịch sử.

### `DELETE /api/notes/{note_id}/ai-history/{item_id}`

204. 404 nếu mục không tồn tại, không thuộc ghi chú đó, hoặc không phải của người gọi.

### Xóa ghi chú

`DELETE /api/notes/{note_id}` xóa luôn toàn bộ lịch sử của ghi chú (khóa ngoại `ON DELETE CASCADE`). Lượt hỏi vẫn còn trong lịch sử hội thoại Vở ghi (`chat_query_logs`, `source='notes'`) như trước.

## 9. Thay đổi cơ sở dữ liệu

`backend/migrations/0015_user_notes_v2.sql` (người dùng tự chạy trong Supabase SQL Editor): thêm `user_notes.chapter`, `search_text`, `cited_articles`, hai chỉ mục; bảng `user_note_ai_history` (RLS bật, không policy). Ghi chú lưu trước migration được backend tự bù `search_text` và `cited_articles` ở lần đọc danh sách đầu tiên (không đổi `updated_at`).
