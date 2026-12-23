import {
  deleteMockConversation,
  gradeMockQuiz,
  MOCK_CHAT_SUGGESTIONS,
  MOCK_CONVERSATIONS,
  MOCK_DASHBOARD_STATS,
  MOCK_KEYWORDS_YESTERDAY,
  MOCK_QUIZ_QUESTIONS,
  MOCK_QUIZ_SETS,
  MOCK_WEAK_TOPICS,
  renameMockConversation,
  resolveMockChatAnswer,
  resolveMockConversationDetail,
  withMockDelay
} from "@/lib/mockData";
import type {
  ChatStreamAnswerDeltaEvent,
  ChatStreamCitationsEvent,
  ChatStreamErrorEvent,
  ChatStreamGradingEvent,
  ChatStreamStatusEvent,
  ChatStreamSuggestedFollowupsEvent,
  ChatSuggestion,
  ConversationDetailResponse,
  ConversationListResponse,
  ConversationSummary,
  DashboardStats,
  KeywordYesterday,
  LegalArticle,
  Note,
  NoteAiHistory,
  NoteAnalysis,
  NoteCheckResponse,
  NoteListResponse,
  NotePatchRequest,
  NoteQuizDetail,
  NoteQuizListResponse,
  NoteQuizSubmitResponse,
  NoteQuizSummary,
  NotesConfig,
  NoteSort,
  NoteUpsertRequest,
  QuizAnswer,
  QuizGenerateResponse,
  QuizQuestion,
  QuizSetSummary,
  QuizSetSummaryV2,
  QuizStatsV2,
  QuizSubmitRequest,
  QuizSubmitResponse,
  TrialClerkDraft,
  TrialCreateRequest,
  TrialDecisionDraft,
  TrialDetail,
  TrialListResponse,
  TrialNotes,
  TrialRecord,
  TrialState,
  TrialUtterance,
  WeakTopic
} from "@/lib/types";
import { ApiError } from "@/lib/apiError";
import { createNotesFeaturesCache, type NotesConfigProbeOutcome } from "@/lib/noteCheck";
import { createTrialFeatureCache, type TrialFeatureStatus, type TrialFeatureUser } from "@/lib/trialFeatureCache";
import { parseTrialErrorBody, type ParsedTrialError } from "@/lib/trialRules";
import { getSupabaseClient } from "@/lib/supabaseClient";

const DEFAULT_API_BASE_URL = "http://localhost:8000";

// Defined in its own module so code outside this file (the landing page's public lookup) can throw
// it without importing the Supabase client; re-exported here for every existing import.
export { ApiError };

function getApiBaseUrl(): string {
  return process.env.NEXT_PUBLIC_API_BASE_URL ?? DEFAULT_API_BASE_URL;
}

// Central switch: flip NEXT_PUBLIC_USE_MOCK_DATA to "false" once Phase 3-7 ship real data.
// No component should read this env var directly - every data access goes through this file.
function isMockDataEnabled(): boolean {
  return process.env.NEXT_PUBLIC_USE_MOCK_DATA !== "false";
}

// Every real (non-mock) route requires a Supabase JWT (see backend require_supabase_user) -
// attach it here once so individual api.ts functions don't each have to remember to.
async function getAuthHeader(): Promise<Record<string, string>> {
  const { data } = await getSupabaseClient().auth.getSession();
  const token = data.session?.access_token;
  return token ? { Authorization: `Bearer ${token}` } : {};
}

export async function apiFetch<TResponse>(path: string, init: RequestInit = {}): Promise<TResponse> {
  const authHeader = await getAuthHeader();
  const response = await fetch(`${getApiBaseUrl()}${path}`, {
    ...init,
    headers: {
      "Content-Type": "application/json",
      ...authHeader,
      ...init.headers
    }
  });

  if (!response.ok) {
    const errorMessage = await response.text();
    throw new ApiError(response.status, errorMessage || `Request failed with status ${response.status}`);
  }

  // DELETE/PATCH conversation routes return 204 No Content - response.json() would throw on the
  // empty body, so short-circuit instead of parsing.
  if (response.status === 204) {
    return undefined as TResponse;
  }

  return (await response.json()) as TResponse;
}

export async function getChatSuggestions(): Promise<ChatSuggestion[]> {
  if (isMockDataEnabled()) {
    return withMockDelay(MOCK_CHAT_SUGGESTIONS);
  }

  const { suggestions } = await apiFetch<{ suggestions: ChatSuggestion[] }>("/api/chat/suggestions");
  return suggestions;
}

export interface ChatStreamHandlers {
  onCitations: (event: ChatStreamCitationsEvent) => void;
  onDelta: (event: ChatStreamAnswerDeltaEvent) => void;
  onSuggestedFollowups: (event: ChatStreamSuggestedFollowupsEvent) => void;
  // Only fires for intent=answer_evaluation turns ("Sinh tình huống minh họa" Lượt 2) - see
  // ChatStreamGradingEvent.
  onGradingResult: (event: ChatStreamGradingEvent) => void;
  // Progress text for the buffered path. Optional so existing callers keep compiling and so a
  // caller that does not care can simply omit it.
  onStatus?: (event: ChatStreamStatusEvent) => void;
  // Server-side failure reported inside the stream (the response is already 200 by then, so it
  // cannot arrive as an HTTP error). Optional for the same reason as onStatus.
  onError?: (event: ChatStreamErrorEvent) => void;
}

// Splits one complete "event: <name>\ndata: <json>" block (already split on the blank-line
// separator by the caller) into its name and parsed data, or null for a block without both.
function parseSseBlock(block: string): { eventName: string; data: unknown } | null {
  let eventName: string | null = null;
  let dataLine: string | null = null;

  for (const line of block.split("\n")) {
    if (line.startsWith("event:")) {
      eventName = line.slice("event:".length).trim();
    } else if (line.startsWith("data:")) {
      dataLine = line.slice("data:".length).trim();
    }
  }

  if (eventName === null || dataLine === null || dataLine.length === 0) {
    return null;
  }
  return { eventName, data: JSON.parse(dataLine) as unknown };
}

// Dispatches one block to the matching chat handler. Unknown/malformed blocks (e.g. a stray
// "done" event, which carries no data the UI needs) are ignored rather than thrown - a single
// unrecognized event must never abort an otherwise-successful stream.
function dispatchSseBlock(block: string, handlers: ChatStreamHandlers): void {
  const parsed = parseSseBlock(block);
  if (parsed === null) {
    return;
  }

  const { eventName, data } = parsed;
  if (eventName === "citations") {
    handlers.onCitations(data as ChatStreamCitationsEvent);
  } else if (eventName === "answer_delta") {
    handlers.onDelta(data as ChatStreamAnswerDeltaEvent);
  } else if (eventName === "suggested_followups") {
    handlers.onSuggestedFollowups(data as ChatStreamSuggestedFollowupsEvent);
  } else if (eventName === "grading_result") {
    handlers.onGradingResult(data as ChatStreamGradingEvent);
  } else if (eventName === "status") {
    handlers.onStatus?.(data as ChatStreamStatusEvent);
  } else if (eventName === "error") {
    handlers.onError?.(data as ChatStreamErrorEvent);
  }
}

// Reads a 2xx SSE body block by block. Shared by every streaming route (chat, notes, trials).
async function readSseBlocks(
  body: ReadableStream<Uint8Array>,
  onBlock: (block: string) => void,
  signal?: AbortSignal
): Promise<void> {
  const reader = body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";

  try {
    for (;;) {
      if (signal?.aborted) {
        await reader.cancel().catch(() => {});
        return;
      }
      const { done, value } = await reader.read();
      if (done || signal?.aborted) {
        break;
      }

      buffer += decoder.decode(value, { stream: true });

      let separatorIndex = buffer.indexOf("\n\n");
      while (separatorIndex !== -1) {
        if (signal?.aborted) {
          return;
        }
        onBlock(buffer.slice(0, separatorIndex));
        buffer = buffer.slice(separatorIndex + 2);
        separatorIndex = buffer.indexOf("\n\n");
      }
    }
  } finally {
    reader.releaseLock();
  }
}

// Shared by sendChatQuery and askAboutPassage - both routes speak the same SSE event format. Throws
// ApiError for a non-2xx response (auth, rate limit, validation), which arrives before the stream
// starts; failures after that arrive as an `error` event instead.
async function readSseStream(response: Response, handlers: ChatStreamHandlers, signal?: AbortSignal): Promise<void> {
  if (!response.ok || response.body === null) {
    const errorMessage = await response.text();
    throw new ApiError(response.status, errorMessage || `Request failed with status ${response.status}`);
  }

  await readSseBlocks(response.body, (block) => dispatchSseBlock(block, handlers), signal);
}

export async function sendChatQuery(
  question: string,
  conversationId: string | null,
  handlers: ChatStreamHandlers,
  signal?: AbortSignal
): Promise<void> {
  if (isMockDataEnabled()) {
    if (signal?.aborted) {
      return;
    }
    const mock = await withMockDelay(resolveMockChatAnswer(question));
    if (signal?.aborted) {
      return;
    }
    handlers.onCitations({
      citations: mock.citations,
      related_articles: [],
      conversation_id: conversationId ?? "mock-conversation",
      rewritten_question: question
    });
    handlers.onDelta({ delta: mock.answer });
    handlers.onSuggestedFollowups({ suggested_followups: [] });
    return;
  }

  const authHeader = await getAuthHeader();
  if (signal?.aborted) {
    return;
  }
  const response = await fetch(`${getApiBaseUrl()}/api/chat/query`, {
    method: "POST",
    headers: { "Content-Type": "application/json", ...authHeader },
    body: JSON.stringify(conversationId ? { question, conversation_id: conversationId } : { question }),
    signal
  });

  await readSseStream(response, handlers, signal);
}

export async function getConversations(): Promise<ConversationSummary[]> {
  if (isMockDataEnabled()) {
    return withMockDelay(MOCK_CONVERSATIONS);
  }

  const { conversations } = await apiFetch<ConversationListResponse>("/api/chat/conversations");
  return conversations;
}

export async function getConversationDetail(conversationId: string): Promise<ConversationDetailResponse> {
  if (isMockDataEnabled()) {
    return withMockDelay(resolveMockConversationDetail(conversationId));
  }

  return apiFetch<ConversationDetailResponse>(`/api/chat/conversations/${conversationId}`);
}

// Feature nhỏ - xóa hội thoại (see requirements.md "Xóa/đổi tên hội thoại + Sao chép câu trả
// lời"). Backend returns 204 No Content on success, 404 if the id doesn't exist or belongs to
// another user (same ownership-hides-behind-404 pattern as GET detail).
export async function deleteConversation(conversationId: string): Promise<void> {
  if (isMockDataEnabled()) {
    deleteMockConversation(conversationId);
    await withMockDelay(undefined);
    return;
  }

  await apiFetch<void>(`/api/chat/conversations/${conversationId}`, { method: "DELETE" });
}

// Feature nhỏ - đổi tên hội thoại. An empty/whitespace-only title tells the backend to clear the
// custom title (falls back to the auto-generated one from the first question) - the caller
// should re-fetch getConversations() afterward to pick up whichever title the server resolved,
// rather than guessing the fallback client-side.
export async function renameConversation(conversationId: string, title: string): Promise<void> {
  if (isMockDataEnabled()) {
    renameMockConversation(conversationId, title);
    await withMockDelay(undefined);
    return;
  }

  await apiFetch<void>(`/api/chat/conversations/${conversationId}`, {
    method: "PATCH",
    body: JSON.stringify({ title })
  });
}

// GET /api/legal/articles/{dieu_number} - the citation-pill "read full article" feature (see
// requirements.md "Feature nhỏ - Xem toàn văn Điều luật từ citation pill"). law_version is
// required, not optional: several documents in the corpus reuse the same dieu_number
// (BLTTHS/BLHS/Nghi dinh 250/2 Thong tu lien tich), so it's the only thing that disambiguates
// which article a given citation pill is actually pointing at.
export async function getLegalArticle(dieuNumber: string, lawVersion: string): Promise<LegalArticle> {
  const query = new URLSearchParams({ law_version: lawVersion });
  return apiFetch<LegalArticle>(`/api/legal/articles/${encodeURIComponent(dieuNumber)}?${query.toString()}`);
}

export async function getQuizSets(): Promise<QuizSetSummary[]> {
  if (isMockDataEnabled()) {
    return withMockDelay(MOCK_QUIZ_SETS);
  }

  const { quiz_sets: quizSets } = await apiFetch<{ quiz_sets: QuizSetSummary[] }>("/api/quiz/sets");
  return quizSets;
}

export async function getQuiz(quizSet: number): Promise<QuizGenerateResponse> {
  if (isMockDataEnabled()) {
    return withMockDelay({ questions: MOCK_QUIZ_QUESTIONS });
  }

  return apiFetch<QuizGenerateResponse>("/api/quiz/generate", {
    method: "POST",
    body: JSON.stringify({ quiz_set: quizSet })
  });
}

export async function submitQuiz(request: QuizSubmitRequest): Promise<QuizSubmitResponse> {
  if (isMockDataEnabled()) {
    return withMockDelay(gradeMockQuiz(request.answers));
  }

  return apiFetch<QuizSubmitResponse>("/api/quiz/submit", {
    method: "POST",
    body: JSON.stringify(request)
  });
}

export async function getKeywordsYesterday(): Promise<KeywordYesterday[]> {
  if (isMockDataEnabled()) {
    return withMockDelay(MOCK_KEYWORDS_YESTERDAY);
  }

  const { keywords } = await apiFetch<{ keywords: KeywordYesterday[] }>("/api/dashboard/keywords-yesterday");
  return keywords;
}

export async function getWeakTopics(): Promise<WeakTopic[]> {
  if (isMockDataEnabled()) {
    return withMockDelay(MOCK_WEAK_TOPICS);
  }

  const { weak_topics: weakTopics } = await apiFetch<{ weak_topics: WeakTopic[] }>("/api/dashboard/weak-topics");
  return weakTopics;
}

export async function getDashboardStats(): Promise<DashboardStats> {
  if (isMockDataEnabled()) {
    return withMockDelay(MOCK_DASHBOARD_STATS);
  }

  return apiFetch<DashboardStats>("/api/dashboard/stats");
}

// ============================================================================
// Trắc nghiệm v2 (requirements.md "Phase 5a/5b v2" Buoc B). Không đi qua
// NEXT_PUBLIC_USE_MOCK_DATA - luôn gọi backend thật.
// ============================================================================

export async function getQuizSetsV2(): Promise<QuizSetSummaryV2[]> {
  const { quiz_sets: quizSets } = await apiFetch<{ quiz_sets: QuizSetSummaryV2[] }>("/api/quiz/sets");
  return quizSets;
}

export async function getQuizStatsV2(): Promise<QuizStatsV2> {
  return apiFetch<QuizStatsV2>("/api/quiz/stats");
}

export async function getQuizV2(quizSetId: number): Promise<QuizQuestion[]> {
  const { questions } = await apiFetch<QuizGenerateResponse>("/api/quiz/generate", {
    method: "POST",
    body: JSON.stringify({ quiz_set: quizSetId })
  });
  return questions;
}

export async function submitQuizV2(quizSetId: number, answers: QuizSubmitRequest["answers"]): Promise<QuizSubmitResponse> {
  return apiFetch<QuizSubmitResponse>("/api/quiz/submit", {
    method: "POST",
    body: JSON.stringify({ quiz_set: quizSetId, answers })
  });
}

// ============================================================================
// Vở ghi cá nhân: CRUD plus Giai đoạn 2 "Hỏi AI trên đoạn được chọn" (askAboutPassage). Notes are
// never read by Chat. Always hits the real backend (no NEXT_PUBLIC_USE_MOCK_DATA branch, same as
// the V2 quiz routes above).
// ============================================================================

export interface NotesQuery {
  // v2 (docs/vo-ghi/API-CONTRACT.md 3). A pre-v2 backend ignores these and returns every note.
  q?: string;
  chapter?: string;
  sort?: NoteSort;
  limit?: number;
  offset?: number;
}

export async function getNotes(query: NotesQuery = {}): Promise<NoteListResponse> {
  const params = new URLSearchParams();
  if (query.q) params.set("q", query.q);
  if (query.chapter) params.set("chapter", query.chapter);
  if (query.sort) params.set("sort", query.sort);
  if (query.limit !== undefined) params.set("limit", String(query.limit));
  if (query.offset) params.set("offset", String(query.offset));
  const search = params.toString();
  return apiFetch<NoteListResponse>(`/api/notes${search ? `?${search}` : ""}`);
}

export async function getNote(noteId: string): Promise<Note> {
  return apiFetch<Note>(`/api/notes/${encodeURIComponent(noteId)}`);
}

// Chương list, feature flags and limits. Rejects on a pre-v2 backend (no such route); the page then
// falls back to the v1 behaviour. Also feeds the shared per-user notes feature cache (note_quiz +
// note_check) so navigating between /notes and /quiz does not re-probe unnecessarily.
export async function getNotesConfig(): Promise<NotesConfig> {
  listenToAuthChanges();
  const user = await currentTrialUser();
  try {
    const config = await apiFetch<NotesConfig>("/api/notes/config");
    notesFeatures.rememberConfig(config, user?.id ?? null);
    return config;
  } catch (error) {
    if (error instanceof ApiError && (error.status === 404 || error.status === 405)) {
      notesFeatures.rememberLegacy(user?.id ?? null);
    }
    throw error;
  }
}

// B7: Contradiction check against cited BLTTHS/BLHS articles (docs/vo-ghi/API-CONTRACT.md 11).
// GET reads cached status (0 LLM, no quota deduction); POST runs the check when the student clicks.
export async function getNoteCheck(noteId: string): Promise<NoteCheckResponse> {
  return apiFetch<NoteCheckResponse>(`/api/notes/${encodeURIComponent(noteId)}/check`);
}

export async function runNoteCheck(noteId: string): Promise<NoteCheckResponse> {
  return apiFetch<NoteCheckResponse>(`/api/notes/${encodeURIComponent(noteId)}/check`, {
    method: "POST"
  });
}

// B8-1: Practice quizzes generated from study notes (docs/vo-ghi/API-CONTRACT.md 10).
export async function getAllNoteQuizzes(limit = 50): Promise<NoteQuizSummary[]> {
  const { quizzes } = await apiFetch<NoteQuizListResponse>(`/api/notes/quizzes?limit=${encodeURIComponent(String(limit))}`);
  return quizzes;
}

export async function getNoteQuizzes(noteId: string, limit = 50): Promise<NoteQuizSummary[]> {
  const { quizzes } = await apiFetch<NoteQuizListResponse>(
    `/api/notes/${encodeURIComponent(noteId)}/quizzes?limit=${encodeURIComponent(String(limit))}`
  );
  return quizzes;
}

export async function createNoteQuiz(noteId: string): Promise<NoteQuizDetail> {
  return apiFetch<NoteQuizDetail>(`/api/notes/${encodeURIComponent(noteId)}/quizzes`, {
    method: "POST"
  });
}

export async function getNoteQuiz(noteId: string, quizId: string): Promise<NoteQuizDetail> {
  return apiFetch<NoteQuizDetail>(
    `/api/notes/${encodeURIComponent(noteId)}/quizzes/${encodeURIComponent(quizId)}`
  );
}

export async function submitNoteQuiz(
  noteId: string,
  quizId: string,
  answers: QuizAnswer[]
): Promise<NoteQuizSubmitResponse> {
  return apiFetch<NoteQuizSubmitResponse>(
    `/api/notes/${encodeURIComponent(noteId)}/quizzes/${encodeURIComponent(quizId)}/submit`,
    {
      method: "POST",
      body: JSON.stringify({ answers })
    }
  );
}

export async function deleteNoteQuiz(noteId: string, quizId: string): Promise<void> {
  await apiFetch<void>(
    `/api/notes/${encodeURIComponent(noteId)}/quizzes/${encodeURIComponent(quizId)}`,
    { method: "DELETE" }
  );
}

// cited_articles + suggested_chapter for unsaved editor text. Stores nothing, calls no LLM.
export async function analyzeNote(title: string | null, content: string): Promise<NoteAnalysis> {
  return apiFetch<NoteAnalysis>("/api/notes/analyze", { method: "POST", body: JSON.stringify({ title, content }) });
}

export async function getNoteAiHistory(noteId: string): Promise<NoteAiHistory> {
  return apiFetch<NoteAiHistory>(`/api/notes/${encodeURIComponent(noteId)}/ai-history?limit=50`);
}

export async function deleteNoteAiHistoryItem(noteId: string, itemId: string): Promise<void> {
  await apiFetch<void>(`/api/notes/${encodeURIComponent(noteId)}/ai-history/${encodeURIComponent(itemId)}`, { method: "DELETE" });
}

// The `error.code` of an ApiError whose body is the app's error envelope, or null.
export function apiErrorCode(error: unknown): string | null {
  if (!(error instanceof ApiError)) {
    return null;
  }
  try {
    const parsed = JSON.parse(error.message) as { error?: { code?: unknown } };
    return typeof parsed.error?.code === "string" ? parsed.error.code : null;
  } catch {
    return null;
  }
}

export async function createNote(request: NoteUpsertRequest): Promise<Note> {
  return apiFetch<Note>("/api/notes", { method: "POST", body: JSON.stringify(request) });
}

export async function updateNote(noteId: string, request: NoteUpsertRequest): Promise<Note> {
  return apiFetch<Note>(`/api/notes/${encodeURIComponent(noteId)}`, { method: "PUT", body: JSON.stringify(request) });
}

export async function patchNote(noteId: string, request: NotePatchRequest): Promise<Note> {
  return apiFetch<Note>(`/api/notes/${encodeURIComponent(noteId)}`, { method: "PATCH", body: JSON.stringify(request) });
}

export async function deleteNote(noteId: string): Promise<void> {
  await apiFetch<void>(`/api/notes/${noteId}`, { method: "DELETE" });
}

// Same limit as the backend's NotesAskRequest.passage (backend/app/models/notes.py). Both count
// UTF-16 units / code points the same way for Vietnamese text, which is all in the BMP.
export const PASSAGE_MAX_CHARS = 3000;
export const NOTES_QUESTION_MAX_CHARS = 2000;

export type NotesAskHandlers = Pick<ChatStreamHandlers, "onCitations" | "onDelta" | "onStatus" | "onError">;

// POST /api/notes/ask - SSE in the same format as /api/chat/query: status -> answer_delta (one,
// the answer is checked before it is sent) -> citations -> done, or an `error` event. The passage
// is sent to the model and discarded server-side; it is never stored.
export interface NotesAskOptions {
  // v2: the note asked about; with it the answer is saved to that note's AI history.
  noteId?: string | null;
  // "note" = check the whole saved note (needs noteId, sends no passage).
  scope?: "selection" | "note";
}

export async function askAboutPassage(
  passage: string,
  question: string,
  conversationId: string | null,
  handlers: NotesAskHandlers,
  options: NotesAskOptions = {}
): Promise<void> {
  const authHeader = await getAuthHeader();
  const scope = options.scope ?? "selection";
  const body: Record<string, unknown> = { question };
  if (scope === "note") {
    body.scope = "note";
  } else {
    body.passage = passage;
  }
  if (options.noteId) {
    body.note_id = options.noteId;
  }
  if (conversationId) {
    body.conversation_id = conversationId;
  }
  const response = await fetch(`${getApiBaseUrl()}/api/notes/ask`, {
    method: "POST",
    headers: { "Content-Type": "application/json", ...authHeader },
    body: JSON.stringify(body)
  });

  await readSseStream(response, { ...handlers, onSuggestedFollowups: () => {}, onGradingResult: () => {} });
}

// ============================================================================
// Phiên tòa giả định (docs/phien-toa-gia-dinh/API-CONTRACT.md). Always the real backend. Nothing
// returned here may be written to storage or logs - callers keep it in component state only.
// ============================================================================

// Carries the parsed error envelope: `code` (trial_*, rate_limit_exceeded...), the server `state`
// on a 409, and `featureDisabled` for the TRIAL_ENABLED=false 404.
export class TrialApiError extends ApiError {
  public readonly code: string | null;
  public readonly featureDisabled: boolean;
  public readonly state: TrialState | null;
  public readonly missingItems: string[];
  public readonly serverMessage: string | null;

  public constructor(parsed: ParsedTrialError) {
    super(parsed.status, parsed.code ?? `HTTP ${parsed.status}`);
    this.name = "TrialApiError";
    this.code = parsed.code;
    this.featureDisabled = parsed.featureDisabled;
    this.state = parsed.state;
    this.missingItems = parsed.missingItems;
    this.serverMessage = parsed.serverMessage;
  }
}

// The signed-in user's id and access token, or null when signed out.
async function currentTrialUser(): Promise<TrialFeatureUser | null> {
  const { data } = await getSupabaseClient().auth.getSession();
  const session = data.session;
  return session ? { id: session.user.id, token: session.access_token } : null;
}

// Every trial request also tells the feature cache what it learned about the user who made it:
// any 2xx means the feature is on for them, the flag-style 404 that it is off.
async function trialRequest(path: string, init: RequestInit = {}): Promise<Response> {
  const user = await currentTrialUser();
  const response = await fetch(`${getApiBaseUrl()}/api/trials${path}`, {
    ...init,
    headers: { "Content-Type": "application/json", ...(user ? { Authorization: `Bearer ${user.token}` } : {}), ...init.headers }
  });
  if (!response.ok) {
    const error = new TrialApiError(parseTrialErrorBody(response.status, await response.text()));
    if (error.featureDisabled) {
      trialFeature.remember("disabled", user?.id ?? null);
    }
    throw error;
  }
  trialFeature.remember("enabled", user?.id ?? null);
  return response;
}

// --- Feature probe ---------------------------------------------------------------------------------
// The flag lives only in the backend. HEAD /api/trials (contract 3.0) answers 204 when the feature
// is on for the caller, 404 when it is off for them (TRIAL_ENABLED off, or not in
// TRIAL_ALLOWED_EMAILS), 401 without a valid token while open to everyone; unlike GET it runs no
// cleanup and no limit counting. The answer is kept per signed-in user (lib/trialFeatureCache.ts).
export type { TrialFeatureStatus };

const trialFeature = createTrialFeatureCache({ currentUser: currentTrialUser, probe: headTrialFeature });
// Shared per-user cache for features.note_quiz (B8-1) and features.note_check (B7) from a single
// GET /api/notes/config per user_id so switching accounts without reload never leaks flag state
// and probing both flags never fires duplicate /api/notes/config requests.
const notesFeatures = createNotesFeaturesCache({ currentUser: currentTrialUser, fetchConfig: probeNotesConfig });
let listeningToAuth = false;

// Sign-in, sign-out and account switches happen without a page reload: drop the previous user's
// answer at once (the menu hides) and probe again for the new user.
function listenToAuthChanges(): void {
  if (listeningToAuth || typeof window === "undefined") {
    return;
  }
  listeningToAuth = true;
  getSupabaseClient().auth.onAuthStateChange((_event, session) => {
    const userId = session?.user.id ?? null;
    if (userId !== notesFeatures.getUserId()) {
      notesFeatures.setUser(userId);
    }
    if (userId === trialFeature.getUserId()) {
      return;
    }
    trialFeature.setUser(userId);
    if (userId !== null) {
      // Deferred: supabase-js must not be called back from inside its own auth callback.
      setTimeout(() => void trialFeature.probe(), 0);
    }
  });
}

export function getTrialFeatureStatus(): TrialFeatureStatus {
  return trialFeature.getStatus();
}

export function subscribeTrialFeature(listener: (status: TrialFeatureStatus) => void): () => void {
  listenToAuthChanges();
  return trialFeature.subscribe(listener);
}

export function probeTrialFeature(): Promise<TrialFeatureStatus> {
  listenToAuthChanges();
  return trialFeature.probe();
}

export function getNoteQuizFeatureStatus(): TrialFeatureStatus {
  return notesFeatures.getStatus("note_quiz");
}

export function subscribeNoteQuizFeature(listener: (status: TrialFeatureStatus) => void): () => void {
  listenToAuthChanges();
  return notesFeatures.subscribe("note_quiz", listener);
}

export function probeNoteQuizFeature(): Promise<TrialFeatureStatus> {
  listenToAuthChanges();
  return notesFeatures.probe("note_quiz");
}

export function getNoteCheckFeatureStatus(): TrialFeatureStatus {
  return notesFeatures.getStatus("note_check");
}

export function subscribeNoteCheckFeature(listener: (status: TrialFeatureStatus) => void): () => void {
  listenToAuthChanges();
  return notesFeatures.subscribe("note_check", listener);
}

export function probeNoteCheckFeature(): Promise<TrialFeatureStatus> {
  listenToAuthChanges();
  return notesFeatures.probe("note_check");
}

async function probeNotesConfig(token: string): Promise<NotesConfigProbeOutcome> {
  const response = await fetch(`${getApiBaseUrl()}/api/notes/config`, {
    headers: { "Content-Type": "application/json", Authorization: `Bearer ${token}` }
  });
  if (response.ok) {
    const config = (await response.json()) as NotesConfig;
    return { kind: "config", config };
  }
  // Pre-v2 backend without /api/notes/config: treat note_quiz and note_check as disabled for this user.
  if (response.status === 404 || response.status === 405) {
    return { kind: "legacy" };
  }
  return { kind: "error" };
}

async function headTrialFeature(token: string): Promise<TrialFeatureStatus> {
  const response = await fetch(`${getApiBaseUrl()}/api/trials`, { method: "HEAD", headers: { Authorization: `Bearer ${token}` } });
  if (response.ok) {
    return "enabled";
  }
  // A HEAD response has no body, but this route only answers 404 when the feature is off for the caller.
  if (response.status === 404) {
    return "disabled";
  }
  // A backend that predates the HEAD route: fall back to the GET probe.
  if (response.status === 405) {
    return getTrials()
      .then((): TrialFeatureStatus => "enabled")
      .catch((error: unknown): TrialFeatureStatus => (error instanceof TrialApiError && error.featureDisabled ? "disabled" : "unknown"));
  }
  return "unknown";
}

// --- Plain routes ------------------------------------------------------------------------------------

async function trialJson<T>(path: string, init: RequestInit = {}): Promise<T> {
  const response = await trialRequest(path, init);
  return (await response.json()) as T;
}

export async function getTrials(): Promise<TrialListResponse> {
  return trialJson<TrialListResponse>("");
}

export async function getTrial(sessionId: string): Promise<TrialDetail> {
  return trialJson<TrialDetail>(`/${encodeURIComponent(sessionId)}`);
}

// Returns the state object directly (contract 3.5: not wrapped).
export async function abandonTrial(sessionId: string): Promise<TrialState> {
  return trialJson<TrialState>(`/${encodeURIComponent(sessionId)}/abandon`, { method: "POST" });
}

// 204 No Content on success.
export async function deleteTrial(sessionId: string): Promise<void> {
  await trialRequest(`/${encodeURIComponent(sessionId)}`, { method: "DELETE" });
}

export async function getTrialRecord(sessionId: string): Promise<TrialRecord> {
  return trialJson<TrialRecord>(`/${encodeURIComponent(sessionId)}/record`);
}

// --- Clerk routes (contract 3.8-3.10): not speech, so not /turn; state and version never change ---

export async function getTrialNotes(sessionId: string): Promise<TrialNotes> {
  return trialJson<TrialNotes>(`/${encodeURIComponent(sessionId)}/notes`);
}

// Replaces the whole notes text (not an append).
export async function putTrialNotes(sessionId: string, text: string): Promise<TrialNotes> {
  return trialJson<TrialNotes>(`/${encodeURIComponent(sessionId)}/notes`, { method: "PUT", body: JSON.stringify({ text }) });
}

export async function putTrialRecordDraft(sessionId: string, draft: { iv2: string; iv3: string }): Promise<TrialClerkDraft> {
  return trialJson<TrialClerkDraft>(`/${encodeURIComponent(sessionId)}/record/draft`, {
    method: "PUT",
    body: JSON.stringify({ iv2: draft.iv2, iv3: draft.iv3 })
  });
}

// PUT /decision (contract 3.11): stores the presiding judge's decision draft, even one with hard
// errors; the answer's state.decision.check is the server's check. No LLM call.
export async function putTrialDecision(sessionId: string, expectedVersion: number, decision: TrialDecisionDraft): Promise<{ state: TrialState }> {
  return trialJson<{ state: TrialState }>(`/${encodeURIComponent(sessionId)}/decision`, {
    method: "PUT",
    body: JSON.stringify({ expected_version: expectedVersion, decision })
  });
}

// Finalises the saved draft; answers like GET /record. Idempotent.
export async function finalizeTrialRecord(sessionId: string): Promise<TrialRecord> {
  return trialJson<TrialRecord>(`/${encodeURIComponent(sessionId)}/record/finalize`, { method: "POST" });
}

// --- Streaming routes ----------------------------------------------------------------------------------

export interface TrialStreamHandlers {
  onStatus?: (message: string) => void;
  onSession?: (event: { session_id: string; title: string }) => void;
  onUtterance?: (utterance: TrialUtterance) => void;
  onState?: (state: TrialState) => void;
  onError?: (message: string) => void;
  onDone?: () => void;
}

function dispatchTrialBlock(block: string, handlers: TrialStreamHandlers): void {
  const parsed = parseSseBlock(block);
  if (parsed === null) {
    return;
  }
  const { eventName, data } = parsed;
  if (eventName === "status") {
    handlers.onStatus?.((data as ChatStreamStatusEvent).message);
  } else if (eventName === "session") {
    handlers.onSession?.(data as { session_id: string; title: string });
  } else if (eventName === "utterance") {
    handlers.onUtterance?.(data as TrialUtterance);
  } else if (eventName === "state") {
    handlers.onState?.(data as TrialState);
  } else if (eventName === "error") {
    handlers.onError?.((data as ChatStreamErrorEvent).message);
  } else if (eventName === "done") {
    handlers.onDone?.();
  }
}

async function streamTrial(path: string, body: unknown, handlers: TrialStreamHandlers, signal?: AbortSignal): Promise<void> {
  const response = await trialRequest(path, { method: "POST", body: JSON.stringify(body), signal });
  if (response.body === null) {
    throw new TrialApiError({ status: response.status, code: null, featureDisabled: false, state: null, missingItems: [], serverMessage: null });
  }
  await readSseBlocks(response.body, (block) => dispatchTrialBlock(block, handlers));
}

// POST /api/trials - SSE: status x2 -> session -> utterance x n -> state -> done, or status -> error.
export async function createTrial(request: TrialCreateRequest, handlers: TrialStreamHandlers, signal?: AbortSignal): Promise<void> {
  await streamTrial("", request, handlers, signal);
}

export type TrialTurnRequest =
  | { expected_step: number; expected_version: number; action: "speak"; text: string; addressee?: string }
  | { expected_step: number; expected_version: number; action: "end_slot" | "continue" | "decline" }
  | { expected_step: number; expected_version: number; action: "advance"; target_step: number }
  // Presiding judge (contract 5.4). No text = the item's template.
  | { expected_step: number; expected_version: number; action: "item" | "invite"; item: string; text?: string }
  | { expected_step: number; expected_version: number; action: "ask"; addressee: string; text: string }
  | { expected_step: number; expected_version: number; action: "remark"; text: string; addressee?: string }
  | { expected_step: number; expected_version: number; action: "return_to_questioning"; text?: string }
  | { expected_step: number; expected_version: number; action: "decide" | "prepare_pronouncement" | "pronounce" };

// POST /api/trials/{id}/turn - SSE. Only the fields of the chosen action are sent: the schema
// forbids extras.
export async function sendTrialTurn(
  sessionId: string,
  request: TrialTurnRequest,
  handlers: TrialStreamHandlers,
  signal?: AbortSignal
): Promise<void> {
  await streamTrial(`/${encodeURIComponent(sessionId)}/turn`, request, handlers, signal);
}
