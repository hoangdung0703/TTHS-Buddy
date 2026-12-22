// Unit tests for src/lib/notesText.ts (Node's built-in runner, `npm test`).
import assert from "node:assert/strict";
import { test } from "node:test";

import {
  autoTitle, chapterLabel, chapterLabelFor, citedToCitation, displayTitle, foldForSearch, isNoteDraftDirty,
  NOTE_SORT_OPTIONS, normalizeNoteDraft, noteAskLength, noteMatchesQuery, sentenceCase
} from "../src/lib/notesText.ts";

test("auto title: first non-empty line, first sentence", () => {
  assert.equal(autoTitle("\n\n  Tạm giữ khẩn cấp. Thời hạn ba ngày.\nDòng hai"), "Tạm giữ khẩn cấp.");
  assert.equal(autoTitle("Không có dấu câu\nDòng hai"), "Không có dấu câu");
});

test("auto title: never cuts inside a word, at most 60 characters plus an ellipsis", () => {
  const content = "Người bị giữ trong trường hợp khẩn cấp phải được giải ngay đến cơ quan có thẩm quyền";
  const title = autoTitle(content);
  assert.ok(title.endsWith("…"));
  const body = title.slice(0, -1);
  assert.ok(body.length <= 60, `${body.length}`);
  assert.ok(content.startsWith(body));
  // The character after the cut in the source is a space: the cut fell between words.
  assert.equal(content[body.length], " ");
});

test("auto title: a dotted number is not a sentence end", () => {
  assert.equal(autoTitle("Phạt 1.000.000 đồng theo mức"), "Phạt 1.000.000 đồng theo mức");
});

test("auto title: empty content", () => {
  assert.equal(autoTitle("   \n  "), "");
  assert.deepEqual(displayTitle({ title: null, content: "" }), { text: "Ghi chú trống", auto: true });
});

test("display title: a real title wins and is not marked automatic", () => {
  assert.deepEqual(displayTitle({ title: "Biện pháp ngăn chặn", content: "x" }), { text: "Biện pháp ngăn chặn", auto: false });
  assert.deepEqual(displayTitle({ title: "  ", content: "Nội dung" }), { text: "Nội dung", auto: true });
});

test("chapter label: sentence case, number and Điều range", () => {
  const chapter = { number: "XVIII", title: "NHỮNG QUY ĐỊNH CHUNG", dieu_from: "236", dieu_to: "242" };
  assert.equal(chapterLabel(chapter), "Chương XVIII · Những quy định chung (Điều 236–242)");
  assert.equal(sentenceCase("PHẠM VI ĐIỀU CHỈNH, NHIỆM VỤ, HIỆU LỰC CỦA BỘ LUẬT TỐ TỤNG HÌNH SỰ"),
    "Phạm vi điều chỉnh, nhiệm vụ, hiệu lực của Bộ luật Tố tụng hình sự");
  assert.equal(chapterLabelFor("IX", [chapter]), "Chương IX");
});

test("search folding: no diacritics, đ = d, punctuation ignored", () => {
  assert.equal(foldForSearch("Tạm giữ, KHẨN CẤP — Điều 117!"), "tam giu khan cap dieu 117");
  const note = { title: "Biện pháp ngăn chặn", tag: "ôn thi", content: "Tạm giữ trong trường hợp khẩn cấp" };
  assert.ok(noteMatchesQuery(note, "tam giu"));
  assert.ok(noteMatchesQuery(note, "giu khan"));
  assert.ok(noteMatchesQuery(note, "ON THI"));
  assert.ok(noteMatchesQuery(note, "dien phap") === false);
  assert.ok(noteMatchesQuery(note, ""));
});

test("ask length: title + newline + content, content alone without a title", () => {
  assert.equal(noteAskLength({ title: "abc", content: "12345" }), 9);
  assert.equal(noteAskLength({ title: null, content: "12345" }), 5);
  assert.equal(noteAskLength({ title: "", content: "12345" }), 5);
});

test("cited article to chip citation", () => {
  assert.deepEqual(citedToCitation({ document: "BLHS", law_version: null, dieu_number: "173", dieu_title: null }),
    { dieu_number: "173", dieu_title: "", law_version: "BLHS" });
});

test("note sort options and draft dirty detection", () => {
  assert.deepEqual(NOTE_SORT_OPTIONS.map((o) => o.value), ["updated_at", "created_at", "title"]);
  const saved = normalizeNoteDraft({ title: " Tạm giữ ", content: "Điều 117 ", tag: " ôn thi ", chapter: "VII" });
  assert.equal(isNoteDraftDirty({ title: "Tạm giữ", content: "Điều 117", tag: "ôn thi", chapter: "VII" }, saved), false);
  assert.equal(isNoteDraftDirty({ title: "Tạm giữ", content: "Điều 118", tag: "ôn thi", chapter: "VII" }, saved), true);
  assert.equal(isNoteDraftDirty({ title: "Tạm giữ", content: "Điều 117", tag: "ôn thi", chapter: "I" }, saved), true);
});
