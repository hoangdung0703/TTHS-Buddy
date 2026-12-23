// Pure helpers for B7 note contradiction check (docs/vo-ghi/API-CONTRACT.md 11) and shared
// per-user /api/notes/config feature caching (note_quiz + note_check).
// No React, no fetch, no "@/" imports so tests/noteCheck.test.mjs can load it directly with Node.

export const NOTE_CHECK_MAX_CHARS = 6000;
const NOTE_ASK_PASSAGE_MAX_CHARS = 3000;

const FALLBACK_LAW_VERSIONS: Record<"BLTTHS" | "BLHS", string> = {
  BLTTHS: "BLTTHS 2015 (số 101/2015/QH13, sửa đổi bổ sung 2021)",
  BLHS: "BLHS - Văn bản hợp nhất năm 2025"
};

export type NotesFeatureName = "note_quiz" | "note_check";
export type NotesFeatureStatus = "unknown" | "enabled" | "disabled";

export interface NotesFeaturesConfigLike {
  features?: {
    note_quiz?: unknown;
    note_check?: unknown;
  } | null;
}

export interface NoteCheckCitedLike {
  document: "BLTTHS" | "BLHS";
  law_version: string | null;
  dieu_number: string;
  dieu_title: string | null;
}

export interface NoteCheckFlagLike {
  source_document: "BLTTHS" | "BLHS";
  dieu_number: string;
  note_excerpt: string;
}

// Strict boolean check: false, missing field, or pre-B7 backend config all evaluate to false.
export function isNoteCheckEnabled(config: NotesFeaturesConfigLike | null | undefined): boolean {
  return config?.features?.note_check === true;
}

// Maps B7 API error status/code pairs to concise Vietnamese messages for students.
export function noteCheckErrorMessage(status: number | null, code: string | null): string {
  if (code === "note_no_articles") {
    return "Ghi chú chưa nhắc tới Điều luật BLTTHS hoặc BLHS nào. Hãy nêu ít nhất 1 Điều luật trong ghi chú rồi kiểm tra lại.";
  }
  if (code === "note_too_long") {
    return "Ghi chú dài quá 6.000 ký tự nên chưa thể kiểm tra toàn bộ cùng lúc. Bạn hãy rút gọn hoặc bôi đen từng đoạn để hỏi AI đối chiếu.";
  }
  if (code === "note_check_daily_limit") {
    return "Bạn đã dùng hết hạn mức kiểm tra ghi chú với luật trong hôm nay. Hãy quay lại vào ngày mai.";
  }
  if (code === "note_check_global_daily_limit") {
    return "Hệ thống đã đạt hạn mức kiểm tra ghi chú trong hôm nay. Bạn vui lòng quay lại vào ngày mai.";
  }
  if (code === "rate_limit_exceeded" || status === 429) {
    return "Bạn thao tác hơi nhanh. Vui lòng đợi một lát rồi thử lại.";
  }
  if (code === "note_check_failed" || status === 502) {
    return "Chưa hoàn tất được lần đối chiếu điều luật này. Bạn vui lòng thử lại.";
  }
  if (code === "note_check_corpus_unavailable") {
    return "Không đọc được văn bản điều luật lúc này. Bạn vui lòng thử lại sau.";
  }
  if (code === "note_check_unavailable" || status === 503) {
    return "Tính năng kiểm tra ghi chú với luật tạm thời chưa sẵn sàng. Bạn vui lòng thử lại sau.";
  }
  if (status === 401) {
    return "Phiên đăng nhập đã hết hạn. Bạn tải lại trang và đăng nhập lại nhé.";
  }
  if (status === 404) {
    return "Không tìm thấy ghi chú này, có thể nó đã bị xóa.";
  }
  return "Không thể kiểm tra ghi chú lúc này. Vui lòng thử lại sau.";
}

// Soft, suggestive heading for a B7 flag card (never harsh judgement).
export function noteCheckFlagHeading(flag: Pick<NoteCheckFlagLike, "source_document" | "dieu_number">): string {
  const dieu = flag.dieu_number.trim();
  return `Nên đối chiếu Điều ${dieu} ${flag.source_document}`;
}

// Builds the selection-scope payload for opening NotesAskPanel from a B7 flag card.
// Uses scope="selection" with the flag's note_excerpt so it works even for notes > 3,000 chars.
export function buildNoteCheckAskPayload(flag: NoteCheckFlagLike): {
  scope: "selection";
  passage: string;
  question: string;
} {
  const rawExcerpt = flag.note_excerpt.trim();
  const passage =
    rawExcerpt.length > NOTE_ASK_PASSAGE_MAX_CHARS ? rawExcerpt.slice(0, NOTE_ASK_PASSAGE_MAX_CHARS) : rawExcerpt;
  const dieu = flag.dieu_number.trim();
  const question = `Đoạn ghi chú này có điểm nào cần đối chiếu lại với Điều ${dieu} ${flag.source_document} không?`;
  return { scope: "selection", passage, question };
}

// Builds a Citation suitable for CitationPill + ArticleModal from a flag's (source_document,
// dieu_number) pair, preferring the exact law_version returned in the check's cited_articles.
export function resolveNoteCheckCitation(
  sourceDocument: "BLTTHS" | "BLHS",
  dieuNumber: string,
  citedArticles: readonly NoteCheckCitedLike[] = []
): { citation: { dieu_number: string; dieu_title: string; law_version: string }; lawLabel: "BLTTHS" | "BLHS" } | null {
  const dieu = dieuNumber.trim();
  if (dieu.length === 0) {
    return null;
  }
  const match = citedArticles.find((item) => item.document === sourceDocument && item.dieu_number === dieu);
  const lawVersion =
    match?.law_version && match.law_version.trim().length > 0 ? match.law_version : FALLBACK_LAW_VERSIONS[sourceDocument];
  return {
    citation: {
      dieu_number: dieu,
      dieu_title: match?.dieu_title ?? "",
      law_version: lawVersion
    },
    lawLabel: sourceDocument
  };
}

export function formatNoteCheckDateTime(iso: string): string {
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) {
    return "";
  }
  return date.toLocaleString("vi-VN", {
    day: "2-digit",
    month: "2-digit",
    year: "numeric",
    hour: "2-digit",
    minute: "2-digit"
  });
}

// ============================================================================
// Shared per-user cache for GET /api/notes/config feature flags (note_quiz + note_check).
// Avoids duplicate /api/notes/config calls when both flags are queried, and clears both
// immediately on sign-out or account switch without a page reload.
// ============================================================================

export interface NotesFeatureUser {
  id: string;
  token: string;
}

export type NotesConfigProbeOutcome =
  | { kind: "config"; config: NotesFeaturesConfigLike }
  | { kind: "legacy" }
  | { kind: "error" };

export interface NotesFeaturesCacheDeps {
  currentUser: () => Promise<NotesFeatureUser | null>;
  fetchConfig: (token: string) => Promise<NotesConfigProbeOutcome>;
}

export interface NotesFeaturesCache {
  getStatus: (feature: NotesFeatureName) => NotesFeatureStatus;
  getUserId: () => string | null;
  subscribe: (feature: NotesFeatureName, listener: (status: NotesFeatureStatus) => void) => () => void;
  probe: (feature: NotesFeatureName) => Promise<NotesFeatureStatus>;
  rememberConfig: (config: NotesFeaturesConfigLike, forUserId: string | null) => void;
  rememberLegacy: (forUserId: string | null) => void;
  setUser: (userId: string | null) => void;
}

export function createNotesFeaturesCache(deps: NotesFeaturesCacheDeps): NotesFeaturesCache {
  let userId: string | null = null;
  const statuses: Record<NotesFeatureName, NotesFeatureStatus> = {
    note_quiz: "unknown",
    note_check: "unknown"
  };
  let inFlight: { userId: string; promise: Promise<void> } | null = null;
  const listeners: Record<NotesFeatureName, Set<(status: NotesFeatureStatus) => void>> = {
    note_quiz: new Set(),
    note_check: new Set()
  };

  function notify(feature: NotesFeatureName): void {
    const current = statuses[feature];
    listeners[feature].forEach((listener) => listener(current));
  }

  function setFeatureStatus(feature: NotesFeatureName, next: NotesFeatureStatus): void {
    if (statuses[feature] !== next) {
      statuses[feature] = next;
      notify(feature);
    }
  }

  function setUser(nextUserId: string | null): void {
    if (nextUserId === userId) {
      return;
    }
    userId = nextUserId;
    inFlight = null;
    setFeatureStatus("note_quiz", "unknown");
    setFeatureStatus("note_check", "unknown");
  }

  function rememberConfig(config: NotesFeaturesConfigLike, forUserId: string | null): void {
    if (forUserId === null) {
      return;
    }
    setUser(forUserId);
    setFeatureStatus("note_quiz", config.features?.note_quiz === true ? "enabled" : "disabled");
    setFeatureStatus("note_check", config.features?.note_check === true ? "enabled" : "disabled");
  }

  function rememberLegacy(forUserId: string | null): void {
    if (forUserId === null) {
      return;
    }
    setUser(forUserId);
    setFeatureStatus("note_quiz", "disabled");
    setFeatureStatus("note_check", "disabled");
  }

  async function probe(feature: NotesFeatureName): Promise<NotesFeatureStatus> {
    const user = await deps.currentUser();
    setUser(user?.id ?? null);
    if (user === null) {
      return "unknown";
    }
    if (statuses[feature] !== "unknown") {
      return statuses[feature];
    }
    if (inFlight !== null && inFlight.userId === user.id) {
      await inFlight.promise;
      return userId === user.id ? statuses[feature] : "unknown";
    }
    const request = deps
      .fetchConfig(user.token)
      .catch((): NotesConfigProbeOutcome => ({ kind: "error" }))
      .then((outcome) => {
        if (userId !== user.id) {
          return;
        }
        if (inFlight?.promise === request) {
          inFlight = null;
        }
        if (outcome.kind === "config") {
          rememberConfig(outcome.config, user.id);
        } else if (outcome.kind === "legacy") {
          rememberLegacy(user.id);
        }
      });
    inFlight = { userId: user.id, promise: request };
    await request;
    return userId === user.id ? statuses[feature] : "unknown";
  }

  return {
    getStatus: (feature) => statuses[feature],
    getUserId: () => userId,
    subscribe(feature, listener) {
      listeners[feature].add(listener);
      return () => {
        listeners[feature].delete(listener);
      };
    },
    probe,
    rememberConfig,
    rememberLegacy,
    setUser
  };
}
