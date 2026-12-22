# TTHS Buddy: hướng dẫn cho agent

## Quy tắc bắt buộc đầu mỗi session

- **Bắt buộc đọc `CLAUDE.md` đầu mỗi session** trước khi thực hiện bất kỳ thao tác nào.
- Tuân thủ mọi quy tắc cứng trong `CLAUDE.md` (Secret, Dữ liệu, Git, Migration, Môi trường, Gemini và pháp lý, Code) và quy ước báo cáo, kể cả khi prompt không nhắc lại.
- Nếu prompt mâu thuẫn với một quy tắc cứng trong `CLAUDE.md`, hoặc gặp lệnh bị chặn/từ chối: **dừng và hỏi/báo người dùng**, không tự chọn hay tìm đường vòng.

## Các skill của repo (bắt buộc đọc khi khớp điều kiện)

Trước khi thực hiện công việc thuộc phạm vi dưới đây, bắt buộc đọc đúng file `SKILL.md` tương ứng và làm theo hướng dẫn trong file đó:

| Skill | Đường dẫn | Khi nào bắt buộc đọc |
|---|---|---|
| `deploy-main` | `.claude/skills/deploy-main/SKILL.md` | Khi người dùng đã duyệt một nhánh và yêu cầu rõ ràng đưa lên `main` hoặc deploy (merge fast-forward, push, kiểm Vercel, nhắc deploy Render). Không dùng khi prompt chưa cho phép merge hay deploy. |
| `legal-citation-check` | `.claude/skills/legal-citation-check/SKILL.md` | Khi viết, sửa hoặc kiểm bất kỳ nội dung nào có nêu Điều, khoản, điểm, mức hình phạt, thời hạn hay thủ tục của BLTTHS/BLHS: chú giải, câu mẫu, prompt, luật kiểm (guard, form quyết định), test, tài liệu, báo cáo. |
| `gemini-live-run` | `.claude/skills/gemini-live-run/SKILL.md` | Trước mọi lần chạy có gọi Gemini thật (e2e thật, bench, probe, đo trước/sau) và khi viết hoặc sửa script gọi LLM thật. |
| `frontend-e2e` | `.claude/skills/frontend-e2e/SKILL.md` | Khi chạy, thêm hoặc sửa test e2e frontend (Playwright với backend giả), và khi kiểm thử bất kỳ thay đổi nào trong `frontend/`. |
| `ui-bug-measure` | `.claude/skills/ui-bug-measure/SKILL.md` | Khi sửa lỗi hiển thị, bố cục hoặc tương tác giao diện: khoảng trống thừa, phần tử đè nhau, cuộn sai, focus, z-index, hộp thoại, ngăn kéo, responsive. |
