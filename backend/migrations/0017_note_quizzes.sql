-- B8-1: Practice quizzes generated from a student's study note (docs/vo-ghi/API-CONTRACT.md).
-- Run once manually in the Supabase SQL editor, same as migrations 0001-0016.
-- Idempotent (IF NOT EXISTS) and wrapped in a transaction.
--
-- Two tables, kept completely separate from static question_bank.json / quiz_attempts:
-- - public.user_note_quizzes: stores each generated quiz (including server-side answer key and
--   explanations) and the student's latest submission; deleted with the note (ON DELETE CASCADE).
-- - public.user_note_quiz_usage_log: one row per quiz creation for daily user/global limits; NO
--   foreign key cascade so deleting a note or quiz never resets the daily quota.
--
-- Backend tolerates these tables being absent before migration 0017 is applied: all pre-existing
-- Vở ghi endpoints continue normally and note-quiz endpoints return 503 note_quiz_unavailable.

begin;

create table if not exists public.user_note_quizzes (
    id uuid primary key default gen_random_uuid(),
    user_id uuid not null,
    note_id uuid not null references public.user_notes (id) on delete cascade,
    note_title_snapshot text,
    cited_articles jsonb not null default '[]'::jsonb,
    questions jsonb not null default '[]'::jsonb,
    question_count smallint not null check (question_count > 0),
    last_score smallint,
    last_total smallint,
    last_answers jsonb,
    last_submitted_at timestamptz,
    created_at timestamptz not null default now()
);

create index if not exists user_note_quizzes_user_created_idx
    on public.user_note_quizzes (user_id, created_at desc);

create index if not exists user_note_quizzes_user_note_created_idx
    on public.user_note_quizzes (user_id, note_id, created_at desc);

create index if not exists user_note_quizzes_note_id_idx
    on public.user_note_quizzes (note_id);

create table if not exists public.user_note_quiz_usage_log (
    id uuid primary key default gen_random_uuid(),
    user_id uuid not null,
    created_at timestamptz not null default now()
);

create index if not exists user_note_quiz_usage_log_created_idx
    on public.user_note_quiz_usage_log (created_at);

create index if not exists user_note_quiz_usage_log_user_created_idx
    on public.user_note_quiz_usage_log (user_id, created_at);

-- RLS enabled with no policies: only the backend (service-role key) may access these tables.
alter table public.user_note_quizzes enable row level security;
alter table public.user_note_quiz_usage_log enable row level security;

commit;
