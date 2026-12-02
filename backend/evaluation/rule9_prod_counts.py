"""Rule 9 production counts from chat_query_logs since a point in time (docs/rule9-stream/THIET-KE.md).

COUNTS ONLY. No Gemini call. Reads flag columns (is_fallback, rule9_ungrounded_dieu_numbers,
multipart_missing_parts, source, and whether retrieved_chunks is empty). The question, answer and
citations columns are never selected; the only use of `answer` is an equality test against the
fixed fallback texts, done in Postgres, from which only a count comes back. Prints counts only.

Excludes evaluation/test accounts: emails starting with "tthsdiag" and EVAL_USER_EMAIL (if set in
the root .env), looked up through the Supabase Admin API; emails are never printed.

Usage (from backend/):
    python evaluation/rule9_prod_counts.py 2026-12-03T00:00:00+00:00

COLUMN MEANING CHANGED WITH THE PHA 2 DEPLOY (rule9-stream-design, merged 2026-12-02). Do not add
counts from before and after that deploy:
- rule9_ungrounded_dieu_numbers: before = Điều numbers (number-only check) that made a buffered
  answer fall back, or that leaked on the streamed path; [] also written for unchecked anonymised
  answers and for partial refusals. After = the hard findings (by pair) of the FIRST generated
  answer; non-empty means a regeneration ran. None = no check ran.
- is_fallback: unchanged rule (refusal phrase anywhere, or a guard replacement), so a partial
  refusal is still is_fallback=true - but since pha 2 it was checked first.
- Rows from intents summarize_previous / explain_simpler / request_scenario / answer_evaluation
  now carry a rule9 value (before: None). On those branches a failed regeneration returns the
  previous answer / a fixed message, not RULE9_VIOLATION_FALLBACK_ANSWER, so they are reported
  apart ("conversational") and their "kept" count is not a rescue count.
"""
from __future__ import annotations

import collections
import logging
import sys
from datetime import datetime
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND_ROOT))

ID_CHUNK = 100


def _excluded_user_ids(client, eval_email: str) -> tuple[set[str], int]:
    excluded, total, page = set(), 0, 1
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


def _count_answer_equal(client, table: str, ids: list[str], text: str) -> int:
    count = 0
    for i in range(0, len(ids), ID_CHUNK):
        response = (client.table(table).select("id", count="exact")
                    .in_("id", ids[i:i + ID_CHUNK]).eq("answer", text).execute())
        count += response.count or 0
    return count


def main() -> None:
    if len(sys.argv) != 2:
        raise SystemExit(__doc__)
    since = datetime.fromisoformat(sys.argv[1]).isoformat()
    logging.disable(logging.CRITICAL)
    from dotenv import dotenv_values

    from app.core.config import create_supabase_client, get_settings
    from app.prompts.rag_prompts import (
        ANONYMIZATION_LEAK_FALLBACK_ANSWER,
        PASSAGE_ECHO_FALLBACK_ANSWER,
        RULE9_VIOLATION_FALLBACK_ANSWER,
    )
    from app.services.chat_log_service import CHAT_QUERY_LOGS_TABLE
    from app.services.rag_service import FALLBACK_ANSWER

    client = create_supabase_client(get_settings())
    eval_email = (dotenv_values(BACKEND_ROOT.parent / ".env").get("EVAL_USER_EMAIL") or "").strip().lower()
    excluded, total_users = _excluded_user_ids(client, eval_email)

    columns = "id,user_id,is_fallback,rule9_ungrounded_dieu_numbers,multipart_missing_parts,source,retrieved_chunks"
    rows, start = [], 0
    while True:
        page = (client.table(CHAT_QUERY_LOGS_TABLE).select(columns).gte("created_at", since)
                .order("created_at").range(start, start + 499).execute().data)
        rows += page
        if len(page) < 500:
            break
        start += 500
    kept = [r for r in rows if r["user_id"] not in excluded]
    print(f"since {since}: {len(rows)} rows; {len(rows) - len(kept)} from {len(excluded)} excluded "
          f"evaluation/test accounts (of {total_users}; EVAL_USER_EMAIL set: {bool(eval_email)})")

    for source in sorted({r.get("source") or "chat" for r in kept}):
        group = [r for r in kept if (r.get("source") or "chat") == source]
        counts: collections.Counter[str] = collections.Counter()
        flagged_ids: dict[str, list[str]] = {"retrieval": [], "conversational": []}
        refusal_ids: list[str] = []
        for r in group:
            counts["turns"] += 1
            rule9 = r["rule9_ungrounded_dieu_numbers"]
            branch = "retrieval" if r.get("retrieved_chunks") else "conversational"
            if rule9 is None:
                counts["not_checked"] += 1
                if r["is_fallback"]:
                    refusal_ids.append(r["id"])
                continue
            counts[f"checked_{branch}"] += 1
            if rule9:
                counts[f"regenerated_{branch}"] += 1
                flagged_ids[branch].append(r["id"])
            elif not r["is_fallback"]:
                counts[f"clean_{branch}"] += 1
            if r["is_fallback"]:
                refusal_ids.append(r["id"])
            if r["multipart_missing_parts"]:
                counts["multipart_incomplete"] += 1

        # Retrieval branches: a regenerated answer either became RULE9_VIOLATION_FALLBACK_ANSWER
        # (fallback) or was sent (rescued).
        ids = flagged_ids["retrieval"]
        rule9_fallback = _count_answer_equal(client, CHAT_QUERY_LOGS_TABLE, ids, RULE9_VIOLATION_FALLBACK_ANSWER)
        counts["rule9_fallback_retrieval"] = rule9_fallback
        counts["rescued_retrieval"] = len(ids) - rule9_fallback
        counts["regenerated_conversational_kept_or_reverted"] = len(flagged_ids["conversational"])

        # Refusals among is_fallback rows: the plain refusal text vs an answer that refuses only a
        # part (anything that is not one of the fixed texts).
        full = _count_answer_equal(client, CHAT_QUERY_LOGS_TABLE, refusal_ids, FALLBACK_ANSWER)
        fixed_other = sum(_count_answer_equal(client, CHAT_QUERY_LOGS_TABLE, refusal_ids, text) for text in (
            RULE9_VIOLATION_FALLBACK_ANSWER, ANONYMIZATION_LEAK_FALLBACK_ANSWER, PASSAGE_ECHO_FALLBACK_ANSWER))
        counts["refusal_full"] = full
        counts["refusal_partial"] = len(refusal_ids) - full - fixed_other
        counts["guard_replaced_fixed_text"] = fixed_other

        print(f"\n[{source}]")
        for key in ("turns", "not_checked", "checked_retrieval", "clean_retrieval", "regenerated_retrieval",
                    "rescued_retrieval", "rule9_fallback_retrieval", "checked_conversational",
                    "clean_conversational", "regenerated_conversational_kept_or_reverted", "multipart_incomplete",
                    "refusal_full", "refusal_partial", "guard_replaced_fixed_text"):
            print(f"  {key}: {counts.get(key, 0)}")


if __name__ == "__main__":
    main()
