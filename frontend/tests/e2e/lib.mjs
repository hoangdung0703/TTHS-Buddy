// Shared helpers for the mocked browser suite (see README.md). Nothing here talks to a real backend
// or a real Supabase project: the app is built against two fake origins and every request to them is
// answered by the routes below. Never logs trial text, credentials or tokens.
import { createRequire } from "node:module";
import { existsSync, readdirSync } from "node:fs";
import { homedir } from "node:os";
import { join } from "node:path";

import { baseNotes, handleNotes } from "./notesBackend.mjs";
import { config, FAKE, caseFile, participants, steps, makeUtterances, recordDoc, recordText, clerkRecordDoc, clerkRecordText, chairRecordDoc, chairRecordText, roleBrief, COURT_NAME, DISCLAIMER } from "./fixtures.mjs";

export const PORT = Number(process.env.E2E_PORT ?? 3011);
export const BASE = `http://localhost:${PORT}`;
// Must match the values build.sh bakes into the build.
export const API_ORIGIN = "http://api.e2e.test";
export const SUPABASE_ORIGIN = "http://supabase.e2e.test";

// Playwright is not a dependency of the project. Use $PLAYWRIGHT_MODULE, a resolvable "playwright",
// or the copy npx keeps in its cache (`npx -y playwright@1.64.0 --version` puts one there).
function loadPlaywright() {
  const require = createRequire(import.meta.url);
  const candidates = [process.env.PLAYWRIGHT_MODULE, "playwright"].filter(Boolean);
  const npxRoot = join(homedir(), ".npm", "_npx");
  if (existsSync(npxRoot)) {
    for (const dir of readdirSync(npxRoot)) {
      const path = join(npxRoot, dir, "node_modules", "playwright");
      if (existsSync(path)) candidates.push(path);
    }
  }
  for (const candidate of candidates) {
    try {
      return require(candidate);
    } catch {
      // try the next one
    }
  }
  throw new Error("Playwright not found. Set PLAYWRIGHT_MODULE or run `npx -y playwright@1.64.0 install chromium` once.");
}
export const { chromium } = loadPlaywright();

// --- Results -------------------------------------------------------------------------------------

let failures = 0;
export function check(name, ok) {
  console.log(`${ok ? "PASS" : "FAIL"} ${name}`);
  if (!ok) {
    failures++;
    process.exitCode = 1;
  }
}
export const failureCount = () => failures;

// --- Fake Supabase session ---------------------------------------------------------------------------
// supabase-js reads its session from localStorage key sb-<first host label>-auth-token. A far-future
// expiry means it never tries to refresh. The token is an unsigned placeholder; only the mocked
// backend ever sees it.
const b64url = (value) => Buffer.from(JSON.stringify(value)).toString("base64url");
const FAR_FUTURE = 4102444800; // 2100-01-01
// Stable fake user id per email, so the app can tell users apart.
const userIdFor = (email) => `00000000-0000-4000-8000-${Buffer.from(email).toString("hex").padEnd(12, "0").slice(0, 12)}`;
export const DEFAULT_EMAIL = "sinhvien@e2e.test";

export function fakeSession(email = DEFAULT_EMAIL) {
  const user = { id: userIdFor(email), email, aud: "authenticated", role: "authenticated", app_metadata: {}, user_metadata: {}, created_at: "2026-01-01T00:00:00Z" };
  return {
    access_token: `${b64url({ alg: "none", typ: "JWT" })}.${b64url({ sub: user.id, email, exp: FAR_FUTURE, role: "authenticated" })}.e2e`,
    refresh_token: `e2e-refresh-${user.id}`,
    token_type: "bearer",
    expires_in: 3600,
    expires_at: FAR_FUTURE,
    user
  };
}

// The email inside a fake bearer token, or null without one.
function emailFromAuthorization(header) {
  const token = header?.startsWith("Bearer ") ? header.slice("Bearer ".length) : null;
  try {
    return token ? JSON.parse(Buffer.from(token.split(".")[1], "base64url").toString()).email ?? null : null;
  } catch {
    return null;
  }
}
const STORAGE_KEY = `sb-${new URL(SUPABASE_ORIGIN).hostname.split(".")[0]}-auth-token`;

// --- Mocked backend ------------------------------------------------------------------------------------

export const baseState = (overrides = {}) => ({
  session_id: FAKE, current_step: 6, step_title: "Kiểm sát viên luận tội", status: "active", awaiting: "user",
  allowed_actions: ["speak"], version: 10, text_limits: null, procedure_note: null, clerk_prompt: null, clerk_report: null, pending_question: null, ...overrides
});

// Chat: conversations { id: { title, updated_at, turns: [{ question, answer, created_at, citations }] } }.
// `nextId` names the conversation the next question without a conversation_id starts.
export function baseChat() {
  // recheck: the server's Rule 9 regeneration ran, so a "kiểm lại" status precedes the answer.
  return { conversations: {}, queries: [], nextId: "e2e-conv-1", recheck: false, queryDelay: 0 };
}
// Status lines of backend/app/services/rag_service.py (STATUS_RETRIEVING, STATUS_CROSS_CHECKING,
// STATUS_RECHECKING).
export const CHAT_STATUS_RETRIEVING = "Đang tra cứu luật...";
export const CHAT_STATUS_CROSS_CHECKING = "Đang đối chiếu trích dẫn...";
export const CHAT_STATUS_RECHECKING = "Đang kiểm lại trích dẫn...";
export const CHAT_ANSWER = "Câu trả lời mẫu của trợ lý (dữ liệu giả định, chỉ để kiểm bố cục).";
export const CHAT_CITATIONS = [
  { dieu_number: "119", dieu_title: "Tạm giam", law_version: "BLTTHS 2015" },
  { dieu_number: "88", dieu_title: "Thu thập chứng cứ", law_version: "BLTTHS 2015" }
];

// What the server keeps for a clerk session (user_work): notes and the IV.2/IV.3 draft.
export const baseClerk = () => ({ notes: "", notesUpdatedAt: null, iv2: "", iv3: "", draftUpdatedAt: null, finalized: false, finalizedAt: null });

// Mutable world the routes answer from. Tests set what they need before navigating.
export const world = {
  // "on" | "off" | "head405" (a backend without the HEAD route)
  flag: "on",
  // TRIAL_ALLOWED_EMAILS: null = everyone signed in; a list = only those emails, everyone else
  // (signed out included) gets the flag-off 404.
  allowedEmails: null,
  // async (route) => boolean, consulted first for HEAD /api/trials; true = it answered (e.g. aborted).
  head: null,
  // Milliseconds every /api/trials* answer waits (a slow backend while the probe is pending).
  delay: 0,
  config: config(),
  role: "ksv",
  state: baseState(),
  utterances: makeUtterances(),
  // (route, body) => Promise; null answers 404.
  turn: null,
  create: null,
  clerk: baseClerk(),
  // Optional overrides for the clerk routes: (route, body) => Promise, or a falsy return to fall through.
  notesPut: null,
  draftPut: null,
  finalize: null,
  // Request bodies the clerk routes received, in order: { method, path, body }.
  clerkBodies: [],
  // PUT /decision (presiding judge): (route, body) => Promise; null answers 404.
  decisionPut: null,
  // Chat (contract of /api/chat/*): stored conversations by id, and the POST /api/chat/query bodies.
  chat: baseChat(),
  requests: [],
  // Public article lookup (landing page): "ok" | "404" | "429", and the requests it received.
  publicLegal: "ok",
  publicLegalRequests: [],
  // Vở ghi (notesBackend.mjs): mode, stored notes and AI history, request log.
  notes: baseNotes(),
  // Optional static quiz sets for /quiz regression checks (default empty = EmptyBank).
  quizSets: []
};

export function resetWorld() {
  Object.assign(world, { flag: "on", allowedEmails: null, head: null, delay: 0, config: config(), role: "ksv", state: baseState(), utterances: makeUtterances(), turn: null, create: null,
    clerk: baseClerk(), notesPut: null, draftPut: null, finalize: null, clerkBodies: [], decisionPut: null, chat: baseChat(), requests: [],
    publicLegal: "ok", publicLegalRequests: [], notes: baseNotes(), quizSets: [] });
}

// Contract 3.3: role_brief only in a defendant session; for every other role the key is absent.
export const detail = () => ({
  state: world.state, title: caseFile.title, crime_key: "blhs_173", user_role: world.role, disclaimer: DISCLAIMER,
  court: { name: COURT_NAME, hearing_date: "28/10/2026", venue: "phường A, tỉnh X" },
  participants, case_file: caseFile, steps, utterances: world.utterances,
  ...(world.role === "bi_cao" ? { role_brief: roleBrief() } : {})
});

const cors = {
  "access-control-allow-origin": BASE,
  "access-control-allow-headers": "authorization, content-type",
  "access-control-allow-methods": "GET, POST, PUT, PATCH, HEAD, DELETE, OPTIONS"
};
const json = (status, body) => ({ status, headers: { ...cors, "content-type": "application/json" }, body: JSON.stringify(body) });
export const fulfillJson = (route, status, body) => route.fulfill(json(status, body));
const notFound = () => json(404, { detail: "Not Found" });

export const sseEvent = (name, data) => `event: ${name}\ndata: ${JSON.stringify(data)}\n\n`;
export const fulfillSse = (route, body) => route.fulfill({ status: 200, headers: { ...cors, "content-type": "text/event-stream" }, body });
export const fulfillError = (route, status, code, extra = {}) =>
  route.fulfill(json(status, { error: { code, message: extra.message ?? "m" }, ...(extra.fields ?? {}), ...(extra.state ? { state: extra.state } : {}) }));

async function handleApi(route) {
  const request = route.request();
  const method = request.method();
  const path = new URL(request.url()).pathname;
  if (method === "OPTIONS") {
    return route.fulfill({ status: 204, headers: cors });
  }
  const email = emailFromAuthorization(request.headers().authorization);
  world.requests.push({ method, path, email });
  if (path.startsWith("/api/public/legal/articles/")) {
    // Landing page lookup (anonymous route): world.publicLegal picks found / not found / rate limited.
    const dieu = decodeURIComponent(path.split("/").pop());
    const code = new URL(request.url()).searchParams.get("code");
    world.publicLegalRequests.push({ dieu, code, authorized: Boolean(request.headers().authorization) });
    if (world.publicLegal === "429") return route.fulfill(json(429, { error: { code: "rate_limit_exceeded", message: "Too many requests" } }));
    if (world.publicLegal === "404" || !["bltths", "blhs"].includes(code)) return route.fulfill(json(404, { error: { code: "article_not_found", message: "Article not found" } }));
    return route.fulfill(json(200, { dieu_number: dieu, dieu_title: `Tiêu đề giả định ${dieu}`, law_version: code, source_document: "e2e",
      full_text: `Điều ${dieu}. Tiêu đề giả định ${dieu}\n\n1. Đoạn điều luật giả định, chỉ để kiểm bố cục hộp thoại.` }));
  }
  if (path.startsWith("/api/legal/articles/")) {
    // Fictional full text, long enough that the law dialog scrolls inside itself.
    const dieu = decodeURIComponent(path.split("/").pop());
    return route.fulfill(json(200, { dieu_number: dieu, dieu_title: "Điều luật giả định", law_version: "BLTTHS 2015", source_document: "e2e",
      full_text: Array.from({ length: 30 }, (_, i) => `${i + 1}. Đoạn điều luật giả định số ${i + 1}, chỉ để kiểm bố cục hộp thoại.`).join("\n") }));
  }
  if (path.startsWith("/api/chat/")) {
    return handleChat(route, method, path);
  }
  if (path === "/api/notes" || path.startsWith("/api/notes/")) {
    const query = new URL(request.url()).searchParams;
    const body = request.postData() ? JSON.parse(request.postData()) : null;
    return handleNotes(world.notes, { method, path, query, body, email }, {
      reply: (status, payload) => route.fulfill(json(status, payload)),
      replyEmpty: (status) => route.fulfill({ status, headers: cors }),
      replySse: (text) => fulfillSse(route, text)
    });
  }
  if (!path.startsWith("/api/trials")) {
    if (path === "/api/quiz/generate" && method === "POST") {
      return route.fulfill(json(200, {
        questions: [
          {
            question_id: "static-q1",
            question_text: "Câu hỏi bộ đề chuẩn giả định 1?",
            mcq_options: ["Đáp án A", "Đáp án B", "Đáp án C", "Đáp án D"],
            dieu_number: "118",
            topic_category: "Biện pháp ngăn chặn"
          }
        ]
      }));
    }
    if (path === "/api/quiz/submit" && method === "POST") {
      const body = JSON.parse(request.postData() ?? "{}");
      const chosen = body.answers?.[0]?.selected_option;
      const ok = chosen === "Đáp án A";
      return route.fulfill(json(200, {
        score: ok ? 1 : 0,
        total: 1,
        saved: true,
        results: [
          {
            question_id: "static-q1",
            is_correct: ok,
            mcq_correct: "Đáp án A",
            dieu_number: "118",
            explanation: "Giải thích mẫu cho bộ đề chuẩn."
          }
        ]
      }));
    }
    // The build runs without mock data (build.sh): the other pages get empty but well-formed answers.
    const benign = {
      "/api/dashboard/keywords-yesterday": { keywords: [] },
      "/api/dashboard/weak-topics": { weak_topics: [] },
      "/api/dashboard/stats": { total_quiz_attempts: 0, average_score: 0, dieu_studied_count: 0 },
      "/api/quiz/sets": { quiz_sets: world.quizSets },
      "/api/quiz/stats": { average_score_percentage: 0, correct_total: 0, questions_total: 0, quiz_sets_attempted: 0, total_quiz_sets: world.quizSets.length }
    };
    return route.fulfill(json(200, benign[path] ?? {}));
  }
  if (world.delay > 0) {
    await new Promise((resolve) => setTimeout(resolve, world.delay));
  }
  if (world.flag === "off" || (world.allowedEmails !== null && !world.allowedEmails.includes(email))) {
    return route.fulfill(notFound());
  }
  if (email === null) {
    return route.fulfill(json(401, { error: { code: "http_error", message: "Not authenticated" } }));
  }
  if (path === "/api/trials") {
    if (method === "HEAD" && world.head) {
      if (await world.head(route)) return;
    }
    if (method === "HEAD") {
      return route.fulfill(world.flag === "head405" ? { status: 405, headers: cors } : { status: 204, headers: cors });
    }
    if (method === "GET") {
      return route.fulfill(json(200, { sessions: [], config: world.config }));
    }
    if (method === "POST" && world.create) {
      return world.create(route, JSON.parse(request.postData() ?? "{}"));
    }
    return route.fulfill(notFound());
  }
  if (path.startsWith(`/api/trials/${FAKE}`) && /\/(notes|record|record\/draft|record\/finalize)$/.test(path) && world.role === "thu_ky") {
    return handleClerk(route, method, path);
  }
  if (path.startsWith(`/api/trials/${FAKE}`)) {
    if (/\/(notes|record\/draft|record\/finalize)$/.test(path)) {
      return fulfillError(route, 409, "trial_not_clerk", { state: world.state });
    }
    if (path.endsWith("/decision") && method === "PUT" && world.decisionPut) {
      return world.decisionPut(route, JSON.parse(request.postData() ?? "{}"));
    }
    if (path.endsWith("/record") && world.role === "chu_toa") {
      return route.fulfill(json(200, { session_id: FAKE, text: chairRecordText(), record: chairRecordDoc(), clerk: null }));
    }
    if (path.endsWith("/record")) {
      const observer = world.role === "nguoi_xem";
      return route.fulfill(json(200, { session_id: FAKE, text: recordText({ observer }), record: recordDoc({ observer }) }));
    }
    if (path.endsWith("/turn") && world.turn) {
      return world.turn(route, JSON.parse(request.postData() ?? "{}"));
    }
    if (method === "GET") {
      return route.fulfill(json(200, detail()));
    }
  }
  return route.fulfill(json(404, { error: { code: "http_error", message: "Trial not found" } }));
}

// --- Chat routes (backend app/api/chat.py): suggestions, the SSE query, the conversation list and
// one conversation, rename and delete. A question is stored as a turn of its conversation, so
// /chat/<id> reads back what was answered. ---
async function handleChat(route, method, path) {
  const chat = world.chat;
  if (path === "/api/chat/suggestions") {
    return route.fulfill(json(200, { suggestions: [{ id: "sug-1", text: "Điều kiện tạm giam là gì?" }, { id: "sug-2", text: "Thời hạn tạm giữ là bao lâu?" }] }));
  }
  if (path === "/api/chat/query" && method === "POST") {
    const body = JSON.parse(route.request().postData() ?? "{}");
    chat.queries.push(body);
    if (chat.queryDelay > 0) {
      await new Promise((resolve) => setTimeout(resolve, chat.queryDelay));
    }
    const id = body.conversation_id ?? chat.nextId;
    const conversation = chat.conversations[id] ?? (chat.conversations[id] = { title: body.question.slice(0, 60), updated_at: NOW(), turns: [] });
    conversation.turns.push({ question: body.question, answer: CHAT_ANSWER, created_at: NOW() });
    conversation.updated_at = NOW();
    // Server order since docs/rule9-stream (pha 2): every legal answer is checked before it is
    // sent, so it arrives as ONE answer_delta after the status lines, and citations follow it.
    return fulfillSse(route,
      sseEvent("status", { message: CHAT_STATUS_RETRIEVING })
      + sseEvent("status", { message: CHAT_STATUS_CROSS_CHECKING })
      + (chat.recheck ? sseEvent("status", { message: CHAT_STATUS_RECHECKING }) : "")
      + sseEvent("answer_delta", { delta: CHAT_ANSWER })
      + sseEvent("citations", { citations: CHAT_CITATIONS, related_articles: [], conversation_id: id, rewritten_question: body.question })
      + sseEvent("suggested_followups", { suggested_followups: [] })
      + sseEvent("done", {}));
  }
  if (path === "/api/chat/conversations" && method === "GET") {
    const conversations = Object.entries(chat.conversations).map(([conversation_id, c]) => ({ conversation_id, title: c.title, updated_at: c.updated_at }));
    return route.fulfill(json(200, { conversations }));
  }
  const match = /^\/api\/chat\/conversations\/([^/]+)$/.exec(path);
  const conversation = match ? chat.conversations[decodeURIComponent(match[1])] : undefined;
  if (match && conversation === undefined) {
    return route.fulfill(json(404, { detail: "Conversation not found" }));
  }
  if (match && method === "GET") {
    return route.fulfill(json(200, { conversation_id: match[1], turns: conversation.turns.map(({ question, answer, created_at }) => ({ question, answer, created_at })) }));
  }
  if (match && method === "DELETE") {
    delete chat.conversations[match[1]];
    return route.fulfill({ status: 204, headers: cors });
  }
  if (match && method === "PATCH") {
    conversation.title = JSON.parse(route.request().postData() ?? "{}").title ?? conversation.title;
    return route.fulfill({ status: 204, headers: cors });
  }
  return route.fulfill(notFound());
}

// --- Clerk routes (contract 3.8-3.10), answered like the backend: same codes, same shapes. ---
const CLERK_LIMITS = { min: 200, max: 4000, hard_max: 6000 };
const NOW = () => new Date().toISOString();
const clean = (text) => text.replace(/\r\n/g, "\n").replace(/\*\*|__|`/g, "").replace(/\n{3,}/g, "\n\n").trim();
const KNOWN_AMOUNTS = ["15.000.000 đồng", "12.000.000 đồng", "2.000.000 đồng"];

// The "Lưu ý" of one section: a subset of the real checks, enough to exercise the screen.
function clerkNotices() {
  const notices = [];
  for (const [key, n] of [["iv2", 2], ["iv3", 3]]) {
    const text = world.clerk[key];
    const add = (code, message) => notices.push({ section: key, code, message });
    if (text.trim().length === 0) {
      add("empty", `Mục ${n} chưa có nội dung.`);
      continue;
    }
    if (text.trim().length < CLERK_LIMITS.min) add("too_short", `Mục ${n} ngắn hơn ${CLERK_LIMITS.min} ký tự.`);
    if (text.trim().length > CLERK_LIMITS.max) add("too_long", `Mục ${n} dài hơn ${CLERK_LIMITS.max.toLocaleString("vi-VN")} ký tự.`);
    for (const match of text.matchAll(/\d{1,3}(?:\.\d{3})+ đồng/g)) {
      if (!KNOWN_AMOUNTS.includes(match[0])) add("unknown_amount", `Mục ${n} nêu ${match[0]}; con số này không xuất hiện trong lời nói của mục này.`);
    }
    for (const match of text.matchAll(/\p{Lu}\p{Ll}+ \p{Lu}\.(?=\s|$|[,;])/gu)) {
      add("unknown_name", `Mục ${n} có tên "${match[0]}"; tên này không có trong phiên tòa.`);
    }
  }
  return notices;
}

const clerkDraft = () => ({
  iv2: world.clerk.iv2, iv3: world.clerk.iv3, updated_at: world.clerk.draftUpdatedAt, finalized: world.clerk.finalized,
  finalized_at: world.clerk.finalizedAt, notices: clerkNotices(), limits: CLERK_LIMITS
});
const clerkRecord = () => {
  const parts = { iv2: world.clerk.iv2, iv3: world.clerk.iv3, finalized: world.clerk.finalized };
  return { session_id: FAKE, text: clerkRecordText(parts), record: clerkRecordDoc(parts), clerk: clerkDraft() };
};

async function handleClerk(route, method, path) {
  const body = method === "PUT" ? JSON.parse(route.request().postData() ?? "{}") : null;
  world.clerkBodies.push({ method, path: path.slice(`/api/trials/${FAKE}`.length), body });
  const conflict = (code) => fulfillError(route, 409, code, { state: world.state });
  const extra = (allowed) => body !== null && Object.keys(body).some((key) => !allowed.includes(key));
  if (path.endsWith("/notes")) {
    if (method === "PUT" && world.notesPut) {
      const answered = await world.notesPut(route, body);
      if (answered !== false) return answered;
    }
    if (method === "GET") {
      return route.fulfill(json(200, { notes: world.clerk.notes, updated_at: world.clerk.notesUpdatedAt, max_chars: 20000 }));
    }
    if (world.state.status === "abandoned") return conflict("trial_not_active");
    if (extra(["text"]) || typeof body.text !== "string" || body.text.length > 20000) {
      return route.fulfill(json(422, { error: { code: "validation_error", message: "m" } }));
    }
    world.clerk.notes = body.text.replace(/\r\n/g, "\n");
    world.clerk.notesUpdatedAt = NOW();
    return route.fulfill(json(200, { notes: world.clerk.notes, updated_at: world.clerk.notesUpdatedAt, max_chars: 20000 }));
  }
  if (world.state.status !== "completed") return conflict("trial_not_completed");
  if (path.endsWith("/record/draft")) {
    if (world.draftPut) {
      const answered = await world.draftPut(route, body);
      if (answered !== false) return answered;
    }
    if (world.clerk.finalized) return conflict("trial_record_finalized");
    if (extra(["iv2", "iv3"]) || ["iv2", "iv3"].some((key) => typeof body[key] === "string" && body[key].length > CLERK_LIMITS.hard_max)) {
      return route.fulfill(json(422, { error: { code: "validation_error", message: "m" } }));
    }
    for (const key of ["iv2", "iv3"]) {
      if (typeof body[key] === "string") world.clerk[key] = clean(body[key]);
    }
    world.clerk.draftUpdatedAt = NOW();
    return route.fulfill(json(200, clerkDraft()));
  }
  if (path.endsWith("/record/finalize")) {
    if (world.finalize) {
      const answered = await world.finalize(route);
      if (answered !== false) return answered;
    }
    if (!world.clerk.finalized) {
      if (!world.clerk.iv2.trim() || !world.clerk.iv3.trim()) return conflict("trial_record_section_empty");
      world.clerk.finalized = true;
      world.clerk.finalizedAt = NOW();
    }
    return route.fulfill(json(200, clerkRecord()));
  }
  return route.fulfill(json(200, clerkRecord()));
}

// One browser context with the fake session, the mocked origins and console capture.
// Supabase Auth endpoints the app calls: password sign-in (any password; the session is the fake one
// for that email), sign-out, and anything else answered with an empty object.
async function handleSupabase(route) {
  const request = route.request();
  const url = new URL(request.url());
  const headers = { "access-control-allow-origin": BASE, "access-control-allow-headers": "*", "access-control-allow-methods": "*" };
  if (request.method() === "OPTIONS") {
    return route.fulfill({ status: 204, headers });
  }
  if (url.pathname === "/auth/v1/token" && url.searchParams.get("grant_type") === "password") {
    const { email } = JSON.parse(request.postData() ?? "{}");
    return route.fulfill({ status: 200, headers: { ...headers, "content-type": "application/json" }, body: JSON.stringify(fakeSession(email)) });
  }
  if (url.pathname === "/auth/v1/user") {
    const email = emailFromAuthorization(request.headers().authorization);
    if (!email) return route.fulfill({ status: 401, headers: { ...headers, "content-type": "application/json" }, body: JSON.stringify({ error: "unauthorized" }) });
    return route.fulfill({ status: 200, headers: { ...headers, "content-type": "application/json" }, body: JSON.stringify(fakeSession(email).user) });
  }
  if (url.pathname === "/auth/v1/logout") {
    return route.fulfill({ status: 204, headers });
  }
  return route.fulfill({ status: 200, headers: { ...headers, "content-type": "application/json" }, body: "{}" });
}

// signedInAs: the email whose session is in storage when the app loads, or null to start signed out.
export async function newPage(browser, { viewport = { width: 1440, height: 900 }, consoleBucket, signedInAs = DEFAULT_EMAIL, ...options } = {}) {
  const context = await browser.newContext({ viewport, serviceWorkers: "block", ...options });
  if (signedInAs !== null) {
    await context.addInitScript(({ key, session }) => {
      try {
        // Only before the app's first load: a later sign-out must stay signed out.
        if (!window.sessionStorage.getItem("e2e-seeded")) {
          window.localStorage.setItem(key, JSON.stringify(session));
          window.sessionStorage.setItem("e2e-seeded", "1");
        }
      } catch {
        // storage blocked: the app redirects to /login and the check fails visibly
      }
    }, { key: STORAGE_KEY, session: fakeSession(signedInAs) });
  }
  // Page activity for settled(): fetches in flight and the time of the last fetch start/end or DOM
  // change. Installed first, so installStreamingTurn's fetch wrapper sits on top of it.
  await context.addInitScript(() => {
    const activity = { inflight: 0, last: performance.now() };
    window.__e2eActivity = activity;
    const touch = () => { activity.last = performance.now(); };
    const original = window.fetch;
    window.fetch = (...args) => {
      activity.inflight++;
      touch();
      return original(...args).finally(() => {
        activity.inflight--;
        touch();
      });
    };
    new MutationObserver(touch).observe(document, { subtree: true, childList: true, attributes: true, characterData: true });
  });
  await context.route(`${API_ORIGIN}/**`, handleApi);
  await context.route(`${SUPABASE_ORIGIN}/**`, handleSupabase);
  const page = await context.newPage();
  if (consoleBucket) {
    page.on("console", (message) => consoleBucket.push(message.text()));
    page.on("pageerror", (error) => consoleBucket.push(`${String(error)} @ ${page.url()} ${error.stack?.split("\n").slice(0, 3).join(" | ") ?? ""}`));
  }
  return { context, page };
}

// Replaces fetch for POST .../turn with a stream played from window.__e2eTurn (a list of
// { delay, event, data } steps, then the stream closes). Lets a check observe the screen while a
// long AI turn is still running, which route.fulfill (whole body at once) cannot. The request body
// is kept in window.__e2eTurnBodies.
export async function installStreamingTurn(context) {
  await context.addInitScript(() => {
    const original = window.fetch;
    window.__e2eTurnBodies = [];
    window.fetch = async (input, init) => {
      const url = input instanceof Request ? input.url : String(input);
      if (!url.endsWith("/turn") || !Array.isArray(window.__e2eTurn)) {
        return original(input, init);
      }
      window.__e2eTurnBodies.push(JSON.parse(init?.body ?? "{}"));
      const script = window.__e2eTurn;
      const encoder = new TextEncoder();
      const body = new ReadableStream({
        async start(controller) {
          for (const step of script) {
            await new Promise((resolve) => setTimeout(resolve, step.delay ?? 0));
            if (step.event) {
              controller.enqueue(encoder.encode(`event: ${step.event}\ndata: ${JSON.stringify(step.data ?? {})}\n\n`));
            }
          }
          controller.close();
        }
      });
      return new Response(body, { status: 200, headers: { "content-type": "text/event-stream" } });
    };
  });
}

export async function openHearing(page, state, role = world.role) {
  world.state = state;
  world.role = role;
  await page.goto(`${BASE}/trial/${FAKE}`);
  await page.getByTestId("trial-composer-dock").waitFor({ timeout: 20000 });
  await settled(page);
}

// Waits until the page is quiet: no fetch in flight, no "trial-status" line, and neither a fetch nor
// a DOM change for `quietMs`. A click that starts a request changes the DOM at once (busy state), so
// the quiet period cannot pass before the request starts. Resolves false after `timeout`.
export function settled(page, { quietMs = 150, timeout = 10000 } = {}) {
  return page.waitForFunction((quiet) => {
    const activity = window.__e2eActivity;
    return activity !== undefined && activity.inflight === 0 && document.querySelector('[data-testid="trial-status"]') === null
      && performance.now() - activity.last >= quiet;
  }, quietMs, { timeout, polling: 50 }).then(() => true, () => false);
}

export const scrollInfo = (page) => page.evaluate(() => {
  const dock = document.querySelector('[data-testid="trial-composer-dock"]');
  let container = dock.parentElement;
  while (container && !/(auto|scroll)/.test(getComputedStyle(container).overflowY)) container = container.parentElement;
  const items = document.querySelectorAll("[data-seq]");
  const last = items[items.length - 1].getBoundingClientRect();
  const dockBox = dock.getBoundingClientRect();
  return {
    top: container.scrollTop,
    distance: container.scrollHeight - container.scrollTop - container.clientHeight,
    latestVisible: last.bottom <= dockBox.top + 1 && last.bottom > 120,
    dockH: Math.round(dockBox.height)
  };
});

export const noPageOverflow = (page) => page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth);

// Signs in through the real login form (fake Supabase answers) and waits for the expected destination.
export async function signIn(page, email, expectedUrl = "**/dashboard") {
  await page.fill('input[type="email"]', email);
  await page.fill('input[type="password"]', "e2e-placeholder-password");
  await page.click('button[type="submit"]');
  await page.waitForURL(expectedUrl, { timeout: 20000 });
}

// Signs out with the top bar button (client-side, no reload) and waits for the login page.
export async function signOut(page) {
  await page.locator('button[title="Đăng xuất"]').click();
  await page.waitForURL("**/login", { timeout: 20000 });
}
