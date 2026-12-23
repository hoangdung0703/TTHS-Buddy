// Fake Vở ghi backend for the mocked suite, after docs/vo-ghi/API-CONTRACT.md. Three modes:
//   "v2"          migration 0015 applied: chương, cited_articles, search, AI history.
//   "nomigration" v2 backend before 0015: new fields null, chapter not kept, chapter filter empty,
//                 history available:false (contract 0).
//   "legacy"      backend older than v2: no /config, /analyze, GET /{id}, /ai-history (405/404),
//                 `q`/`chapter`/`limit` ignored, notes without the new fields.
// Note texts are fictional study notes, only for layout and behaviour checks. Điều titles and chương
// ranges were checked against ingestion/chunks.json (Điều 117, 118, 119 BLTTHS; Điều 173 BLHS).
import { createHash } from "node:crypto";

export const NOTE_MARK = "GHI-CHU-E2E";
export const BLTTHS_VERSION = "BLTTHS 2015 (số 101/2015/QH13, sửa đổi bổ sung 2021)";
export const BLHS_VERSION = "BLHS - Văn bản hợp nhất năm 2025";
export const NOTE_ASK_MAX = 3000;
export const NOTE_CHECK_MAX = 6000;
export const NOTE_CHECK_PROMPT_VERSION = "b7-v1";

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
      created_at: stamp(note.minute), updated_at: stamp(note.minute), is_pinned: false, pinned_at: null };
  });
}

export function baseNotes(
  mode = "v2",
  {
    seed = false,
    noteQuiz = false,
    noteQuizAllowedEmails = null,
    noteCheck = false,
    noteCheckAllowedEmails = null,
    pinMode = "v2"
  } = {}
) {
  return {
    mode,
    // "v2" (migration 0018 applied), "no_pin_migration" (503 notes_pin_unavailable on PATCH is_pinned),
    // "omit_pin" (older v2 backend without is_pinned/pinned_at or PATCH).
    pinMode,
    // true | false | "omit" (omits features.note_quiz to simulate a pre-B8-1 backend).
    noteQuiz,
    // Optional allowlist of emails when noteQuiz is true (mirrors NOTE_QUIZ_ALLOWED_EMAILS).
    noteQuizAllowedEmails,
    // true | false | "omit" (omits features.note_check to simulate a pre-B7 backend).
    noteCheck,
    // Optional allowlist of emails when noteCheck is true (mirrors NOTE_CHECK_ALLOWED_EMAILS).
    noteCheckAllowedEmails,
    items: seed ? seedNotes() : [],
    // { [noteId]: [history item, newest first] }
    history: {},
    // B8-1 quizzes: array of stored quiz records (newest first).
    quizzes: [],
    // B7 note checks: { [noteId]: { content_hash, prompt_version, checked_at, cited_articles, flags } }.
    checks: {},
    // Optional per-note flags override for POST /check: { [noteId]: NoteCheckFlag[] | ((note) => NoteCheckFlag[]) }.
    checkFlagsByNote: {},
    // Milliseconds POST /api/notes/{id}/check waits (for testing busy/double-click lock).
    checkDelay: 0,
    // Optional one-shot error for POST /api/notes/{id}/check: { status, code, message }.
    checkError: null,
    // Bodies received, for the checks: { method, path, query, body }.
    log: [],
    // Answers 422 note_too_long to the next scope "note" ask whatever the length (the saved note on
    // the server is longer than the copy the page has).
    forceTooLong: false,
    // Milliseconds GET /api/notes waits (a slow list).
    listDelay: 0,
    // Milliseconds POST /api/notes/{id}/quizzes waits (for testing loading/double-click lock).
    quizCreateDelay: 0,
    // Optional one-shot error for POST /api/notes/{id}/quizzes: { status, code, message }.
    quizCreateError: null,
    // Controls `saved` in POST .../submit response.
    quizSubmitSaved: true
  };
}

function noteCheckContentHash(note) {
  const payload = `${(note.title ?? "").trim()}\n${note.content}`;
  return createHash("sha256").update(payload).digest("hex");
}

function defaultCheckFlags(note) {
  if (/05 ngày/i.test(note.content)) {
    return [
      {
        source_document: "BLTTHS",
        dieu_number: "118",
        note_excerpt: "thời hạn tạm giữ ban đầu không quá 05 ngày",
        law_quote: "Thời hạn tạm giữ không quá 03 ngày kể từ khi Cơ quan điều tra",
        category: "number_or_deadline",
        confidence: "high",
        brief_reason: "Nên đối chiếu lại thời hạn tạm giữ ban đầu tại Điều 118 BLTTHS (không quá 03 ngày)."
      }
    ];
  }
  return [];
}

const ANSWER = `${NOTE_MARK} Câu trả lời mẫu về ghi chú (dữ liệu giả định, chỉ để kiểm bố cục).`;
const ASK_CITATIONS = [{ dieu_number: "118", dieu_title: "Thời hạn tạm giữ", law_version: BLTTHS_VERSION }];

let quizIdCounter = 0;
const newQuizId = () => `b7c10000-0000-4000-8000-${String(++quizIdCounter).padStart(12, "0")}`;

// Builds deterministic fake 4-choice questions grounded in the note's cited_articles (for layout & flow tests).
export function makeFakeNoteQuiz(note, { createdAt = new Date().toISOString() } = {}) {
  const articles = note.cited_articles && note.cited_articles.length > 0 ? note.cited_articles : [];
  const primary = articles[0] ?? { document: "BLTTHS", law_version: BLTTHS_VERSION, dieu_number: "118", dieu_title: "Thời hạn tạm giữ", chapter: "VII" };
  const secondary = articles[1] ?? primary;
  const questions = [
    {
      question_id: "nq-1",
      question_text: `Câu hỏi giả định 1 về Điều ${primary.dieu_number} ${primary.document} (${NOTE_MARK}): chọn phương án đúng?`,
      mcq_options: ["Phương án A đúng", "Phương án B sai", "Phương án C sai", "Phương án D sai"],
      mcq_correct: "Phương án A đúng",
      source_document: primary.document,
      dieu_number: primary.dieu_number,
      evidence_quote: `Trích đoạn giả định Điều ${primary.dieu_number} ${primary.document}.`,
      explanation: `Giải thích giả định căn cứ Điều ${primary.dieu_number} ${primary.document}.`
    },
    {
      question_id: "nq-2",
      question_text: `Câu hỏi giả định 2 về Điều ${secondary.dieu_number} ${secondary.document} (${NOTE_MARK}): chọn nhận định chính xác?`,
      mcq_options: ["Nhận định 1 sai", "Nhận định 2 đúng", "Nhận định 3 sai", "Nhận định 4 sai"],
      mcq_correct: "Nhận định 2 đúng",
      source_document: secondary.document,
      dieu_number: secondary.dieu_number,
      evidence_quote: `Trích đoạn giả định Điều ${secondary.dieu_number} ${secondary.document}.`,
      explanation: `Giải thích giả định căn cứ Điều ${secondary.dieu_number} ${secondary.document}.`
    },
    {
      question_id: "nq-3",
      question_text: `Câu hỏi giả định 3 về Điều ${primary.dieu_number} ${primary.document} (${NOTE_MARK}): thời điểm áp dụng?`,
      mcq_options: ["Mốc 1 sai", "Mốc 2 sai", "Mốc 3 đúng", "Mốc 4 sai"],
      mcq_correct: "Mốc 3 đúng",
      source_document: primary.document,
      dieu_number: primary.dieu_number,
      evidence_quote: `Trích đoạn giả định khoản 2 Điều ${primary.dieu_number} ${primary.document}.`,
      explanation: `Giải thích giả định khoản 2 Điều ${primary.dieu_number} ${primary.document}.`
    }
  ];
  return {
    id: newQuizId(),
    note_id: note.id,
    note_title: note.title,
    question_count: questions.length,
    cited_articles: articles,
    questions,
    last_score: null,
    last_total: null,
    last_submitted_at: null,
    created_at: createdAt
  };
}

// Answers one /api/notes* request. `reply(status, body)` sends JSON, `replyEmpty(status)` a body-less
// answer, `replySse(text)` an event stream. Returns true when it answered.
export async function handleNotes(state, { method, path, query, body, email = null }, { reply, replyEmpty, replySse }) {
  state.log.push({ method, path, query: Object.fromEntries(query), body, email });
  const v2 = state.mode !== "legacy";
  const fields = state.mode === "v2";
  const quizEnabledForCaller =
    v2 &&
    state.noteQuiz === true &&
    (state.noteQuizAllowedEmails === null || (email !== null && state.noteQuizAllowedEmails.includes(email)));
  const checkEnabledForCaller =
    v2 &&
    state.noteCheck === true &&
    (state.noteCheckAllowedEmails === null || (email !== null && state.noteCheckAllowedEmails.includes(email)));
  const out = (note) => {
    const base = { id: note.id, title: note.title, content: note.content, tag: note.tag, created_at: note.created_at, updated_at: note.updated_at };
    if (!v2) return base;
    const pinFields =
      state.pinMode === "omit_pin"
        ? {}
        : state.pinMode === "no_pin_migration"
          ? { is_pinned: false, pinned_at: null }
          : { is_pinned: Boolean(note.is_pinned), pinned_at: note.pinned_at ?? null };
    return fields
      ? { ...base, chapter: note.chapter, cited_articles: note.cited_articles, suggested_chapter: suggestChapter(note.cited_articles), ...pinFields }
      : { ...base, chapter: null, cited_articles: null, suggested_chapter: null, ...pinFields };
  };
  const quizSummaryOut = (quiz) => ({
    id: quiz.id,
    note_id: quiz.note_id,
    note_title: quiz.note_title,
    question_count: quiz.question_count,
    cited_articles: quiz.cited_articles,
    last_score: quiz.last_score,
    last_total: quiz.last_total,
    last_submitted_at: quiz.last_submitted_at,
    created_at: quiz.created_at
  });
  const quizDetailOut = (quiz) => ({
    ...quizSummaryOut(quiz),
    // Strictly strip mcq_correct, explanation, evidence_quote before submission (contract 10).
    questions: quiz.questions.map(({ question_id, question_text, mcq_options, source_document, dieu_number }) => ({
      question_id,
      question_text,
      mcq_options,
      source_document,
      dieu_number
    }))
  });
  const err = (status, code, message) => reply(status, { error: { code, message } });
  const notFound = () => reply(404, { detail: "Not Found" });
  const find = (id) => state.items.find((note) => note.id === id);
  const validChapter = (chapter) => chapter === null || NOTE_CHAPTERS.some((c) => c.number === chapter);

  if (path === "/api/notes/config") {
    if (!v2) return replyEmpty(405);
    const features = { chapters: true, note_fields: fields, ai_history: fields };
    if (state.noteQuiz !== "omit") {
      features.note_quiz = quizEnabledForCaller;
    }
    if (state.noteCheck !== "omit") {
      features.note_check = checkEnabledForCaller;
    }
    return reply(200, {
      chapters: NOTE_CHAPTERS,
      features,
      limits: { content_max_chars: 20000, passage_max_chars: 3000, note_ask_max_chars: NOTE_ASK_MAX, list_page_max: 100 }
    });
  }
  if (path === "/api/notes/quizzes" && method === "GET") {
    if (!quizEnabledForCaller) return notFound();
    const limit = Number(query.get("limit") ?? 50);
    const list = [...state.quizzes]
      .sort((a, b) => b.created_at.localeCompare(a.created_at))
      .slice(0, limit)
      .map(quizSummaryOut);
    return reply(200, { quizzes: list });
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

  // B7: Per-note contradiction check routes (contract 11).
  const noteCheckMatch = path.match(/^\/api\/notes\/([^/]+)\/check$/);
  if (noteCheckMatch) {
    if (!checkEnabledForCaller) return notFound();
    const note = find(noteCheckMatch[1]);
    if (!note) return err(404, "http_error", "Note not found");
    const contentHash = noteCheckContentHash(note);
    const cited = citedArticles(note.title, note.content);
    const stored = state.checks[note.id] ?? null;

    if (method === "GET") {
      if (!stored) {
        return reply(200, {
          status: "none",
          cached: null,
          note_id: note.id,
          content_hash: contentHash,
          prompt_version: NOTE_CHECK_PROMPT_VERSION,
          checked_at: null,
          cited_articles: cited,
          flags: []
        });
      }
      if (stored.content_hash === contentHash && stored.prompt_version === NOTE_CHECK_PROMPT_VERSION) {
        return reply(200, {
          status: "fresh",
          cached: null,
          note_id: note.id,
          content_hash: contentHash,
          prompt_version: NOTE_CHECK_PROMPT_VERSION,
          checked_at: stored.checked_at,
          cited_articles: stored.cited_articles,
          flags: stored.flags
        });
      }
      return reply(200, {
        status: "stale",
        cached: null,
        note_id: note.id,
        content_hash: contentHash,
        prompt_version: NOTE_CHECK_PROMPT_VERSION,
        checked_at: stored.checked_at,
        cited_articles: cited,
        flags: []
      });
    }

    if (method === "POST") {
      if (state.checkDelay > 0) {
        await new Promise((resolve) => setTimeout(resolve, state.checkDelay));
      }
      if (state.checkError !== null) {
        const injected = state.checkError;
        state.checkError = null;
        return err(injected.status, injected.code, injected.message ?? "error");
      }
      const combinedLen = note.title ? note.title.length + 1 + note.content.length : note.content.length;
      if (combinedLen > NOTE_CHECK_MAX) {
        return err(422, "note_too_long", "Note exceeds 6000 characters");
      }
      if (cited.length === 0) {
        return err(422, "note_no_articles", "Note cites no valid articles");
      }
      if (stored && stored.content_hash === contentHash && stored.prompt_version === NOTE_CHECK_PROMPT_VERSION) {
        return reply(200, {
          status: "fresh",
          cached: true,
          note_id: note.id,
          content_hash: contentHash,
          prompt_version: NOTE_CHECK_PROMPT_VERSION,
          checked_at: stored.checked_at,
          cited_articles: stored.cited_articles,
          flags: stored.flags
        });
      }
      const override = state.checkFlagsByNote[note.id];
      const flags = typeof override === "function" ? override(note) : Array.isArray(override) ? override : defaultCheckFlags(note);
      const record = {
        content_hash: contentHash,
        prompt_version: NOTE_CHECK_PROMPT_VERSION,
        checked_at: new Date().toISOString(),
        cited_articles: cited,
        flags
      };
      state.checks[note.id] = record;
      return reply(200, {
        status: "fresh",
        cached: false,
        note_id: note.id,
        content_hash: contentHash,
        prompt_version: NOTE_CHECK_PROMPT_VERSION,
        checked_at: record.checked_at,
        cited_articles: cited,
        flags
      });
    }
  }

  // B8-1: Per-note quiz routes (contract 10).
  const noteQuizzesMatch = path.match(/^\/api\/notes\/([^/]+)\/quizzes(?:\/([^/]+)(?:\/(submit))?)?$/);
  if (noteQuizzesMatch) {
    if (!quizEnabledForCaller) return notFound();
    const [, noteIdParam, quizIdParam, actionParam] = noteQuizzesMatch;
    const note = find(noteIdParam);
    if (!note) return err(404, "http_error", "Note not found");

    if (!quizIdParam && method === "GET") {
      const limit = Number(query.get("limit") ?? 50);
      const list = state.quizzes
        .filter((quiz) => quiz.note_id === note.id)
        .sort((a, b) => b.created_at.localeCompare(a.created_at))
        .slice(0, limit)
        .map(quizSummaryOut);
      return reply(200, { quizzes: list });
    }
    if (!quizIdParam && method === "POST") {
      if (state.quizCreateDelay > 0) {
        await new Promise((resolve) => setTimeout(resolve, state.quizCreateDelay));
      }
      if (state.quizCreateError !== null) {
        const injected = state.quizCreateError;
        state.quizCreateError = null;
        return err(injected.status, injected.code, injected.message ?? "error");
      }
      const cited = citedArticles(note.title, note.content);
      if (cited.length === 0) {
        return err(422, "note_no_articles", "Note cites no valid articles");
      }
      const quiz = makeFakeNoteQuiz({ ...note, cited_articles: cited });
      state.quizzes.unshift(quiz);
      return reply(201, quizDetailOut(quiz));
    }
    const quizIndex = state.quizzes.findIndex((item) => item.id === quizIdParam && item.note_id === note.id);
    if (quizIndex < 0) return err(404, "http_error", "Quiz not found");
    const quiz = state.quizzes[quizIndex];
    if (!actionParam && method === "GET") {
      return reply(200, quizDetailOut(quiz));
    }
    if (!actionParam && method === "DELETE") {
      state.quizzes.splice(quizIndex, 1);
      return replyEmpty(204);
    }
    if (actionParam === "submit" && method === "POST") {
      const answers = Array.isArray(body?.answers) ? body.answers : [];
      const byId = new Map(quiz.questions.map((q) => [q.question_id, q]));
      const seen = new Set();
      if (answers.length === 0) return err(400, "note_quiz_invalid_answer", "Invalid answers");
      for (const answer of answers) {
        if (!byId.has(answer.question_id) || seen.has(answer.question_id)) {
          return err(400, "note_quiz_invalid_answer", "Invalid answers");
        }
        seen.add(answer.question_id);
      }
      const submittedById = new Map(answers.map((a) => [a.question_id, a.selected_option]));
      let score = 0;
      const results = quiz.questions.map((q) => {
        const isCorrect = submittedById.get(q.question_id) === q.mcq_correct;
        if (isCorrect) score += 1;
        return {
          question_id: q.question_id,
          is_correct: isCorrect,
          mcq_correct: q.mcq_correct,
          source_document: q.source_document,
          dieu_number: q.dieu_number,
          evidence_quote: q.evidence_quote,
          explanation: q.explanation
        };
      });
      const saved = state.quizSubmitSaved !== false;
      if (saved) {
        quiz.last_score = score;
        quiz.last_total = quiz.questions.length;
        quiz.last_submitted_at = new Date().toISOString();
      }
      return reply(200, {
        quiz_id: quiz.id,
        note_id: note.id,
        score,
        total: quiz.questions.length,
        saved,
        results
      });
    }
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
    const sortParam = query.get("sort") ?? "updated_at";
    if (v2 && !["updated_at", "created_at", "title"].includes(sortParam)) {
      return err(422, "validation_error", "Invalid sort");
    }
    const compareTitle = (a, b) => {
      const ta = (a.title ?? "").trim();
      const tb = (b.title ?? "").trim();
      if (!ta && !tb) return 0;
      if (!ta) return 1;
      if (!tb) return -1;
      return ta.localeCompare(tb, "vi-VN", { sensitivity: "base" });
    };
    const compareSort = (a, b) => {
      if (v2 && state.pinMode === "v2") {
        const pa = Boolean(a.is_pinned);
        const pb = Boolean(b.is_pinned);
        if (pa !== pb) return pa ? -1 : 1;
        if (pa && pb) {
          const pinCmp = (b.pinned_at ?? "").localeCompare(a.pinned_at ?? "");
          if (pinCmp !== 0) return pinCmp;
        }
      }
      if (!v2 || sortParam === "updated_at") {
        const cmp = b.updated_at.localeCompare(a.updated_at);
        return cmp !== 0 ? cmp : b.id.localeCompare(a.id);
      }
      if (sortParam === "created_at") {
        const cmp = b.created_at.localeCompare(a.created_at);
        return cmp !== 0 ? cmp : b.id.localeCompare(a.id);
      }
      const cmp = compareTitle(a, b);
      return cmp !== 0 ? cmp : b.id.localeCompare(a.id);
    };
    let list = [...state.items].sort(compareSort);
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
      cited_articles: citedArticles(body.title, body.content), created_at: now, updated_at: now, is_pinned: false, pinned_at: null };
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
    if (method === "PATCH") {
      if (!v2 || state.pinMode === "omit_pin") return replyEmpty(405);
      if (!body || typeof body !== "object" || Object.keys(body).length === 0) return err(422, "validation_error", "Empty patch");
      if ("content" in body && body.content === null) return err(422, "validation_error", "Invalid content");
      if ("is_pinned" in body && typeof body.is_pinned !== "boolean") return err(422, "validation_error", "Invalid is_pinned");
      if ("chapter" in body && !validChapter(body.chapter)) return err(422, "invalid_chapter", "Invalid chapter");
      if ("is_pinned" in body && state.pinMode === "no_pin_migration") {
        return err(503, "notes_pin_unavailable", "Note pinning requires migration 0018");
      }
      const hasContentChange = ["title", "content", "tag", "chapter"].some((key) => key in body);
      if ("is_pinned" in body) {
        note.is_pinned = body.is_pinned;
        note.pinned_at = body.is_pinned ? new Date().toISOString() : null;
      }
      if (hasContentChange) {
        if ("title" in body) note.title = body.title ?? null;
        if ("content" in body) note.content = body.content;
        if ("tag" in body) note.tag = body.tag ?? null;
        if (fields && "chapter" in body) note.chapter = body.chapter ?? null;
        note.updated_at = new Date().toISOString();
        note.cited_articles = citedArticles(note.title, note.content);
      }
      return reply(200, out(note));
    }
    if (method === "DELETE") {
      state.items = state.items.filter((item) => item.id !== note.id);
      delete state.history[note.id];
      delete state.checks[note.id];
      state.quizzes = state.quizzes.filter((quiz) => quiz.note_id !== note.id);
      return replyEmpty(204);
    }
  }
  return err(404, "http_error", "Not Found");
}
