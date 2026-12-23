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
| 422 | `note_too_long` | hỏi AI cả ghi chú dài quá `limits.note_ask_max_chars` (mục 6), hoặc kiểm tra mâu thuẫn B7 dài quá 6.000 ký tự (mục 11) |
| 422 | `note_no_articles` | tạo trắc nghiệm từ ghi chú (mục 10) hoặc kiểm tra mâu thuẫn B7 (mục 11) nhưng ghi chú chưa nêu Điều BLTTHS/BLHS nào có trong corpus |
| 429 | `rate_limit_exceeded` | 60/phút cho route thường, 10/phút cho `POST /api/notes/ask`, `POST /api/notes/{note_id}/quizzes` và `POST /api/notes/{note_id}/check` |
| 429 | `note_quiz_daily_limit` / `note_quiz_global_daily_limit` | vượt hạn mức tạo trắc nghiệm từ ghi chú trong ngày (mục 10) |
| 429 | `note_check_daily_limit` / `note_check_global_daily_limit` | vượt hạn mức kiểm tra mâu thuẫn ghi chú trong ngày (mục 11) |
| 502 | `note_quiz_generation_failed` | sau tối đa 1 lần sinh lại vẫn còn dưới 3 câu đạt guard (mục 10) |
| 502 | `note_check_failed` | sau tối đa 1 lần thử lại vẫn không đọc được JSON hợp lệ khi kiểm tra mâu thuẫn (mục 11) |
| 503 | `note_quiz_unavailable` / `note_quiz_corpus_unavailable` | chưa chạy migration 0017 hoặc Qdrant không đọc được (mục 10) |
| 503 | `note_check_unavailable` / `note_check_corpus_unavailable` | chưa chạy migration 0019 hoặc Qdrant không đọc được (mục 11) |
| 503 | `notes_pin_unavailable` | yêu cầu đổi `is_pinned` qua `PATCH /api/notes/{note_id}` khi chưa chạy migration 0018 (mục 5) |
| 503 / 500 | `data_unavailable` / `data_read_failed` | Supabase lỗi |

**Khi migration 0015 chưa chạy** (`features.note_fields` / `features.ai_history` = `false` ở mục 1): mọi route vẫn chạy. `chapter`, `cited_articles`, `suggested_chapter` trả `null`; lưu `chapter` không báo lỗi nhưng không được giữ; tìm `q` vẫn đúng (lọc trong backend); lọc `chapter=<số>` trả rỗng; lịch sử hỏi AI không được lưu, `GET` lịch sử trả `available: false`. Sau khi chạy migration, backend tự nhận, không cần khởi động lại.

**Khi migration 0018 chưa chạy** (cột `is_pinned`, `pinned_at` chưa có trên `user_notes`): `GET /api/notes` (kể cả `sort`), `GET /api/notes/{id}`, tạo/sửa ghi chú thông thường (`POST`/`PUT`/`PATCH` không có `is_pinned`) vẫn trả `200`/`201` bình thường với `is_pinned: false`, `pinned_at: null`. Riêng `PATCH /api/notes/{note_id}` có `is_pinned` trả `503 notes_pin_unavailable`. Sau khi chạy migration 0018, backend tự nhận mà không cần khởi động lại.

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
  "features": { "chapters": true, "note_fields": true, "ai_history": true, "note_quiz": false, "note_check": false },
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
  "suggested_chapter": "VII",
  "is_pinned": false,
  "pinned_at": null
}
```

| Trường | Kiểu | Ý nghĩa |
|---|---|---|
| `chapter` | `string \| null` | Chương người dùng **tự chọn** (số La Mã từ mục 1). `null` = chưa xếp chương. |
| `cited_articles` | `array \| null` | Các Điều BLTTHS/BLHS ghi chú nhắc tới **và có thật trong corpus**, theo thứ tự xuất hiện, không trùng cặp (văn bản, Điều), tối đa 60. `null` = chưa tính được (Qdrant lỗi lúc lưu, hoặc migration chưa chạy); backend tự tính lại ở lần đọc danh sách sau. `[]` = không nhắc Điều nào. |
| `suggested_chapter` | `string \| null` | Gợi ý bằng code: chương chứa nhiều Điều BLTTHS nhất trong `cited_articles` (hòa thì lấy chương nhắc trước). Chỉ là gợi ý: **không bao giờ tự gán** vào `chapter`. `null` khi không nhắc Điều BLTTHS nào. |
| `is_pinned` | `boolean` | Ghi chú có đang được ghim lên đầu danh sách hay không (migration 0018; mặc định `false` trước khi áp migration). |
| `pinned_at` | `string \| null` | Thời điểm ISO UTC khi ghim ghi chú; `null` khi chưa ghim hoặc đã bỏ ghim. |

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
| `sort` | `"updated_at"` \| `"created_at"` \| `"title"` | Kiểu sắp xếp (mặc định `"updated_at"`). Giá trị khác trả `422 validation_error`. |
| `limit` | 1–100 | Cỡ trang. **Bỏ trống = cách gọi cũ**: trả tối đa 500 ghi chú. |
| `offset` | 0–10000 | Vị trí bắt đầu. |

Sắp xếp: luôn đưa ghi chú đã ghim lên đầu (`is_pinned desc, pinned_at desc nulls last`), sau đó theo `sort` (`updated_at desc`, `created_at desc`, hoặc `title asc nulls last`), hòa thì `id desc`. Trước khi chạy migration 0018, vẫn áp `sort` trên các cột sẵn có.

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

### `PATCH /api/notes/{note_id}` (mới)

Cập nhật từng phần ghi chú; cho phép gửi `is_pinned` độc lập hoặc kết hợp với `title`, `content`, `tag`, `chapter`:

```json
// ghim hoặc bỏ ghim riêng
{ "is_pinned": true }
// hoặc cập nhật kết hợp
{ "title": "Biện pháp ngăn chặn", "chapter": "VII", "is_pinned": false }
```

- Khi `is_pinned = true`: server đặt `pinned_at = now()`; khi `is_pinned = false`: đặt `pinned_at = null`.
- Chỉ đổi `is_pinned` không làm thay đổi `updated_at`. Khi có gửi `title`/`content`/`tag`/`chapter`, server cập nhật `updated_at`, `search_text` và `cited_articles` như `PUT`.
- Body rỗng `{}`, `content: null`, hoặc `is_pinned: null` → `422 validation_error`. `chapter` không hợp lệ → `422 invalid_chapter`.
- Ownership 404-not-403: ghi chú không tồn tại hoặc của người khác → `404`.
- Nếu migration 0018 chưa chạy mà request có gửi `is_pinned` → `503 notes_pin_unavailable`. Request `PATCH` không gửi `is_pinned` vẫn trả `200` bình thường.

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

- Backend đọc ghi chú (tiêu đề + nội dung) và đối chiếu theo cùng cơ chế an toàn như đoạn bôi đen (che Điều chưa xác thực, Rule 9 theo cặp, 1 lần sinh lại, guard chép nguyên văn), nhưng dùng khung prompt và câu dự phòng gọi là **"ghi chú của bạn"** (thay vì `"đoạn bạn chọn"` như ở `scope = "selection"`).
- Giới hạn: tiêu đề + nội dung ≤ `limits.note_ask_max_chars` (3000, bằng giới hạn đoạn bôi đen; cùng cỡ prompt, cùng độ trễ đã đo). Dài hơn: **422 `note_too_long`**, mô hình không được gọi. Giao diện nên: tắt nút "Hỏi AI cả ghi chú" khi `title.length + 1 + content.length > 3000` (khi không có tiêu đề: `content.length > 3000`) và nhắc "Ghi chú dài quá 3000 ký tự. Hãy bôi đen phần muốn kiểm tra."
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
- **Trần lưu trữ: tối đa 50 mục mới nhất cho mỗi cặp `(user_id, note_id)`**. Sau mỗi lần lưu thành công, backend tự xóa (prune) các mục cũ nhất vượt quá 50 (fail-open: nếu bước xóa lỗi chỉ ghi log cảnh báo ngắn, không ảnh hưởng câu trả lời).
- `available: false` (migration chưa chạy): `items` rỗng, ẩn khung lịch sử.

### `DELETE /api/notes/{note_id}/ai-history/{item_id}`

204. 404 nếu mục không tồn tại, không thuộc ghi chú đó, hoặc không phải của người gọi.

### Xóa ghi chú

`DELETE /api/notes/{note_id}` xóa luôn toàn bộ lịch sử của ghi chú (khóa ngoại `ON DELETE CASCADE`). Lượt hỏi vẫn còn trong lịch sử hội thoại Vở ghi (`chat_query_logs`, `source='notes'`) như trước.

## 9. Thay đổi cơ sở dữ liệu

- `backend/migrations/0015_user_notes_v2.sql` (người dùng tự chạy trong Supabase SQL Editor): thêm `user_notes.chapter`, `search_text`, `cited_articles`, hai chỉ mục; bảng `user_note_ai_history` (RLS bật, không policy). Ghi chú lưu trước migration được backend tự bù `search_text` và `cited_articles` ở lần đọc danh sách đầu tiên (không đổi `updated_at`).
- `backend/migrations/0017_note_quizzes.sql` (người dùng tự chạy trong Supabase SQL Editor): tạo `public.user_note_quizzes` (`ON DELETE CASCADE` theo `user_notes(id)`) và `public.user_note_quiz_usage_log` (không khóa ngoại cascade để xóa ghi chú không reset hạn mức ngày), cả hai bật RLS không policy. Tách biệt hoàn toàn với `quiz_attempts` và `ingestion/question_bank.json`.
- `backend/migrations/0018_user_notes_pin.sql` (người dùng tự chạy trong Supabase SQL Editor): thêm `user_notes.is_pinned` (`boolean not null default false`), `user_notes.pinned_at` (`timestamptz`) và chỉ mục `user_notes_user_pin_updated_idx` (`user_id, is_pinned desc, pinned_at desc nulls last, updated_at desc`). Giữ nguyên RLS hiện có.
- `backend/migrations/0019_note_checks.sql` (người dùng tự chạy trong Supabase SQL Editor): tạo `public.user_note_checks` (`ON DELETE CASCADE` theo `user_notes(id)`, unique index theo `(user_id, note_id, content_hash, prompt_version)`) và `public.user_note_check_usage_log` (không khóa ngoại cascade để xóa ghi chú không reset hạn mức ngày), cả hai bật RLS không policy.

## 10. Trắc nghiệm ôn tập từ ghi chú (B8-1)

Bật theo cờ môi trường `NOTE_QUIZ_ENABLED=true` (mặc định `false`), tùy chọn giới hạn thử nghiệm qua `NOTE_QUIZ_ALLOWED_EMAILS`, và hạn mức `NOTE_QUIZ_DAILY_USER_LIMIT` (mặc định `5`/người/ngày giờ Việt Nam) + `NOTE_QUIZ_GLOBAL_DAILY_LIMIT` (mặc định `100`/ngày).

- `GET /api/notes/config` trả `features.note_quiz: true` chỉ khi cờ đang bật cho người gọi **và** migration `0017` đã có sẵn bảng.
- Khi cờ tắt hoặc email không nằm trong `NOTE_QUIZ_ALLOWED_EMAILS`: mọi route dưới đây trả `404` (`{"detail": "Not Found"}`).
- Khi chưa áp migration `0017`: mọi endpoint hiện có của Vở ghi chạy bình thường 100%; mọi route dưới đây trả `503` (`note_quiz_unavailable`).

### `GET /api/notes/quizzes?limit=50`
Danh sách tất cả bộ đề ôn tập đã tạo từ Vở ghi của người gọi (mới nhất trước), dùng cho trang `/quiz` hoặc tổng hợp trên `/notes`.

```json
{
  "quizzes": [
    {
      "id": "b7c1…",
      "note_id": "6f1c…",
      "note_title": "Biện pháp ngăn chặn",
      "question_count": 5,
      "cited_articles": [
        { "document": "BLTTHS", "law_version": "…", "dieu_number": "118",
          "dieu_title": "Thời hạn tạm giữ", "chapter": "VII" }
      ],
      "last_score": 4,
      "last_total": 5,
      "last_submitted_at": "2026-12-22T10:30:00+00:00",
      "created_at": "2026-12-22T10:20:00+00:00"
    }
  ]
}
```

### `POST /api/notes/{note_id}/quizzes`
Sinh bộ câu hỏi trắc nghiệm 4 lựa chọn từ các Điều BLTTHS/BLHS được nhắc trong ghi chú (tối đa 8 Điều ưu tiên theo tần suất xuất hiện, trần ngữ cảnh 12.000 ký tự, chỉ dựa trên văn bản luật, qua guard MCQ + `evidence_quote` + Rule 9 theo cặp, sinh lại tối đa 1 lần, fail-closed `502 note_quiz_generation_failed` nếu còn < 3 câu đạt). Tần suất `10/phút`.

Trả `201 Created` với `NoteQuizDetailResponse` (đáp án `mcq_correct`, `explanation`, `evidence_quote` **bị ẩn** trước khi nộp bài):

```json
{
  "id": "b7c1…",
  "note_id": "6f1c…",
  "note_title": "Biện pháp ngăn chặn",
  "question_count": 5,
  "cited_articles": [ /* CitedArticle[] */ ],
  "questions": [
    {
      "question_id": "nq-1",
      "question_text": "Theo Điều 118 Bộ luật Tố tụng hình sự, thời hạn tạm giữ ban đầu không quá bao nhiêu ngày?",
      "mcq_options": ["02 ngày", "03 ngày", "05 ngày", "07 ngày"],
      "source_document": "BLTTHS",
      "dieu_number": "118"
    }
  ],
  "last_score": null,
  "last_total": null,
  "last_submitted_at": null,
  "created_at": "2026-12-22T10:20:00+00:00"
}
```

- Ghi chú không nhắc Điều hợp lệ nào → `422 note_no_articles`.
- Vượt hạn mức ngày → `429 note_quiz_daily_limit` hoặc `429 note_quiz_global_daily_limit`.
- Token mọi lần gọi (kể cả retry/fail) được ghi vào telemetry (`source="notes"`, `path="notes_quiz"`) và `llm_usage_events`.

### `GET /api/notes/{note_id}/quizzes?limit=50`
Danh sách bộ đề đã tạo của riêng ghi chú `note_id` (`NoteQuizListResponse`). `404` nếu ghi chú không thuộc người gọi.

### `GET /api/notes/{note_id}/quizzes/{quiz_id}`
Lấy lại một bộ đề để làm hoặc làm lại (`NoteQuizDetailResponse`, luôn ẩn đáp án & giải thích). `404` nếu không tồn tại hoặc không thuộc người gọi.

### `POST /api/notes/{note_id}/quizzes/{quiz_id}/submit`
Chấm điểm phía server và lưu `last_score`, `last_total`, `last_answers`, `last_submitted_at`.

```json
// request
{
  "answers": [
    { "question_id": "nq-1", "selected_option": "03 ngày" }
  ]
}
// response
{
  "quiz_id": "b7c1…",
  "note_id": "6f1c…",
  "score": 4,
  "total": 5,
  "saved": true,
  "results": [
    {
      "question_id": "nq-1",
      "is_correct": true,
      "mcq_correct": "03 ngày",
      "source_document": "BLTTHS",
      "dieu_number": "118",
      "evidence_quote": "Thời hạn tạm giữ không quá 03 ngày kể từ khi Cơ quan điều tra",
      "explanation": "Theo khoản 1 Điều 118 Bộ luật Tố tụng hình sự, thời hạn tạm giữ không quá 03 ngày."
    }
  ]
}
```

- `question_id` không thuộc bộ đề hoặc trùng lặp → `400 note_quiz_invalid_answer`.
- Nếu lưu kết quả vào DB thất bại sau khi đã chấm: vẫn trả điểm thật với `saved: false`.

### `DELETE /api/notes/{note_id}/quizzes/{quiz_id}`
`204 No Content`. `404` nếu không tồn tại hoặc không thuộc người gọi. Xóa bộ đề không hoàn lại hạn mức ngày trong `user_note_quiz_usage_log`.

## 11. Phát hiện ghi chú mâu thuẫn với luật (B7)

Bật theo cờ môi trường `NOTE_CHECK_ENABLED=true` (mặc định `false`), tùy chọn giới hạn thử nghiệm qua `NOTE_CHECK_ALLOWED_EMAILS`, và hạn mức `NOTE_CHECK_DAILY_USER_LIMIT` (mặc định `30`/người/ngày giờ Việt Nam) + `NOTE_CHECK_GLOBAL_DAILY_LIMIT` (mặc định `300`/ngày).

- `GET /api/notes/config` trả `features.note_check: true` chỉ khi cờ đang bật cho người gọi **và** migration `0019` đã có sẵn bảng.
- Khi cờ tắt hoặc email không nằm trong `NOTE_CHECK_ALLOWED_EMAILS`: mọi route dưới đây trả `404` (`{"detail": "Not Found"}`).
- Khi chưa áp migration `0019`: mọi endpoint Vở ghi hiện có chạy bình thường 100%; hai route dưới đây trả `503` (`note_check_unavailable`).

### `GET /api/notes/{note_id}/check`
Đọc trạng thái cache kiểm tra mâu thuẫn mới nhất của ghi chú (0 lời gọi LLM, không trừ hạn mức ngày). `404` nếu ghi chú không thuộc người gọi.

- Bản ghi mới nhất trong `user_note_checks` khớp `content_hash` (SHA-256 của tiêu đề + nội dung hiện tại) và `prompt_version` (`b7-v1`) → `status: "fresh"`, trả kèm `flags` (chỉ các cờ `confidence: "high"` đã qua guard).
- Đã từng kiểm nhưng nội dung hoặc `prompt_version` đã đổi → `status: "stale"`, `flags: []`.
- Chưa từng kiểm → `status: "none"`, `checked_at: null`, `flags: []`.

```json
{
  "status": "fresh",
  "cached": null,
  "note_id": "6f1c…",
  "content_hash": "9f86d081…",
  "prompt_version": "b7-v1",
  "checked_at": "2026-12-23T03:00:00Z",
  "cited_articles": [
    { "document": "BLTTHS", "law_version": "…", "dieu_number": "118",
      "dieu_title": "Thời hạn tạm giữ", "chapter": "VII" }
  ],
  "flags": [
    {
      "source_document": "BLTTHS",
      "dieu_number": "118",
      "note_excerpt": "thời hạn tạm giữ ban đầu không quá 05 ngày",
      "law_quote": "Thời hạn tạm giữ không quá 03 ngày kể từ khi Cơ quan điều tra",
      "category": "number_or_deadline",
      "confidence": "high",
      "brief_reason": "Nên đối chiếu lại thời hạn tạm giữ ban đầu tại Điều 118 BLTTHS (không quá 03 ngày)."
    }
  ]
}
```

### `POST /api/notes/{note_id}/check`
Chạy kiểm tra mâu thuẫn khi người dùng bấm nút. Tần suất `10/phút`.

- Kiểm tra đầu vào trước khi gọi LLM: tiêu đề + nội dung > `6.000` ký tự → `422 note_too_long`; không nhắc Điều BLTTHS/BLHS hợp lệ nào → `422 note_no_articles` (0 LLM).
- **Hit cache** theo `(user_id, note_id, content_hash, prompt_version)`: trả `200 OK` với `status: "fresh"`, `cached: true` (0 lời gọi LLM, **không trừ hạn mức ngày**, không ghi `llm_usage_events`).
- **Miss cache**: kiểm tra hạn mức ngày trong `user_note_check_usage_log` (fail-closed: `503 note_check_unavailable` nếu bảng lỗi, `429 note_check_daily_limit` / `note_check_global_daily_limit` nếu vượt trần). Nạp tối đa 8 Điều (ưu tiên theo tần suất, trần ngữ cảnh 12.000 ký tự, 0 embedding/HyDE/re-rank), che Điều ngoài corpus trong ghi chú, gọi 1 lượt Gemini JSON (`thinking_level="low"`, `temperature=0.0`; thử lại tối đa 1 lần chỉ khi lỗi parse JSON), lọc fail-closed từng cờ (khớp `note_excerpt`, khớp `law_quote` sau lọc rác PDF, Rule 9 trên `brief_reason`, khử trùng lặp, chỉ lưu và trả `confidence == "high"`), upsert `user_note_checks`, ghi usage log, và trả `status: "fresh"`, `cached: false`.
- Token mọi lần gọi thật được ghi vào telemetry (`source="notes"`, `path="notes_check"`) và `llm_usage_events`.
