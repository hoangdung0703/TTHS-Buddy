"""Read-only summary of Gemini token usage from public.llm_usage_events (migration 0016).

COUNTS ONLY. 0 Gemini calls. Never reads or prints any user text, question, answer, email, or
secret. Excludes evaluation/test accounts (emails starting with "tthsdiag" and EVAL_USER_EMAIL if
set in root .env) by default, matching backend/evaluation/rule9_prod_counts.py.

Usage (from backend/):
    python evaluation/llm_usage_summary.py
    python evaluation/llm_usage_summary.py 2026-12-22T00:00:00+00:00
    python evaluation/llm_usage_summary.py --include-test 2026-12-22T00:00:00+00:00
"""
from __future__ import annotations

import argparse
import logging
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from app.services.llm_usage_service import LLM_USAGE_EVENTS_TABLE
from app.services.notes_service import is_missing_schema

TOKEN_FIELDS = ("prompt_tokens", "output_tokens", "thinking_tokens", "cached_tokens")
COUNT_FIELDS = ("requests", "llm_calls", "embed_calls", "embed_chars", *TOKEN_FIELDS)
SELECT_COLUMNS = (
    "user_id,source,path,outcome,trial_session_id,"
    "llm_calls,embed_calls,embed_chars,prompt_tokens,output_tokens,thinking_tokens,cached_tokens,by_model"
)


def _empty_bucket() -> dict[str, int]:
    return {field: 0 for field in COUNT_FIELDS}


def _add_row(bucket: dict[str, int], row: dict[str, Any]) -> None:
    bucket["requests"] += 1
    bucket["llm_calls"] += int(row.get("llm_calls") or 0)
    bucket["embed_calls"] += int(row.get("embed_calls") or 0)
    bucket["embed_chars"] += int(row.get("embed_chars") or 0)
    for field in TOKEN_FIELDS:
        bucket[field] += int(row.get(field) or 0)


def aggregate_usage_rows(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Pure aggregation over llm_usage_events rows (used by CLI and unit tests)."""
    totals = _empty_bucket()
    by_source: dict[str, dict[str, int]] = {}
    by_path: dict[str, dict[str, int]] = {}
    by_model: dict[str, dict[str, int]] = {}
    trial_sessions: dict[str, dict[str, int]] = {}
    trial_without_session = 0

    for row in rows:
        _add_row(totals, row)
        source = str(row.get("source") or "unknown")
        path_key = f"{source}:{row.get('path') or '(none)'}"

        _add_row(by_source.setdefault(source, _empty_bucket()), row)
        _add_row(by_path.setdefault(path_key, _empty_bucket()), row)

        raw_models = row.get("by_model") or {}
        if isinstance(raw_models, dict):
            for model_name, stats in raw_models.items():
                if not isinstance(stats, dict):
                    continue
                bucket = by_model.setdefault(
                    str(model_name),
                    {"calls": 0, **{field: 0 for field in TOKEN_FIELDS}},
                )
                bucket["calls"] += int(stats.get("calls") or 0)
                for field in TOKEN_FIELDS:
                    bucket[field] += int(stats.get(field) or 0)

        if source == "trial":
            sid = row.get("trial_session_id")
            if sid:
                _add_row(trial_sessions.setdefault(str(sid), _empty_bucket()), row)
            else:
                trial_without_session += 1

    session_count = len(trial_sessions)
    if session_count:
        trial_session_avg = {
            "sessions": session_count,
            "requests_per_session": round(sum(s["requests"] for s in trial_sessions.values()) / session_count, 2),
            "llm_calls_per_session": round(sum(s["llm_calls"] for s in trial_sessions.values()) / session_count, 2),
            "prompt_tokens_per_session": round(
                sum(s["prompt_tokens"] for s in trial_sessions.values()) / session_count, 1
            ),
            "output_tokens_per_session": round(
                sum(s["output_tokens"] for s in trial_sessions.values()) / session_count, 1
            ),
            "thinking_tokens_per_session": round(
                sum(s["thinking_tokens"] for s in trial_sessions.values()) / session_count, 1
            ),
            "cached_tokens_per_session": round(
                sum(s["cached_tokens"] for s in trial_sessions.values()) / session_count, 1
            ),
            "requests_without_session_id": trial_without_session,
        }
    else:
        trial_session_avg = {
            "sessions": 0,
            "requests_without_session_id": trial_without_session,
        }

    return {
        "totals": totals,
        "by_source": dict(sorted(by_source.items())),
        "by_path": dict(sorted(by_path.items())),
        "by_model": dict(sorted(by_model.items())),
        "trial_per_session": trial_session_avg,
    }


def format_summary(summary: dict[str, Any], *, header: str) -> str:
    lines = [header]
    totals = summary["totals"]
    lines.append(
        f"\n[total] requests={totals['requests']} llm_calls={totals['llm_calls']} "
        f"embed_calls={totals['embed_calls']} embed_chars={totals['embed_chars']} "
        f"prompt={totals['prompt_tokens']} output={totals['output_tokens']} "
        f"thinking={totals['thinking_tokens']} cached={totals['cached_tokens']}"
    )

    if summary["by_source"]:
        lines.append("\n[by_source]")
        for source, b in summary["by_source"].items():
            lines.append(
                f"  {source}: requests={b['requests']} llm_calls={b['llm_calls']} "
                f"embed_calls={b['embed_calls']} embed_chars={b['embed_chars']} "
                f"prompt={b['prompt_tokens']} output={b['output_tokens']} "
                f"thinking={b['thinking_tokens']} cached={b['cached_tokens']}"
            )

    if summary["by_path"]:
        lines.append("\n[by_path]")
        for path_key, b in summary["by_path"].items():
            lines.append(
                f"  {path_key}: requests={b['requests']} llm_calls={b['llm_calls']} "
                f"embed_calls={b['embed_calls']} prompt={b['prompt_tokens']} "
                f"output={b['output_tokens']} thinking={b['thinking_tokens']} cached={b['cached_tokens']}"
            )

    if summary["by_model"]:
        lines.append("\n[by_model]")
        for model_name, b in summary["by_model"].items():
            lines.append(
                f"  {model_name}: calls={b['calls']} prompt={b['prompt_tokens']} "
                f"output={b['output_tokens']} thinking={b['thinking_tokens']} cached={b['cached_tokens']}"
            )

    trial = summary["trial_per_session"]
    if trial["sessions"] or trial["requests_without_session_id"]:
        lines.append("\n[trial_per_session]")
        if trial["sessions"]:
            lines.append(
                f"  sessions={trial['sessions']} "
                f"avg_requests={trial['requests_per_session']} avg_llm_calls={trial['llm_calls_per_session']} "
                f"avg_prompt={trial['prompt_tokens_per_session']} avg_output={trial['output_tokens_per_session']} "
                f"avg_thinking={trial['thinking_tokens_per_session']} avg_cached={trial['cached_tokens_per_session']}"
            )
        else:
            lines.append("  sessions=0")
        if trial["requests_without_session_id"]:
            lines.append(f"  requests_without_session_id={trial['requests_without_session_id']}")

    return "\n".join(lines)


def _excluded_user_ids(client: Any, eval_email: str) -> tuple[set[str], int]:
    excluded: set[str] = set()
    total, page = 0, 1
    while True:
        users = client.auth.admin.list_users(page=page, per_page=200)
        if not users:
            break
        for user in users:
            total += 1
            email = (user.email or "").lower()
            if email.startswith("tthsdiag") or (eval_email and email == eval_email):
                excluded.add(user.id)
        if len(users) < 200:
            break
        page += 1
    return excluded, total


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Summarise Gemini token usage from llm_usage_events.")
    parser.add_argument(
        "since",
        nargs="?",
        default=None,
        help="Optional ISO-8601 UTC lower bound (e.g. 2026-12-22T00:00:00+00:00).",
    )
    parser.add_argument(
        "--include-test",
        action="store_true",
        help="Include tthsdiag-* and EVAL_USER_EMAIL accounts instead of excluding them.",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    since = datetime.fromisoformat(args.since).isoformat() if args.since else None
    logging.disable(logging.CRITICAL)

    from dotenv import dotenv_values

    from app.core.config import create_supabase_client, get_settings

    client = create_supabase_client(get_settings())
    excluded: set[str] = set()
    total_users = 0
    eval_email = ""
    if not args.include_test:
        eval_email = (dotenv_values(BACKEND_ROOT.parent / ".env").get("EVAL_USER_EMAIL") or "").strip().lower()
        excluded, total_users = _excluded_user_ids(client, eval_email)

    rows: list[dict[str, Any]] = []
    start = 0
    try:
        while True:
            query = client.table(LLM_USAGE_EVENTS_TABLE).select(SELECT_COLUMNS)
            if since is not None:
                query = query.gte("created_at", since)
            page = query.order("created_at").range(start, start + 499).execute().data
            rows += page
            if len(page) < 500:
                break
            start += 500
    except Exception as error:  # noqa: BLE001
        if is_missing_schema(error):
            print(
                f"Table {LLM_USAGE_EVENTS_TABLE} does not exist yet "
                "(apply backend/migrations/0016_llm_usage_events.sql first)."
            )
            return 0
        raise

    kept = rows if args.include_test else [r for r in rows if r.get("user_id") not in excluded]
    since_label = since or "all time"
    if args.include_test:
        header = f"since {since_label}: {len(kept)} rows (test accounts included)"
    else:
        header = (
            f"since {since_label}: {len(rows)} rows; {len(rows) - len(kept)} from {len(excluded)} excluded "
            f"evaluation/test accounts (of {total_users}; EVAL_USER_EMAIL set: {bool(eval_email)})"
        )
    print(format_summary(aggregate_usage_rows(kept), header=header))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
