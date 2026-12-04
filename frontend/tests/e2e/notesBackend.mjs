// Fake Vở ghi backend for the mocked suite, after docs/vo-ghi/API-CONTRACT.md. Three modes:
//   "v2"          migration 0015 applied: chương, cited_articles, search, AI history.
//   "nomigration" v2 backend before 0015: new fields null, chapter not kept, chapter filter empty,
//                 history available:false (contract 0).
//   "legacy"      backend older than v2: no /config, /analyze, GET /{id}, /ai-history (405/404),
//                 `q`/`chapter`/`limit` ignored, notes without the new fields.
// Note texts are fictional study notes, only for layout and behaviour checks. Điều titles and chương
// ranges were checked against ingestion/chunks.json (Điều 117, 118, 119 BLTTHS; Điều 173 BLHS).

export const NOTE_MARK = "GHI-CHU-E2E";
export const BLTTHS_VERSION = "BLTTHS 2015 (số 101/2015/QH13, sửa đổi bổ sung 2021)";
export const BLHS_VERSION = "BLHS - Văn bản hợp nhất năm 2025";
export const NOTE_ASK_MAX = 3000;

export const NOTE_CHAPTERS = [
  { number: "I", title: "PHẠM VI ĐIỀU CHỈNH, NHIỆM VỤ, HIỆU LỰC CỦA BỘ LUẬT TỐ TỤNG HÌNH SỰ", dieu_from: "1", dieu_to: "6", dieu_count: 6 },
  { number: "VII", title: "BIỆN PHÁP NGĂN CHẶN, BIỆN PHÁP CƯỠNG CHẾ", dieu_from: "109", dieu_to: "130", dieu_count: 22 },
  { number: "XVIII", title: "NHỮNG QUY ĐỊNH CHUNG", dieu_from: "236", dieu_to: "242", dieu_count: 7 },
  { number: "XX", title: "NHỮNG QUY ĐỊNH CHUNG", dieu_from: "250", dieu_to: "267", dieu_count: 18 },
  { number: "XXXV", title: "NHỮNG QUY ĐỊNH CHUNG", dieu_from: "491", dieu_to: "496", dieu_count: 6 }
];

// The slice of the corpus the fake analyser knows: (document, Điều) -> title, chương.
const CORPUS = {
  BLTTHS: { 117: ["Tạm giữ", "VII"], 118: ["Thời hạn tạm giữ", "VII"], 119: ["Tạm giam", "VII"], 1: ["Phạm vi điều chỉnh", "I"] },
  BLHS: { 173: ["Tội trộm cắp tài sản", null] }
};

// Contract 2: "Điều N [BLHS|BLTTHS]", default BLTTHS, only Điều in the corpus, no duplicate pairs.
export function citedArticles(title, content) {
  const text = `${title ?? ""}\n${content}`;
  const found = [];
  for (const match of text.matchAll(/Điều\s+(\d+)(?:\s+(BLHS|BLTTHS))?/g)) {
    const document = match[2] ?? "BLTTHS";
    const entry = CORPUS[document][match[1]];
    if (!entry || found.some((a) => a.document === document && a.dieu_number === match[1])) continue;
    found.push({ document, law_version: document === "BLHS" ? BLHS_VERSION : BLTTHS_VERSION, dieu_number: match[1], dieu_title: entry[0], chapter: entry[1] });
  }
  return found;
}

export function suggestChapter(cited) {
  if (!cited) return null;
  const counts = new Map();
  for (const article of cited) {
    if (article.document === "BLTTHS" && article.chapter) counts.set(article.chapter, (counts.get(article.chapter) ?? 0) + 1);
  }
  let best = null;
  for (const [chapter, count] of counts) if (best === null || count > counts.get(best)) best = chapter;
  return best;
}

const fold = (text) => text.toLowerCase().replace(/đ/g, "d").normalize("NFD").replace(/[̀-ͯ]/g, "").replace(/[^\p{L}\p{N}]+/gu, " ").trim();

let idCounter = 0;
const newId = () => `6f1c0000-0000-4000-8000-${String(++idCounter).padStart(12, "0")}`;
const stamp = (minute) => `2026-12-04T08:${String(minute).padStart(2, "0")}:00+00:00`;

export const LONG_NOTE_CONTENT = `${NOTE_MARK} ôn tập dài. ${"Tạm giữ theo Điều 117. ".repeat(140)}`;

// The notes a fresh account starts with, newest first by updated_at.
export function seedNotes() {
  const raw = [
    { title: "Biện pháp ngăn chặn", tag: "ôn thi", chapter: "VII", content: `${NOTE_MARK} 1. Tạm giữ trong trường hợp khẩn cấp: Điều 117, thời hạn theo Điều 118.`, minute: 50 },
    { title: null, tag: null, chapter: null, content: `Người bị giữ trong trường hợp khẩn cấp phải được giải ngay đến cơ quan có thẩm quyền. ${NOTE_MARK} 2 nhắc Điều 119 và Điều 173 BLHS.`, minute: 40 },
    { title: "Chứng cứ", tag: null, chapter: null, content: `${NOTE_MARK} 3. Ghi chú không nhắc điều luật nào.`, minute: 30 },
    { title: "Ôn tập dài", tag: null, chapter: "VII", content: LONG_NOTE_CONTENT, minute: 20 }
  ];
  return raw.map((note) => {
    const cited = citedArticles(note.title, note.content);
    return { id: newId(), title: note.title, content: note.content, tag: note.tag, chapter: note.chapter, cited_articles: cited,
      created_at: stamp(note.minute), updated_at: stamp(note.minute) };
  });
}

export function baseNotes(mode = "v2", { seed = false } = {}) {
  return {
    mode,
    items: seed ? seedNotes() : [],
    // { [noteId]: [history item, newest first] }
    history: {},
    // Bodies received, for the checks: { method, path, query, body }.
    log: [],
    // Answers 422 note_too_long to the next scope "note" ask whatever the length (the saved note on
    // the server is longer than the copy the page has).
    forceTooLong: false,
    // Milliseconds GET /api/notes waits (a slow list).
    listDelay: 0
  };
}

const ANSWER = `${NOTE_MARK} Câu trả lời mẫu về ghi chú (dữ liệu giả định, chỉ để kiểm bố cục).`;
const ASK_CITATIONS = [{ dieu_number: "118", dieu_title: "Thời hạn tạm giữ", law_version: BLTTHS_VERSION }];

// Answers one /api/notes* request. `reply(status, body)` sends JSON, `replyEmpty(status)` a body-less
// answer, `replySse(text)` an event stream. Returns true when it answered.
export async function handleNotes(state, { method, path, query, body }, { reply, replyEmpty, replySse }) {
  state.log.push({ method, path, query: Object.fromEntries(query), body });
  const v2 = state.mode !== "legacy";
  const fields = state.mode === "v2";
  const out = (note) => {
    const base = { id: note.id, title: note.title, content: note.content, tag: note.tag, created_at: note.created_at, updated_at: note.updated_at };
    if (!v2) return base;
    return fields
      ? { ...base, chapter: note.chapter, cited_articles: note.cited_articles, suggested_chapter: suggestChapter(note.cited_articles) }
      : { ...base, chapter: null, cited_articles: null, suggested_chapter: null };
  };
  const err = (status, code, message) => reply(status, { error: { code, message } });
  const find = (id) => state.items.find((note) => note.id === id);
  const validChapter = (chapter) => chapter === null || NOTE_CHAPTERS.some((c) => c.number === chapter);

  if (path === "/api/notes/config") {
    if (!v2) return replyEmpty(405);
    return reply(200, {
      chapters: NOTE_CHAPTERS,
      features: { chapters: true, note_fields: fields, ai_history: fields },
      limits: { content_max_chars: 20000, passage_max_chars: 3000, note_ask_max_chars: NOTE_ASK_MAX, list_page_max: 100 }
    });
  }
  if (path === "/api/notes/analyze" && method === "POST") {
    if (!v2) return replyEmpty(405);
    const cited = citedArticles(body.title, body.content);
    return reply(200, { cited_articles: cited, suggested_chapter: suggestChapter(cited) });
  }
  if (path === "/api/notes/ask" && method === "POST") {
    const scope = body.scope ?? "selection";
    if (scope === "selection" && !body.passage) return err(422, "validation_error", "Invalid request");
    if (scope === "note" && (!body.note_id || body.passage !== undefined)) return err(422, "validation_error", "Invalid request");
    let note = null;
    if (body.note_id) {
      note = find(body.note_id);
      if (!note) return err(404, "http_error", "Note not found");
      if (scope === "note") {
        const length = note.title ? note.title.length + 1 + note.content.length : note.content.length;
        if (state.forceTooLong || length > NOTE_ASK_MAX) {
          state.forceTooLong = false;
          return err(422, "note_too_long", "The note is longer than 3000 characters - select a part of it.");
        }
      }
    }
    const conversationId = body.conversation_id ?? "0b7d0000-0000-4000-8000-000000000001";
    if (note && fields) {
      const items = state.history[note.id] ?? (state.history[note.id] = []);
      items.unshift({ id: newId(), note_id: note.id, scope, question: body.question, answer: ANSWER, citations: ASK_CITATIONS, is_fallback: false,
        conversation_id: conversationId, created_at: new Date().toISOString() });
    }
    const sse = (name, data) => `event: ${name}\ndata: ${JSON.stringify(data)}\n\n`;
    return replySse(sse("status", { message: "Đang đọc câu hỏi..." }) + sse("answer_delta", { delta: ANSWER })
      + sse("citations", { citations: ASK_CITATIONS, related_articles: [], conversation_id: conversationId, rewritten_question: body.question }) + sse("done", {}));
  }

  const historyMatch = path.match(/^\/api\/notes\/([^/]+)\/ai-history(?:\/([^/]+))?$/);
  if (historyMatch) {
    if (!v2) return err(404, "http_error", "Not Found");
    const note = find(historyMatch[1]);
    if (!note) return err(404, "http_error", "Note not found");
    if (method === "GET" && !historyMatch[2]) {
      return reply(200, fields ? { available: true, items: (state.history[note.id] ?? []).slice(0, 50) } : { available: false, items: [] });
    }
    if (method === "DELETE" && historyMatch[2]) {
      const items = state.history[note.id] ?? [];
      const index = items.findIndex((item) => item.id === historyMatch[2]);
      if (index < 0) return err(404, "http_error", "History item not found");
      items.splice(index, 1);
      return replyEmpty(204);
    }
  }

  if (path === "/api/notes" && method === "GET") {
    if (state.listDelay > 0) await new Promise((resolve) => setTimeout(resolve, state.listDelay));
    let list = [...state.items].sort((a, b) => b.updated_at.localeCompare(a.updated_at));
    if (!v2) return reply(200, { notes: list.map(out) });
    const q = query.get("q");
    if (q) {
      const words = fold(q).split(" ").filter(Boolean).slice(0, 8);
      list = list.filter((note) => words.every((word) => fold(`${note.title ?? ""} ${note.tag ?? ""} ${note.content}`).includes(word)));
    }
    const chapter = query.get("chapter");
    if (chapter) list = fields ? list.filter((note) => (chapter === "none" ? note.chapter === null : note.chapter === chapter)) : [];
    const limitParam = query.get("limit");
    const offset = Number(query.get("offset") ?? 0);
    const limit = limitParam === null ? 500 : Number(limitParam);
    const page = list.slice(offset, offset + limit);
    const hasMore = offset + limit < list.length;
    return reply(200, { notes: page.map(out), has_more: hasMore, next_offset: hasMore ? offset + limit : null });
  }
  if (path === "/api/notes" && method === "POST") {
    if (v2 && "chapter" in body && !validChapter(body.chapter)) return err(422, "invalid_chapter", "chapter must be one of the numbers in GET /api/notes/config");
    const now = new Date().toISOString();
    const note = { id: newId(), title: body.title ?? null, content: body.content, tag: body.tag ?? null, chapter: fields ? body.chapter ?? null : null,
      cited_articles: citedArticles(body.title, body.content), created_at: now, updated_at: now };
    state.items.push(note);
    return reply(201, out(note));
  }
  const noteMatch = path.match(/^\/api\/notes\/([^/]+)$/);
  if (noteMatch) {
    const note = find(noteMatch[1]);
    if (method === "GET") {
      if (!v2) return replyEmpty(405);
      return note ? reply(200, out(note)) : err(404, "http_error", "Note not found");
    }
    if (!note) return err(404, "http_error", "Note not found");
    if (method === "PUT") {
      if (v2 && "chapter" in body && !validChapter(body.chapter)) return err(422, "invalid_chapter", "chapter must be one of the numbers in GET /api/notes/config");
      Object.assign(note, { title: body.title ?? null, content: body.content, tag: body.tag ?? null, updated_at: new Date().toISOString(),
        cited_articles: citedArticles(body.title, body.content) });
      // Contract 5: a PUT without `chapter` keeps the stored one.
      if (fields && "chapter" in body) note.chapter = body.chapter;
      return reply(200, out(note));
    }
    if (method === "DELETE") {
      state.items = state.items.filter((item) => item.id !== note.id);
      delete state.history[note.id];
      return replyEmpty(204);
    }
  }
  return err(404, "http_error", "Not Found");
}
