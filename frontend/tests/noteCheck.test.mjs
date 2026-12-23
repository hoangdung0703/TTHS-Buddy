// Unit tests for src/lib/noteCheck.ts (Node's built-in runner, `npm test`).
import assert from "node:assert/strict";
import { test } from "node:test";

import {
  buildNoteCheckAskPayload,
  createNotesFeaturesCache,
  formatNoteCheckDateTime,
  isNoteCheckEnabled,
  NOTE_CHECK_MAX_CHARS,
  noteCheckErrorMessage,
  noteCheckFlagHeading,
  resolveNoteCheckCitation
} from "../src/lib/noteCheck.ts";

test("isNoteCheckEnabled: strictly true only when features.note_check === true", () => {
  assert.equal(isNoteCheckEnabled({ features: { note_check: true } }), true);
  assert.equal(isNoteCheckEnabled({ features: { note_check: false } }), false);
  assert.equal(isNoteCheckEnabled({ features: {} }), false);
  assert.equal(isNoteCheckEnabled({ features: { note_check: "true" } }), false);
  assert.equal(isNoteCheckEnabled({ features: { note_check: 1 } }), false);
  assert.equal(isNoteCheckEnabled(null), false);
  assert.equal(isNoteCheckEnabled(undefined), false);
  assert.equal(NOTE_CHECK_MAX_CHARS, 6000);
});

test("noteCheckErrorMessage: maps every B7 error code and HTTP status clearly", () => {
  assert.match(noteCheckErrorMessage(422, "note_no_articles"), /ít nhất 1 Điều luật/);
  assert.match(noteCheckErrorMessage(422, "note_too_long"), /6\.000 ký tự/);
  assert.match(noteCheckErrorMessage(429, "note_check_daily_limit"), /hạn mức.*hôm nay/i);
  assert.match(noteCheckErrorMessage(429, "note_check_global_daily_limit"), /hệ thống.*hạn mức/i);
  assert.match(noteCheckErrorMessage(429, "rate_limit_exceeded"), /nhanh/i);
  assert.match(noteCheckErrorMessage(429, null), /nhanh/i);
  assert.match(noteCheckErrorMessage(502, "note_check_failed"), /đối chiếu/i);
  assert.match(noteCheckErrorMessage(503, "note_check_corpus_unavailable"), /văn bản điều luật/i);
  assert.match(noteCheckErrorMessage(503, "note_check_unavailable"), /chưa sẵn sàng/i);
  assert.match(noteCheckErrorMessage(503, null), /chưa sẵn sàng/i);
  assert.match(noteCheckErrorMessage(401, null), /đăng nhập/i);
  assert.match(noteCheckErrorMessage(404, null), /Không tìm thấy/i);
  assert.match(noteCheckErrorMessage(500, null), /vui lòng thử lại/i);
  assert.match(noteCheckErrorMessage(null, null), /vui lòng thử lại/i);
});

test("noteCheckFlagHeading and buildNoteCheckAskPayload: soft tone and selection scope", () => {
  const flag = {
    source_document: "BLTTHS",
    dieu_number: "118",
    note_excerpt: "  thời hạn tạm giữ ban đầu không quá 05 ngày  "
  };
  assert.equal(noteCheckFlagHeading(flag), "Nên đối chiếu Điều 118 BLTTHS");
  assert.equal(
    noteCheckFlagHeading({ source_document: "BLHS", dieu_number: "173" }),
    "Nên đối chiếu Điều 173 BLHS"
  );

  const payload = buildNoteCheckAskPayload(flag);
  assert.equal(payload.scope, "selection");
  assert.equal(payload.passage, "thời hạn tạm giữ ban đầu không quá 05 ngày");
  assert.match(payload.question, /Điều 118 BLTTHS/);

  // Long excerpt is clamped safely to the 3,000-char selection limit.
  const longPayload = buildNoteCheckAskPayload({
    source_document: "BLTTHS",
    dieu_number: "117",
    note_excerpt: "a".repeat(3500)
  });
  assert.equal(longPayload.passage.length, 3000);
});

test("resolveNoteCheckCitation: prefers cited_articles law_version and falls back by statute", () => {
  const cited = [
    {
      document: "BLTTHS",
      law_version: "BLTTHS 2015 (custom)",
      dieu_number: "118",
      dieu_title: "Thời hạn tạm giữ"
    }
  ];
  assert.deepEqual(resolveNoteCheckCitation("BLTTHS", "118", cited), {
    citation: {
      dieu_number: "118",
      dieu_title: "Thời hạn tạm giữ",
      law_version: "BLTTHS 2015 (custom)"
    },
    lawLabel: "BLTTHS"
  });

  const fallbackBlhs = resolveNoteCheckCitation("BLHS", "173", []);
  assert.equal(fallbackBlhs?.lawLabel, "BLHS");
  assert.equal(fallbackBlhs?.citation.dieu_number, "173");
  assert.match(fallbackBlhs?.citation.law_version ?? "", /BLHS/);
  assert.equal(resolveNoteCheckCitation("BLTTHS", "   ", cited), null);
});

test("formatNoteCheckDateTime: formats valid ISO and returns empty string for invalid input", () => {
  assert.ok(formatNoteCheckDateTime("2026-12-23T03:00:00Z").length > 0);
  assert.equal(formatNoteCheckDateTime("not-a-date"), "");
});

test("createNotesFeaturesCache: deduplicates /api/notes/config across note_quiz and note_check and resets on user switch", async () => {
  const state = {
    user: "user-a",
    calls: [],
    configs: {
      "user-a": { kind: "config", config: { features: { note_quiz: true, note_check: true } } },
      "user-b": { kind: "config", config: { features: { note_quiz: false, note_check: false } } }
    }
  };
  const cache = createNotesFeaturesCache({
    currentUser: async () => (state.user ? { id: state.user, token: `tok-${state.user}` } : null),
    fetchConfig: async (token) => {
      state.calls.push(token);
      return state.configs[token.slice(4)];
    }
  });

  const checkNotifications = [];
  const unsub = cache.subscribe("note_check", (s) => checkNotifications.push(s));

  // Concurrent probe of both flags triggers only ONE /api/notes/config fetch.
  const [quizStatus, checkStatus] = await Promise.all([cache.probe("note_quiz"), cache.probe("note_check")]);
  assert.equal(quizStatus, "enabled");
  assert.equal(checkStatus, "enabled");
  assert.deepEqual(state.calls, ["tok-user-a"]);

  // Subsequent probes hit memory cache (0 network calls).
  assert.equal(await cache.probe("note_check"), "enabled");
  assert.equal(await cache.probe("note_quiz"), "enabled");
  assert.deepEqual(state.calls, ["tok-user-a"]);

  // Account switch clears both flags immediately and probes once for user-b.
  state.user = "user-b";
  cache.setUser("user-b");
  assert.equal(cache.getStatus("note_quiz"), "unknown");
  assert.equal(cache.getStatus("note_check"), "unknown");
  assert.equal(await cache.probe("note_check"), "disabled");
  assert.equal(await cache.probe("note_quiz"), "disabled");
  assert.deepEqual(state.calls, ["tok-user-a", "tok-user-b"]);

  // Sign-out resets status to unknown and probe does not fetch without a token.
  state.user = null;
  cache.setUser(null);
  assert.equal(cache.getStatus("note_check"), "unknown");
  assert.equal(await cache.probe("note_check"), "unknown");
  assert.deepEqual(state.calls, ["tok-user-a", "tok-user-b"]);

  assert.deepEqual(checkNotifications, ["enabled", "unknown", "disabled", "unknown"]);
  unsub();
});

test("createNotesFeaturesCache: rememberConfig/rememberLegacy populate cache and errors are not cached", async () => {
  let fetchCalls = 0;
  let nextOutcome = { kind: "error" };
  const cache = createNotesFeaturesCache({
    currentUser: async () => ({ id: "user-1", token: "tok-1" }),
    fetchConfig: async () => {
      fetchCalls += 1;
      return nextOutcome;
    }
  });

  // Error leaves status unknown so next probe retries.
  assert.equal(await cache.probe("note_check"), "unknown");
  assert.equal(fetchCalls, 1);

  nextOutcome = { kind: "legacy" };
  assert.equal(await cache.probe("note_check"), "disabled");
  assert.equal(cache.getStatus("note_quiz"), "disabled");
  assert.equal(fetchCalls, 2);

  // rememberConfig overrides with fresh config from getNotesConfig().
  cache.rememberConfig({ features: { note_quiz: false, note_check: true } }, "user-1");
  assert.equal(cache.getStatus("note_quiz"), "disabled");
  assert.equal(cache.getStatus("note_check"), "enabled");
  assert.equal(await cache.probe("note_check"), "enabled");
  assert.equal(fetchCalls, 2);
});
