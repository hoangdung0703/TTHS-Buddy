// Unit tests for src/lib/noteQuiz.ts (Node's built-in runner, `npm test`).
import assert from "node:assert/strict";
import { test } from "node:test";

import {
  formatQuizNoteTitle,
  isNoteQuizEnabled,
  NOTE_QUIZ_AI_LABEL,
  noteQuizErrorMessage,
  resolveNoteQuizCitation
} from "../src/lib/noteQuiz.ts";
import { createTrialFeatureCache } from "../src/lib/trialFeatureCache.ts";

test("isNoteQuizEnabled: strictly true only when features.note_quiz === true", () => {
  assert.equal(isNoteQuizEnabled({ features: { note_quiz: true } }), true);
  assert.equal(isNoteQuizEnabled({ features: { note_quiz: false } }), false);
  assert.equal(isNoteQuizEnabled({ features: {} }), false);
  assert.equal(isNoteQuizEnabled({ features: { note_quiz: "true" } }), false);
  assert.equal(isNoteQuizEnabled({ features: { note_quiz: 1 } }), false);
  assert.equal(isNoteQuizEnabled(null), false);
  assert.equal(isNoteQuizEnabled(undefined), false);
});

test("noteQuizErrorMessage: maps every B8-1 error code and status clearly", () => {
  assert.match(noteQuizErrorMessage(422, "note_no_articles"), /ít nhất 1 Điều luật/);
  assert.match(noteQuizErrorMessage(429, "note_quiz_daily_limit"), /hạn mức.*hôm nay/i);
  assert.match(noteQuizErrorMessage(429, "note_quiz_global_daily_limit"), /hệ thống.*hạn mức/i);
  assert.match(noteQuizErrorMessage(429, "rate_limit_exceeded"), /nhanh/i);
  assert.match(noteQuizErrorMessage(502, "note_quiz_generation_failed"), /đạt chuẩn/i);
  assert.match(noteQuizErrorMessage(503, "note_quiz_corpus_unavailable"), /văn bản điều luật/i);
  assert.match(noteQuizErrorMessage(503, "note_quiz_unavailable"), /chưa sẵn sàng/i);
  assert.match(noteQuizErrorMessage(400, "note_quiz_invalid_answer"), /không khớp/i);
  assert.match(noteQuizErrorMessage(401, null), /đăng nhập/i);
  assert.match(noteQuizErrorMessage(404, null), /Không tìm thấy/i);
  assert.match(noteQuizErrorMessage(500, null), /vui lòng thử lại/i);
});

test("resolveNoteQuizCitation: prefers quiz cited_articles law_version and falls back by statute", () => {
  const cited = [
    {
      document: "BLTTHS",
      law_version: "BLTTHS 2015 (custom version)",
      dieu_number: "118",
      dieu_title: "Thời hạn tạm giữ"
    }
  ];
  assert.deepEqual(resolveNoteQuizCitation("BLTTHS", "118", cited), {
    citation: {
      dieu_number: "118",
      dieu_title: "Thời hạn tạm giữ",
      law_version: "BLTTHS 2015 (custom version)"
    },
    lawLabel: "BLTTHS"
  });

  const fallbackBlhs = resolveNoteQuizCitation("BLHS", "173", []);
  assert.equal(fallbackBlhs?.lawLabel, "BLHS");
  assert.equal(fallbackBlhs?.citation.dieu_number, "173");
  assert.match(fallbackBlhs?.citation.law_version ?? "", /BLHS/);

  assert.equal(resolveNoteQuizCitation("BLTTHS", "  ", cited), null);
});

test("formatQuizNoteTitle and AI disclaimer label", () => {
  assert.equal(formatQuizNoteTitle("Biện pháp ngăn chặn"), "Biện pháp ngăn chặn");
  assert.equal(formatQuizNoteTitle("   "), "Ghi chú không tiêu đề");
  assert.equal(formatQuizNoteTitle(null), "Ghi chú không tiêu đề");
  assert.equal(NOTE_QUIZ_AI_LABEL, "Câu hỏi ôn tập do AI tạo từ văn bản luật");
});

test("per-user note_quiz cache: isolates enabled/disabled status across user_id switches", async () => {
  const state = { user: "user-a", allowed: new Set(["user-a"]), calls: [] };
  const cache = createTrialFeatureCache({
    currentUser: async () => (state.user ? { id: state.user, token: `tok-${state.user}` } : null),
    probe: async (token) => {
      state.calls.push(token);
      return state.allowed.has(token.slice(4)) ? "enabled" : "disabled";
    }
  });
  assert.equal(await cache.probe(), "enabled");
  // Cached for user-a: no second probe.
  assert.equal(await cache.probe(), "enabled");
  assert.deepEqual(state.calls, ["tok-user-a"]);
  // Switch to user-b: previous user's enabled flag is dropped.
  state.user = "user-b";
  cache.setUser("user-b");
  assert.equal(cache.getStatus(), "unknown");
  assert.equal(await cache.probe(), "disabled");
  assert.deepEqual(state.calls, ["tok-user-a", "tok-user-b"]);
});
