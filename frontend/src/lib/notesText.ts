// Pure helpers of the Vở ghi page (docs/vo-ghi/API-CONTRACT.md). No React, no fetch: covered by
// tests/notesText.test.mjs.

// Shape shared with the API types, restated here so this module has no imports.
interface ChapterLike {
  number: string;
  title: string;
  dieu_from: string;
  dieu_to: string;
}

interface CitedLike {
  document: string;
  law_version: string | null;
  dieu_number: string;
  dieu_title: string | null;
}

export const AUTO_TITLE_MAX_CHARS = 60;

// The title shown for a note without one: its first non-empty line, cut at the first sentence end,
// at most `max` characters and never in the middle of a word (an ellipsis marks the cut). Display
// only: never written back to the note. "" for an empty note.
export function autoTitle(content: string, max: number = AUTO_TITLE_MAX_CHARS): string {
  const firstLine = content.split(/\r?\n/).map((line) => line.trim()).find((line) => line.length > 0) ?? "";
  const line = firstLine.replace(/\s+/g, " ");
  // First sentence: up to ". ", "? " or "! " (a full stop inside "Điều 117.2" or "1.000" is not one).
  const sentenceEnd = line.search(/[.?!…](\s|$)/);
  const sentence = sentenceEnd >= 0 ? line.slice(0, sentenceEnd + 1) : line;
  if (sentence.length <= max) {
    return sentence;
  }
  const cut = sentence.slice(0, max + 1);
  const lastSpace = cut.lastIndexOf(" ");
  // A single word longer than `max` is cut hard: nothing better to do.
  const head = lastSpace > 0 ? cut.slice(0, lastSpace) : sentence.slice(0, max);
  return `${head.replace(/[\s,;:.\-–—]+$/, "")}…`;
}

// Title to display and whether it is the automatic one (shown lighter than a real title).
export function displayTitle(note: { title: string | null; content: string }): { text: string; auto: boolean } {
  const title = note.title?.trim() ?? "";
  if (title.length > 0) {
    return { text: title, auto: false };
  }
  const derived = autoTitle(note.content);
  return { text: derived.length > 0 ? derived : "Ghi chú trống", auto: true };
}

// Names inside a chương title that keep their capital letters once the upper-case title from the
// corpus is put in sentence case.
const PROPER_NAMES: [RegExp, string][] = [
  [/bộ luật tố tụng hình sự/g, "Bộ luật Tố tụng hình sự"],
  [/bộ luật hình sự/g, "Bộ luật Hình sự"],
  [/viện kiểm sát/g, "Viện kiểm sát"],
  [/tòa án/g, "Tòa án"],
  [/cơ quan điều tra/g, "Cơ quan điều tra"]
];

// "BIỆN PHÁP NGĂN CHẶN, BIỆN PHÁP CƯỠNG CHẾ" -> "Biện pháp ngăn chặn, biện pháp cưỡng chế".
export function sentenceCase(title: string): string {
  let text = title.trim().toLocaleLowerCase("vi-VN").replace(/\s+/g, " ");
  for (const [pattern, replacement] of PROPER_NAMES) {
    text = text.replace(pattern, replacement);
  }
  return text.length > 0 ? text[0].toLocaleUpperCase("vi-VN") + text.slice(1) : text;
}

export function chapterRange(chapter: ChapterLike): string {
  return chapter.dieu_from === chapter.dieu_to ? `Điều ${chapter.dieu_from}` : `Điều ${chapter.dieu_from}–${chapter.dieu_to}`;
}

// "Chương XVIII · Những quy định chung (Điều 236–242)". The range is part of the label because
// three chương share the title "Những quy định chung".
export function chapterLabel(chapter: ChapterLike): string {
  return `Chương ${chapter.number} · ${sentenceCase(chapter.title)} (${chapterRange(chapter)})`;
}

// Label for a stored chương number, even one missing from the catalogue (catalogue unreadable).
export function chapterLabelFor(number: string, chapters: ChapterLike[]): string {
  const chapter = chapters.find((item) => item.number === number);
  return chapter ? chapterLabel(chapter) : `Chương ${number}`;
}

// Lower case, no diacritics, đ -> d, punctuation as spaces: the same folding the backend applies to
// search_text, used only to filter locally when the backend is older than v2 and ignores `q`.
export function foldForSearch(text: string): string {
  return text
    .toLocaleLowerCase("vi-VN")
    .replace(/đ/g, "d")
    .normalize("NFD")
    .replace(/[̀-ͯ]/g, "")
    .replace(/[^\p{L}\p{N}]+/gu, " ")
    .trim();
}

// Contract 3: every word (first 8) must appear somewhere in title + tag + content.
export function noteMatchesQuery(note: { title: string | null; tag: string | null; content: string }, query: string): boolean {
  const words = foldForSearch(query).split(" ").filter((word) => word.length > 0).slice(0, 8);
  if (words.length === 0) {
    return true;
  }
  const haystack = foldForSearch(`${note.title ?? ""} ${note.tag ?? ""} ${note.content}`);
  return words.every((word) => haystack.includes(word));
}

// Characters the backend checks for "Hỏi AI cả ghi chú" (contract 7): title + newline + content, or
// the content alone without a title.
export function noteAskLength(note: { title: string | null; content: string }): number {
  const title = note.title ?? "";
  return title.length > 0 ? title.length + 1 + note.content.length : note.content.length;
}

// A cited Điều as the Chat citation chip expects it. law_version feeds the full-text lookup; when
// it is missing the document name ("BLTTHS") is the best key there is.
export function citedToCitation(article: CitedLike): { dieu_number: string; dieu_title: string; law_version: string } {
  return { dieu_number: article.dieu_number, dieu_title: article.dieu_title ?? "", law_version: article.law_version ?? article.document };
}

export const NOTE_SORT_OPTIONS: readonly { value: "updated_at" | "created_at" | "title"; label: string }[] = [
  { value: "updated_at", label: "Mới sửa" },
  { value: "created_at", label: "Mới tạo" },
  { value: "title", label: "Tên A–Z" }
];

// Normalized comparison for note editor dirty detection (matches the trimmed payload sent to PUT).
export interface NoteDraftSnapshot {
  title: string;
  content: string;
  tag: string;
  chapter: string;
}

export function normalizeNoteDraft(draft: NoteDraftSnapshot): NoteDraftSnapshot {
  return {
    title: draft.title.trim(),
    content: draft.content.trim(),
    tag: draft.tag.trim(),
    chapter: draft.chapter
  };
}

export function isNoteDraftDirty(current: NoteDraftSnapshot, saved: NoteDraftSnapshot): boolean {
  const a = normalizeNoteDraft(current);
  const b = normalizeNoteDraft(saved);
  return a.title !== b.title || a.content !== b.content || a.tag !== b.tag || a.chapter !== b.chapter;
}
