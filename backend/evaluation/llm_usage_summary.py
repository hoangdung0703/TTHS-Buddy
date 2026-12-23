"""Read-only summary of Gemini token usage from public.llm_usage_events (migration 0016).

COUNTS ONLY. 0 Gemini calls. Never reads or prints any user text, question, answer, email, or
secret. Excludes evaluation/test accounts (emails starting with "tthsdiag" and EVAL_USER_EMAIL if
set in root .env) by default, matching backend/evaluation/rule9_prod_counts.py.

Usage (from backend/):
    python evaluation/llm_usage_summary.py
    python evaluation/llm_usage_summary.py 2026-12-22T00:00:00+00:00
    python evaluation/llm_usage_summary.py --include-test --by-day 2026-12-22T00:00:00+00:00
    python evaluation/llm_usage_summary.py --pricing-file /path/to/pricing.json
"""
from __future__ import annotations

import argparse
import json
import logging
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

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
VIETNAM_TZ = ZoneInfo("Asia/Ho_Chi_Minh")

# Official Google AI Studio pricing (Paid Tier, Standard, USD per 1M tokens).
# Notes:
# - gemini-3.1-pro-preview rates reflect the prompt <= 200k token tier.
# - gemini-embedding-001 ($0.15/1M) is used ONLY for a separate rough estimate from embed_chars
#   (embedContent returns no usageMetadata) and is NEVER added to LLM est_usd totals.
PRICING_UPDATED_AT = "2026-12-23"
PRICING_RATE_FIELDS = ("input", "cached_input", "output", "thinking")
DEFAULT_LLM_PRICING_PER_1M_USD: dict[str, dict[str, float]] = {
    "gemini-3.1-flash-lite": {
        "input": 0.25,
        "cached_input": 0.025,
        "output": 1.50,
        "thinking": 1.50,
    },
    "gemini-3.1-flash-lite-preview": {
        "input": 0.25,
        "cached_input": 0.025,
        "output": 1.50,
        "thinking": 1.50,
    },
    "gemini-3.1-pro-preview": {
        "input": 2.00,
        "cached_input": 0.20,
        "output": 12.00,
        "thinking": 12.00,
    },
}
DEFAULT_EMBEDDING_PRICE_PER_1M_USD = 0.15
DEFAULT_EMBED_CHARS_PER_TOKEN = 3.0


def normalize_model_name(model_name: str) -> str:
    """Strips surrounding whitespace and an optional 'models/' prefix."""
    cleaned = str(model_name or "").strip()
    if cleaned.startswith("models/"):
        cleaned = cleaned[len("models/"):]
    return cleaned


def _validate_rate_entry(model_name: str, entry: Any) -> dict[str, float]:
    if not isinstance(entry, dict):
        raise ValueError(f"Pricing entry for '{model_name}' must be a JSON object.")
    validated: dict[str, float] = {}
    for field in PRICING_RATE_FIELDS:
        if field not in entry:
            raise ValueError(f"Pricing entry for '{model_name}' is missing required key '{field}'.")
        val = entry[field]
        if isinstance(val, bool) or not isinstance(val, (int, float)) or val < 0:
            raise ValueError(
                f"Pricing entry for '{model_name}.{field}' must be a non-negative number."
            )
        validated[field] = float(val)
    return validated


def _normalize_pricing_table(
    pricing: dict[str, dict[str, float]] | None,
) -> dict[str, dict[str, float]]:
    source = DEFAULT_LLM_PRICING_PER_1M_USD if pricing is None else pricing
    normalized: dict[str, dict[str, float]] = {}
    for name, entry in source.items():
        key = normalize_model_name(name)
        if not key:
            continue
        normalized[key] = _validate_rate_entry(key, entry)
    return normalized


def load_pricing_file(
    path: str | Path,
    base_pricing: dict[str, dict[str, float]] | None = None,
) -> dict[str, dict[str, float]]:
    """Loads a JSON pricing override file and merges it onto base_pricing."""
    file_path = Path(path)
    try:
        raw_text = file_path.read_text(encoding="utf-8")
    except OSError as error:
        raise ValueError(f"Unable to read pricing file '{file_path}': {error}") from error
    try:
        data = json.loads(raw_text)
    except json.JSONDecodeError as error:
        raise ValueError(f"Invalid JSON in pricing file '{file_path}': {error}") from error
    if not isinstance(data, dict):
        raise ValueError(f"Pricing file '{file_path}' must contain a top-level JSON object.")

    merged = _normalize_pricing_table(base_pricing)
    for model_name, entry in data.items():
        key = normalize_model_name(str(model_name))
        if not key:
            raise ValueError("Pricing file contains an empty model name.")
        merged[key] = _validate_rate_entry(key, entry)
    return merged


def estimate_model_cost_usd(stats: dict[str, Any], rate: dict[str, float]) -> float:
    """Computes USD cost for one model's raw Gemini usageMetadata token counts.

    Gemini's promptTokenCount includes cachedContentTokenCount, so uncached input is
    max(0, prompt_tokens - cached_tokens). Output and thinking tokens are separate fields.
    """
    prompt_tokens = int(stats.get("prompt_tokens") or 0)
    cached_tokens = int(stats.get("cached_tokens") or 0)
    output_tokens = int(stats.get("output_tokens") or 0)
    thinking_tokens = int(stats.get("thinking_tokens") or 0)
    uncached_input = max(0, prompt_tokens - cached_tokens)
    return (
        uncached_input * float(rate["input"])
        + cached_tokens * float(rate["cached_input"])
        + output_tokens * float(rate["output"])
        + thinking_tokens * float(rate["thinking"])
    ) / 1_000_000.0


def estimate_by_model_cost_usd(
    by_model: dict[str, Any] | None,
    pricing: dict[str, dict[str, float]] | None = None,
) -> dict[str, Any]:
    """Sums USD cost across a by_model dict; never silently treats unknown models as $0."""
    table = _normalize_pricing_table(pricing)
    est_usd = 0.0
    unpriced_models: set[str] = set()
    unpriced_calls = 0
    unpriced_tokens = 0

    if isinstance(by_model, dict):
        for model_name, stats in by_model.items():
            if not isinstance(stats, dict):
                continue
            norm = normalize_model_name(str(model_name))
            rate = table.get(norm)
            if rate is not None:
                est_usd += estimate_model_cost_usd(stats, rate)
            else:
                unpriced_models.add(str(model_name))
                unpriced_calls += int(stats.get("calls") or 0)
                # prompt_tokens already includes cached_tokens; do not double-count cached_tokens.
                unpriced_tokens += (
                    int(stats.get("prompt_tokens") or 0)
                    + int(stats.get("output_tokens") or 0)
                    + int(stats.get("thinking_tokens") or 0)
                )

    return {
        "est_usd": est_usd,
        "unpriced_models": sorted(unpriced_models),
        "unpriced_calls": unpriced_calls,
        "unpriced_tokens": unpriced_tokens,
        "partial": bool(unpriced_models),
    }


def estimate_embed_rough_usd(
    embed_chars: int,
    *,
    price_per_1m_usd: float = DEFAULT_EMBEDDING_PRICE_PER_1M_USD,
    chars_per_token: float = DEFAULT_EMBED_CHARS_PER_TOKEN,
) -> float:
    """Rough embedding cost estimate from embed_chars (kept strictly separate from LLM est_usd)."""
    chars = int(embed_chars or 0)
    if chars <= 0 or chars_per_token <= 0:
        return 0.0
    return (chars / chars_per_token) * price_per_1m_usd / 1_000_000.0


def _vietnam_day_key(created_at: Any) -> str:
    if not created_at:
        return "unknown"
    raw = str(created_at).strip()
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(raw)
    except ValueError:
        return "unknown"
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(VIETNAM_TZ).strftime("%Y-%m-%d")


def _empty_bucket() -> dict[str, Any]:
    bucket: dict[str, Any] = {field: 0 for field in COUNT_FIELDS}
    bucket["est_usd"] = 0.0
    bucket["unpriced_models"] = set()
    bucket["unpriced_calls"] = 0
    bucket["unpriced_tokens"] = 0
    bucket["partial"] = False
    return bucket


def _add_row(bucket: dict[str, Any], row: dict[str, Any], row_cost: dict[str, Any]) -> None:
    bucket["requests"] += 1
    bucket["llm_calls"] += int(row.get("llm_calls") or 0)
    bucket["embed_calls"] += int(row.get("embed_calls") or 0)
    bucket["embed_chars"] += int(row.get("embed_chars") or 0)
    for field in TOKEN_FIELDS:
        bucket[field] += int(row.get(field) or 0)
    bucket["est_usd"] += float(row_cost["est_usd"])
    if row_cost["partial"]:
        bucket["unpriced_models"].update(row_cost["unpriced_models"])
        bucket["unpriced_calls"] += int(row_cost["unpriced_calls"])
        bucket["unpriced_tokens"] += int(row_cost["unpriced_tokens"])
        bucket["partial"] = True


def _finalize_bucket(bucket: dict[str, Any]) -> dict[str, Any]:
    out = dict(bucket)
    out["unpriced_models"] = sorted(bucket["unpriced_models"])
    return out


def aggregate_usage_rows(
    rows: list[dict[str, Any]],
    *,
    pricing: dict[str, dict[str, float]] | None = None,
    by_day: bool = False,
) -> dict[str, Any]:
    """Pure aggregation over llm_usage_events rows (used by CLI and unit tests)."""
    pricing_table = _normalize_pricing_table(pricing)
    totals = _empty_bucket()
    by_source: dict[str, dict[str, Any]] = {}
    by_path: dict[str, dict[str, Any]] = {}
    by_model: dict[str, dict[str, Any]] = {}
    by_day_buckets: dict[str, dict[str, Any]] = {}
    trial_sessions: dict[str, dict[str, Any]] = {}
    trial_without_session = 0

    for row in rows:
        row_cost = estimate_by_model_cost_usd(row.get("by_model"), pricing_table)
        _add_row(totals, row, row_cost)
        source = str(row.get("source") or "unknown")
        path_key = f"{source}:{row.get('path') or '(none)'}"

        _add_row(by_source.setdefault(source, _empty_bucket()), row, row_cost)
        _add_row(by_path.setdefault(path_key, _empty_bucket()), row, row_cost)

        if by_day:
            day_key = _vietnam_day_key(row.get("created_at"))
            _add_row(by_day_buckets.setdefault(day_key, _empty_bucket()), row, row_cost)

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
                _add_row(trial_sessions.setdefault(str(sid), _empty_bucket()), row, row_cost)
            else:
                trial_without_session += 1

    finalized_by_model: dict[str, dict[str, Any]] = {}
    for model_name, stats in sorted(by_model.items()):
        rate = pricing_table.get(normalize_model_name(model_name))
        entry = dict(stats)
        if rate is not None:
            entry["est_usd"] = estimate_model_cost_usd(stats, rate)
            entry["priced"] = True
        else:
            entry["est_usd"] = None
            entry["priced"] = False
        finalized_by_model[model_name] = entry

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
            "est_usd_per_session": sum(s["est_usd"] for s in trial_sessions.values()) / session_count,
            "partial": any(s["partial"] for s in trial_sessions.values()),
            "requests_without_session_id": trial_without_session,
        }
    else:
        trial_session_avg = {
            "sessions": 0,
            "requests_without_session_id": trial_without_session,
        }

    finalized_totals = _finalize_bucket(totals)
    return {
        "pricing_updated_at": PRICING_UPDATED_AT,
        "totals": finalized_totals,
        "embed_rough_usd": estimate_embed_rough_usd(finalized_totals["embed_chars"]),
        "by_source": {k: _finalize_bucket(v) for k, v in sorted(by_source.items())},
        "by_path": {k: _finalize_bucket(v) for k, v in sorted(by_path.items())},
        "by_model": finalized_by_model,
        "by_day": {k: _finalize_bucket(v) for k, v in sorted(by_day_buckets.items())},
        "trial_per_session": trial_session_avg,
    }


def _fmt_usd(amount: float, *, partial: bool = False) -> str:
    suffix = " (partial)" if partial else ""
    return f"${amount:.4f}{suffix}"


def format_summary(summary: dict[str, Any], *, header: str) -> str:
    lines = [header]
    totals = summary["totals"]
    lines.append(
        f"\n[total] requests={totals['requests']} llm_calls={totals['llm_calls']} "
        f"embed_calls={totals['embed_calls']} embed_chars={totals['embed_chars']} "
        f"prompt={totals['prompt_tokens']} output={totals['output_tokens']} "
        f"thinking={totals['thinking_tokens']} cached={totals['cached_tokens']} "
        f"est_usd={_fmt_usd(totals.get('est_usd', 0.0), partial=bool(totals.get('partial')))}"
    )
    if totals["embed_chars"] > 0:
        embed_usd = float(summary.get("embed_rough_usd") or estimate_embed_rough_usd(totals["embed_chars"]))
        lines.append(
            f"  embed_rough_usd=~${embed_usd:.4f} "
            f"(approx ~{int(DEFAULT_EMBED_CHARS_PER_TOKEN)} chars/token "
            f"@ ${DEFAULT_EMBEDDING_PRICE_PER_1M_USD:.2f}/1M, excluded from LLM est_usd)"
        )

    if summary["by_source"]:
        lines.append("\n[by_source]")
        for source, b in summary["by_source"].items():
            lines.append(
                f"  {source}: requests={b['requests']} llm_calls={b['llm_calls']} "
                f"embed_calls={b['embed_calls']} embed_chars={b['embed_chars']} "
                f"prompt={b['prompt_tokens']} output={b['output_tokens']} "
                f"thinking={b['thinking_tokens']} cached={b['cached_tokens']} "
                f"est_usd={_fmt_usd(b.get('est_usd', 0.0), partial=bool(b.get('partial')))}"
            )

    if summary["by_path"]:
        lines.append("\n[by_path]")
        for path_key, b in summary["by_path"].items():
            lines.append(
                f"  {path_key}: requests={b['requests']} llm_calls={b['llm_calls']} "
                f"embed_calls={b['embed_calls']} prompt={b['prompt_tokens']} "
                f"output={b['output_tokens']} thinking={b['thinking_tokens']} cached={b['cached_tokens']} "
                f"est_usd={_fmt_usd(b.get('est_usd', 0.0), partial=bool(b.get('partial')))}"
            )

    if summary["by_model"]:
        lines.append("\n[by_model]")
        for model_name, b in summary["by_model"].items():
            usd_text = f"${b['est_usd']:.4f}" if b.get("priced") and b.get("est_usd") is not None else "N/A (unpriced)"
            lines.append(
                f"  {model_name}: calls={b['calls']} prompt={b['prompt_tokens']} "
                f"output={b['output_tokens']} thinking={b['thinking_tokens']} cached={b['cached_tokens']} "
                f"est_usd={usd_text}"
            )

    if summary.get("by_day"):
        lines.append("\n[by_day] (Asia/Ho_Chi_Minh)")
        for day_key, b in summary["by_day"].items():
            lines.append(
                f"  {day_key}: requests={b['requests']} llm_calls={b['llm_calls']} "
                f"prompt={b['prompt_tokens']} output={b['output_tokens']} "
                f"thinking={b['thinking_tokens']} cached={b['cached_tokens']} "
                f"est_usd={_fmt_usd(b.get('est_usd', 0.0), partial=bool(b.get('partial')))}"
            )

    trial = summary["trial_per_session"]
    if trial["sessions"] or trial["requests_without_session_id"]:
        lines.append("\n[trial_per_session]")
        if trial["sessions"]:
            avg_usd_part = ""
            if "est_usd_per_session" in trial:
                avg_usd_part = (
                    f" avg_est_usd={_fmt_usd(trial['est_usd_per_session'], partial=bool(trial.get('partial')))}"
                )
            lines.append(
                f"  sessions={trial['sessions']} "
                f"avg_requests={trial['requests_per_session']} avg_llm_calls={trial['llm_calls_per_session']} "
                f"avg_prompt={trial['prompt_tokens_per_session']} avg_output={trial['output_tokens_per_session']} "
                f"avg_thinking={trial['thinking_tokens_per_session']} avg_cached={trial['cached_tokens_per_session']}"
                f"{avg_usd_part}"
            )
        else:
            lines.append("  sessions=0")
        if trial["requests_without_session_id"]:
            lines.append(f"  requests_without_session_id={trial['requests_without_session_id']}")

    if totals.get("partial") and totals.get("unpriced_models"):
        models_csv = ", ".join(totals["unpriced_models"])
        lines.append(
            f"\n[WARNING] Missing pricing for models: {models_csv} "
            f"(unpriced_calls={totals.get('unpriced_calls', 0)}, "
            f"unpriced_tokens={totals.get('unpriced_tokens', 0)}; est_usd totals are partial)"
        )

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
    parser.add_argument(
        "--pricing-file",
        default=None,
        help=(
            "Optional JSON file mapping model names to "
            "{input, cached_input, output, thinking} USD per 1M tokens (overrides defaults)."
        ),
    )
    parser.add_argument(
        "--by-day",
        action="store_true",
        help="Also break down usage and estimated USD cost by Asia/Ho_Chi_Minh calendar day.",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    since = datetime.fromisoformat(args.since).isoformat() if args.since else None
    try:
        pricing = load_pricing_file(args.pricing_file) if args.pricing_file else None
    except ValueError as error:
        print(f"Error: {error}", file=sys.stderr)
        return 2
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

    select_columns = f"created_at,{SELECT_COLUMNS}" if args.by_day else SELECT_COLUMNS
    rows: list[dict[str, Any]] = []
    start = 0
    try:
        while True:
            query = client.table(LLM_USAGE_EVENTS_TABLE).select(select_columns)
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
        header = f"since {since_label}: {len(kept)} rows (test accounts included; pricing={PRICING_UPDATED_AT})"
    else:
        header = (
            f"since {since_label}: {len(rows)} rows; {len(rows) - len(kept)} from {len(excluded)} excluded "
            f"evaluation/test accounts (of {total_users}; EVAL_USER_EMAIL set: {bool(eval_email)}; "
            f"pricing={PRICING_UPDATED_AT})"
        )
    print(format_summary(aggregate_usage_rows(kept, pricing=pricing, by_day=args.by_day), header=header))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
