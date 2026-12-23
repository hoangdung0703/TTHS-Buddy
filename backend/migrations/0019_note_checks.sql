-- B7: Contradiction check cache and daily usage log for study notes (docs/vo-ghi/API-CONTRACT.md).
-- Run once manually in the Supabase SQL editor, same as migrations 0001-0018.
-- Idempotent (IF NOT EXISTS) and wrapped in a transaction.
--
-- Two tables:
-- - public.user_note_checks: caches high-confidence guard-verified contradiction flags per
--   (user_id, note_id, content_hash, prompt_version); deleted with the note (ON DELETE CASCADE).
-- - public.user_note_check_usage_log: one row per live LLM check for daily user/global limits; NO
--   foreign key cascade so deleting a note never resets the daily quota.
--
-- Backend tolerates these tables being absent before migration 0019 is applied: all pre-existing
-- Vở ghi endpoints continue normally and B7 check endpoints return 503 note_check_unavailable.

begin;

create table if not exists public.user_note_checks (
    id uuid primary key default gen_random_uuid(),
    user_id uuid not null,
    note_id uuid not null references public.user_notes (id) on delete cascade,
    content_hash text not null,
    prompt_version text not null,
    cited_articles jsonb not null default '[]'::jsonb,
    flags jsonb not null default '[]'::jsonb,
    checked_at timestamptz not null default now(),
    created_at timestamptz not null default now()
);

create unique index if not exists user_note_checks_cache_key_uidx
    on public.user_note_checks (user_id, note_id, content_hash, prompt_version);

create index if not exists user_note_checks_user_note_checked_idx
    on public.user_note_checks (user_id, note_id, checked_at desc);

create table if not exists public.user_note_check_usage_log (
    id uuid primary key default gen_random_uuid(),
    user_id uuid not null,
    created_at timestamptz not null default now()
);

create index if not exists user_note_check_usage_log_created_idx
    on public.user_note_check_usage_log (created_at);

create index if not exists user_note_check_usage_log_user_created_idx
    on public.user_note_check_usage_log (user_id, created_at);

-- RLS enabled with no policies: only the backend (service-role key) may access these tables.
alter table public.user_note_checks enable row level security;
alter table public.user_note_check_usage_log enable row level security;

commit;
