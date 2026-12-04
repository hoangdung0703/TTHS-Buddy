-- Vở ghi v2 (docs/vo-ghi/API-CONTRACT.md): chương, accent-insensitive search, cited Điều, and the
-- per-note history of "Hỏi AI". Run once manually in the Supabase SQL editor, same as 0001-0014.
-- Safe to run again: every statement is IF NOT EXISTS. The backend works before this is applied
-- (the v2 fields come back empty, history is not stored) and picks the new schema up without a
-- restart once it is.
begin;

-- BLTTHS chương number as in the corpus ("VII"), chosen by the student; NULL = none. Validated by
-- the backend against the chương list built from the corpus (GET /api/notes/config).
alter table user_notes add column if not exists chapter text;
-- title + tag + content, lower case, without diacritics (đ -> d), written by the backend on every
-- save (notes_service.normalize_search_text). Search is `ilike '%word%'` on this column, inside
-- one user's rows.
alter table user_notes add column if not exists search_text text;
-- [{document, law_version, dieu_number, dieu_title, chapter}] - the BLTTHS/BLHS Điều the note
-- names that exist in the corpus. NULL = not computed yet (filled lazily by the backend).
alter table user_notes add column if not exists cited_articles jsonb;

create index if not exists user_notes_user_chapter_idx
    on user_notes (user_id, chapter, updated_at desc);
-- Small partial index for the lazy backfill of rows saved before this migration.
create index if not exists user_notes_derived_pending_idx
    on user_notes (user_id)
    where search_text is null or cited_articles is null;

create table if not exists user_note_ai_history (
    id uuid primary key default gen_random_uuid(),
    user_id uuid not null,
    -- Deleting a note deletes its history.
    note_id uuid not null references user_notes (id) on delete cascade,
    -- 'selection' = a passage the student selected (the passage itself is never stored);
    -- 'note' = the whole note.
    scope text not null check (scope in ('selection', 'note')),
    question text not null,
    -- The answer as shown to the student, after rule 9 and the other guards.
    answer text not null,
    citations jsonb not null default '[]'::jsonb,
    is_fallback boolean not null default false,
    conversation_id uuid,
    created_at timestamptz not null default now()
);

create index if not exists user_note_ai_history_note_idx
    on user_note_ai_history (user_id, note_id, created_at desc);
-- The cascade looks rows up by note_id alone.
create index if not exists user_note_ai_history_note_id_idx
    on user_note_ai_history (note_id);

-- RLS on with no policies, as for every table here: the backend uses the service-role key, and
-- nobody else may read a student's notes or questions.
alter table user_note_ai_history enable row level security;

commit;
