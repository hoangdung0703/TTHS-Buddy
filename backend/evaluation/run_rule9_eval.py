"""Rule 9 before/after measurement on evaluation/rule9_eval_set.json (docs/rule9-stream/THIET-KE.md).

CALLS REAL GEMINI. Not a unit test. Follow the gemini-live-run skill: the prompt must allow the run
and set a cap. In-process (rag_service.stream_answer_question), no HTTP route, no Supabase writes,
query understanding skipped (the set holds standalone questions).

Paired design: the FIRST generation uses exactly main's prompts, so "before" (main @ 0ccda54) is
computed from it with main's own logic - number-only Rule 9, buffer only when academic_reference
was used, chips matched by number - while "after" is what the new flow actually sent (pair check,
supplement, one regeneration, fallback). Same retrieval, same first answer: the only difference
is the guard and what follows it.

  run:     python evaluation/run_rule9_eval.py run <cap> <out.jsonl> [case_id ...]
  analyse: python evaluation/run_rule9_eval.py analyse <out.jsonl>

<out.jsonl> must be OUTSIDE the repository: it holds full answers. `run` prints ids, paths and
counts only; `analyse` prints counts only.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import statistics
import sys
import time
import uuid
from pathlib import Path

import httpx

BACKEND_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = BACKEND_ROOT.parent
sys.path.insert(0, str(BACKEND_ROOT))
SET_PATH = Path(__file__).resolve().parent / "rule9_eval_set.json"
GEMINI_HOST = "generativelanguage.googleapis.com"
PER_QUESTION_RESERVE = 7  # do not start a question unless this many calls remain under the cap


class StopRun(BaseException):
    """BaseException so the pipeline's own `except Exception` fallbacks cannot swallow it."""


STATE = {"calls": 0, "consecutive_errors": 0, "stop": None, "cap": 0}


def _before(url: str) -> bool:
    if GEMINI_HOST not in url:
        return False
    if STATE["stop"]:
        raise StopRun(STATE["stop"])
    if STATE["calls"] >= STATE["cap"]:
        STATE["stop"] = "cap"
        raise StopRun("cap")
    STATE["calls"] += 1
    return True


def _after(response: httpx.Response) -> None:
    if response.status_code in (402, 429):
        STATE["stop"] = f"http_{response.status_code}"
        raise StopRun(STATE["stop"])
    if response.status_code >= 400:
        STATE["consecutive_errors"] += 1
        if STATE["consecutive_errors"] >= 3:
            STATE["stop"] = "breaker"
            raise StopRun("breaker")
    else:
        STATE["consecutive_errors"] = 0


def _install_call_counter() -> None:
    original_send, original_asend = httpx.Client.send, httpx.AsyncClient.send

    def send(self, request, *args, **kwargs):
        counted = _before(str(request.url))
        response = original_send(self, request, *args, **kwargs)
        if counted:
            _after(response)
        return response

    async def asend(self, request, *args, **kwargs):
        counted = _before(str(request.url))
        response = await original_asend(self, request, *args, **kwargs)
        if counted:
            _after(response)
        return response

    httpx.Client.send, httpx.AsyncClient.send = send, asend


def _check_out_path(out: Path) -> None:
    if REPO_ROOT in out.resolve().parents:
        raise SystemExit("refusing to write full answers inside the repository - pass a path outside it")


async def _run_case(case: dict, settings, qdrant, rag_service, telemetry) -> dict:
    captured: dict = {"generations": [], "retrieval": None}
    original_generate, original_retrieve = rag_service.stream_generate_answer, rag_service.retrieve_context

    async def generate(system_prompt, user_prompt, settings_, **kwargs):
        started, parts = time.monotonic(), []
        async for text in original_generate(system_prompt, user_prompt, settings_, **kwargs):
            parts.append(text)
            yield text
        captured["generations"].append({"text": "".join(parts), "retry": "KIỂM TRÍCH DẪN" in system_prompt,
                                        "seconds": round(time.monotonic() - started, 2),
                                        "ended": time.monotonic()})

    async def retrieve(*args, **kwargs):
        result = await original_retrieve(*args, **kwargs)
        captured["retrieval"] = result
        return result

    rag_service.stream_generate_answer, rag_service.retrieve_context = generate, retrieve
    telemetry.start_request("rule9-eval")
    calls_before, started = STATE["calls"], time.monotonic()
    result = rag_service.RagAnswer(answer="", citations=[], related_articles=[], suggested_followups=[],
                                   is_fallback=False, retrieved_chunks=[], used_academic_reference=False)
    events = []
    try:
        async for name, payload in rag_service.stream_answer_question(
            case["question"], uuid.uuid4(), settings, qdrant, result, [], intent="legal_question"
        ):
            events.append([name, getattr(payload, "message", None)])
    finally:
        rag_service.stream_generate_answer, rag_service.retrieve_context = original_generate, original_retrieve
    ended = time.monotonic()
    retrieval = captured["retrieval"]
    current = telemetry.current()

    def meta(chunk):
        p = chunk.payload
        return {k: p.get(k) for k in ("source_type", "source_document", "law_version", "dieu_number",
                                      "dieu_title", "khoan_number", "chunk_text")}

    generations = captured["generations"]
    return {
        "id": case["id"], "category": case["category"],
        "used_academic_reference": bool(retrieval and retrieval.used_academic_reference),
        "legal_primary": [meta(c) for c in (retrieval.legal_primary if retrieval else [])],
        "academic": [meta(c) for c in (retrieval.all_retrieved if retrieval else [])
                     if c.payload["source_type"] == "academic_reference"],
        "generations": [{k: v for k, v in g.items() if k != "ended"} for g in generations],
        "first_answer_seconds": round(generations[0]["ended"] - started, 2) if generations else None,
        "total_seconds": round(ended - started, 2),
        "events": events, "final_answer": result.answer, "is_fallback": result.is_fallback,
        "rule9_first_hard": result.rule9_ungrounded_dieu_numbers,
        "rule9_telemetry": current.rule9 if current else None,
        "citations": [c.model_dump() for c in result.citations],
        "gemini_calls": STATE["calls"] - calls_before,
    }


async def _run(cap: int, out: Path, only: list[str]) -> None:
    logging.disable(logging.CRITICAL)
    STATE["cap"] = cap
    _install_call_counter()
    from app.core import request_telemetry as telemetry
    from app.core.config import create_qdrant_client, get_settings
    from app.services import rag_service

    settings = get_settings()
    qdrant = create_qdrant_client(settings)
    cases = json.loads(SET_PATH.read_text())["cases"]
    if only:
        cases = [c for c in cases if c["id"] in only]
    with out.open("a") as handle:
        for case in cases:
            if cap - STATE["calls"] < PER_QUESTION_RESERVE:
                print(f"reserve reached ({cap - STATE['calls']} calls left) - not starting {case['id']}")
                break
            try:
                row = await _run_case(case, settings, qdrant, rag_service, telemetry)
            except StopRun as stop:
                print(f"STOP: {stop} at {case['id']} (calls {STATE['calls']})")
                break
            except Exception as error:  # noqa: BLE001
                print(f"error at {case['id']}: {type(error).__name__}")
                continue
            handle.write(json.dumps(row, ensure_ascii=False) + "\n")
            handle.flush()
            print(f"{row['id']}: generations={len(row['generations'])} fallback={row['is_fallback']} "
                  f"calls={row['gemini_calls']} total={STATE['calls']} {row['total_seconds']}s")
    print(f"TOTAL GEMINI CALLS: {STATE['calls']} (cap {cap}) stop={STATE['stop']}")


# --- main @ 0ccda54, reproduced for the "before" column (number-only Rule 9, number-matched chips) ---
_OLD_DIEU = re.compile(r"điều\s+(\d+[a-z]?)", re.IGNORECASE)


def _old_ungrounded(text: str, legal_primary: list[dict]) -> list[str]:
    allowed = set()
    for chunk in legal_primary:
        allowed.add(chunk["dieu_number"])
        allowed.update(m.group(1) for m in _OLD_DIEU.finditer(chunk["chunk_text"]))
    return sorted({m.group(1) for m in _OLD_DIEU.finditer(text)} - allowed)


def _old_chip_pairs(text: str, legal_primary: list[dict]) -> set[tuple[str, str]]:
    mentioned = {m.group(1) for m in _OLD_DIEU.finditer(text)}
    return {(c["source_document"], c["dieu_number"]) for c in legal_primary if c["dieu_number"] in mentioned}


def _percentile(values: list[float], q: float) -> float:
    ordered = sorted(values)
    return round(ordered[min(len(ordered) - 1, int(round(q * (len(ordered) - 1))))], 2)


def _analyse(path: Path) -> None:
    from app.services import rag_citation_guard as guard

    rows = [json.loads(line) for line in path.read_text().splitlines() if line.strip()]
    before = {"fallback": 0, "leaked_unchecked": 0, "flagged": 0, "wrong_pair_chips": 0, "chips": 0}
    after = {"fallback": 0, "flagged_first": 0, "rescued": 0, "wrong_pair_chips": 0, "chips": 0,
             "regenerated": 0}
    kinds_first: dict[str, int] = {}
    latency_before, latency_after, calls = [], [], []
    for row in rows:
        lp = row["legal_primary"]
        first = row["generations"][0]["text"] if row["generations"] else ""
        old = _old_ungrounded(first, lp)
        buffered_in_main = row["used_academic_reference"]
        if old:
            before["flagged"] += 1
            if buffered_in_main:
                before["fallback"] += 1
            else:
                before["leaked_unchecked"] += 1
        shown_before = first if not (old and buffered_in_main) else ""
        if shown_before:
            chips = _old_chip_pairs(shown_before, lp)
            truly = guard.cited_pairs(shown_before, lp)
            before["chips"] += len(chips)
            before["wrong_pair_chips"] += len(chips - truly)
        telemetry = row.get("rule9_telemetry") or {}
        for kind, count in (telemetry.get("first") or {}).items():
            kinds_first[kind] = kinds_first.get(kind, 0) + count
        if row["rule9_first_hard"]:
            after["flagged_first"] += 1
        after["regenerated"] += int(len(row["generations"]) > 1)
        after["fallback"] += int(row["is_fallback"])
        after["rescued"] += int(bool(row["rule9_first_hard"]) and not row["is_fallback"])
        shown_pairs = {(guard.core_document_for_law_version(c["law_version"]) or c["law_version"], c["dieu_number"])
                       for c in row["citations"]}
        cited_by_text = {(doc, dieu) for doc, dieu in guard.cited_pairs(row["final_answer"], [
            {"source_document": guard.core_document_for_law_version(c["law_version"]) or c["law_version"],
             "dieu_number": c["dieu_number"], "law_version": c["law_version"]} for c in row["citations"]])}
        after["chips"] += len(shown_pairs)
        after["wrong_pair_chips"] += len(shown_pairs - cited_by_text)
        if row["first_answer_seconds"] is not None:
            latency_before.append(row["first_answer_seconds"])
        latency_after.append(row["total_seconds"])
        calls.append(row["gemini_calls"])
    n = len(rows)
    print(json.dumps({
        "questions": n,
        "before_main": before | {"fallback_rate": round(before["fallback"] / n, 3) if n else None},
        "after": after | {"fallback_rate": round(after["fallback"] / n, 3) if n else None},
        "first_answer_kinds_by_new_guard": kinds_first,
        "latency_before_s": {"median": statistics.median(latency_before), "p90": _percentile(latency_before, 0.9)}
        if latency_before else None,
        "latency_after_s": {"median": statistics.median(latency_after), "p90": _percentile(latency_after, 0.9)}
        if latency_after else None,
        "gemini_calls_per_question": round(sum(calls) / n, 2) if n else None,
        "regeneration_calls_per_question": round(after["regenerated"] / n, 2) if n else None,
    }, ensure_ascii=False, indent=1))


def main() -> None:
    if len(sys.argv) >= 4 and sys.argv[1] == "run":
        out = Path(sys.argv[3])
        _check_out_path(out)
        asyncio.run(_run(int(sys.argv[2]), out, sys.argv[4:]))
    elif len(sys.argv) == 3 and sys.argv[1] == "analyse":
        _analyse(Path(sys.argv[2]))
    else:
        raise SystemExit(__doc__)


if __name__ == "__main__":
    main()
