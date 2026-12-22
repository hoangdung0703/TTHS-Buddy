-- LLM token usage telemetry across Chat RAG, Notes ask, and Mock Trial.
-- Run once manually in the Supabase SQL editor, same as migrations 0001-0015.
-- Idempotent (IF NOT EXISTS) and wrapped in a transaction.
--
-- Design notes:
-- - One row per HTTP request that made at least one Gemini generation or embedding call
--   (llm_calls > 0 or embed_calls > 0). Requests with 0 calls are skipped.
-- - No foreign keys on user_id or trial_session_id so deleting a user, note, or mock trial
--   never deletes historical cost data.
-- - Never stores any user text, prompt, question, passage, or model answer.
-- - The 4 token columns store raw values from Gemini's usageMetadata (promptTokenCount,
--   candidatesTokenCount, thoughtsTokenCount, cachedContentTokenCount) without summing or inferring.
-- - Backend tolerates this table being absent before the migration is run (logs a warning and
--   continues) and starts writing automatically once applied, without a restart.

begin;

create table if not exists public.llm_usage_events (
    id uuid primary key default gen_random_uuid(),
    created_at timestamptz not null default now(),
    user_id uuid,
    source text not null check (source in ('chat', 'notes', 'trial')),
    path text,
    outcome text not null check (outcome in ('ok', 'cancelled', 'error')),
    trial_session_id uuid,
    llm_calls integer not null default 0,
    embed_calls integer not null default 0,
    embed_chars integer not null default 0,
    prompt_tokens integer not null default 0,
    output_tokens integer not null default 0,
    thinking_tokens integer not null default 0,
    cached_tokens integer not null default 0,
    by_model jsonb not null default '{}'::jsonb
);

create index if not exists llm_usage_events_created_idx
    on public.llm_usage_events (created_at);

create index if not exists llm_usage_events_source_created_idx
    on public.llm_usage_events (source, created_at);

create index if not exists llm_usage_events_trial_session_idx
    on public.llm_usage_events (trial_session_id)
    where trial_session_id is not null;

-- RLS enabled with no policies: only the backend (service-role key) may read or write this table.
alter table public.llm_usage_events enable row level security;

commit;
