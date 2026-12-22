// Pure helpers for B8-1 note-based practice quizzes (docs/vo-ghi/API-CONTRACT.md 10).
// No React, no fetch, no imports so tests/noteQuiz.test.mjs can load it directly with Node.

export const NOTE_QUIZ_AI_LABEL = "Câu hỏi ôn tập do AI tạo từ văn bản luật";

const FALLBACK_LAW_VERSIONS: Record<"BLTTHS" | "BLHS", string> = {
  BLTTHS: "BLTTHS 2015 (số 101/2015/QH13, sửa đổi bổ sung 2021)",
  BLHS: "BLHS - Văn bản hợp nhất năm 2025"
};

export interface NoteQuizConfigLike {
  features?: {
    note_quiz?: unknown;
  } | null;
}

export interface NoteQuizCitedLike {
  document: "BLTTHS" | "BLHS";
  law_version: string | null;
  dieu_number: string;
  dieu_title: string | null;
}

// Strict boolean check: false, missing field, or pre-B8-1 backend config all evaluate to false.
export function isNoteQuizEnabled(config: NoteQuizConfigLike | null | undefined): boolean {
  return config?.features?.note_quiz === true;
}

// Maps B8-1 API error status/code pairs to concise Vietnamese messages for students.
export function noteQuizErrorMessage(status: number | null, code: string | null): string {
  if (code === "note_no_articles") {
    return "Ghi chú chưa nhắc tới Điều luật BLTTHS hoặc BLHS nào. Hãy nêu ít nhất 1 Điều luật trong ghi chú rồi thử lại.";
  }
  if (code === "note_quiz_daily_limit") {
    return "Bạn đã dùng hết hạn mức tạo trắc nghiệm từ ghi chú trong hôm nay. Hãy quay lại vào ngày mai.";
  }
  if (code === "note_quiz_global_daily_limit") {
    return "Hệ thống đã đạt hạn mức tạo trắc nghiệm từ ghi chú trong hôm nay. Bạn vui lòng quay lại vào ngày mai.";
  }
  if (code === "rate_limit_exceeded" || status === 429) {
    return "Bạn thao tác hơi nhanh. Vui lòng đợi một lát rồi thử lại.";
  }
  if (code === "note_quiz_generation_failed" || status === 502) {
    return "Chưa tạo được bộ câu hỏi đạt chuẩn kiểm tra điều luật. Bạn vui lòng thử lại.";
  }
  if (code === "note_quiz_corpus_unavailable") {
    return "Không đọc được văn bản điều luật lúc này. Bạn vui lòng thử lại sau.";
  }
  if (code === "note_quiz_unavailable" || status === 503) {
    return "Tính năng tạo trắc nghiệm từ ghi chú tạm thời chưa sẵn sàng. Bạn vui lòng thử lại sau.";
  }
  if (code === "note_quiz_invalid_answer") {
    return "Danh sách câu trả lời không khớp với bộ đề này. Bạn hãy tải lại bộ đề và thử lại.";
  }
  if (status === 401) {
    return "Phiên đăng nhập đã hết hạn. Bạn tải lại trang và đăng nhập lại nhé.";
  }
  if (status === 404) {
    return "Không tìm thấy ghi chú hoặc bộ câu hỏi này, có thể nó đã bị xóa.";
  }
  return "Đã có lỗi xảy ra khi xử lý bộ câu hỏi ôn tập. Vui lòng thử lại.";
}

// Builds a Citation suitable for CitationPill + ArticleModal from a question's (source_document,
// dieu_number) pair, preferring the exact law_version returned in the quiz's cited_articles.
export function resolveNoteQuizCitation(
  sourceDocument: "BLTTHS" | "BLHS",
  dieuNumber: string,
  citedArticles: readonly NoteQuizCitedLike[] = []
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

export function formatQuizNoteTitle(title: string | null | undefined): string {
  const trimmed = title?.trim() ?? "";
  return trimmed.length > 0 ? trimmed : "Ghi chú không tiêu đề";
}

export function formatNoteQuizDateTime(iso: string): string {
  return new Date(iso).toLocaleString("vi-VN", {
    day: "2-digit",
    month: "2-digit",
    year: "numeric",
    hour: "2-digit",
    minute: "2-digit"
  });
}
