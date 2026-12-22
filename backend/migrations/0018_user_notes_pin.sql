-- Vở ghi: ghim ghi chú (is_pinned, pinned_at) và chỉ mục hỗ trợ sắp xếp ghim lên đầu.
-- Chạy tay một lần trong Supabase SQL Editor, cùng quy trình với migrations/0001-0017.
-- An toàn khi chạy lại (IF NOT EXISTS). Trước khi áp migration này, backend tự chạy ở chế độ
-- tương thích ngược (trả is_pinned=false, pinned_at=null; đổi ghim trả 503 notes_pin_unavailable)
-- và tự nhận cột mới ngay sau khi chạy mà không cần khởi động lại.
begin;

alter table public.user_notes add column if not exists is_pinned boolean not null default false;
alter table public.user_notes add column if not exists pinned_at timestamptz;

create index if not exists user_notes_user_pin_updated_idx
    on public.user_notes (user_id, is_pinned desc, pinned_at desc nulls last, updated_at desc);

commit;
