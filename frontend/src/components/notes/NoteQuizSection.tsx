"use client";

import { AlertCircle, ClipboardCheck, Loader2, Sparkles, Trash2 } from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";

import { NoteQuizModal } from "@/components/quiz/NoteQuizModal";
import { Button } from "@/components/ui/button";
import { ApiError, apiErrorCode, createNoteQuiz, deleteNoteQuiz, getNoteQuizzes } from "@/lib/api";
import { formatNoteQuizDateTime, NOTE_QUIZ_AI_LABEL, noteQuizErrorMessage } from "@/lib/noteQuiz";
import type { NoteQuizDetail, NoteQuizSubmitResponse, NoteQuizSummary } from "@/lib/types";

interface NoteQuizSectionProps {
  // Null while creating a brand-new unsaved note.
  noteId: string | null;
  unsaved: boolean;
  unsavedReason: string | null;
}

type OpenModalState = {
  noteId: string;
  quizId: string;
  initialQuiz: NoteQuizDetail | null;
  opener: HTMLElement | null;
};

function detailToSummary(detail: NoteQuizDetail): NoteQuizSummary {
  return {
    id: detail.id,
    note_id: detail.note_id,
    note_title: detail.note_title,
    question_count: detail.question_count,
    cited_articles: detail.cited_articles,
    last_score: detail.last_score,
    last_total: detail.last_total,
    last_submitted_at: detail.last_submitted_at,
    created_at: detail.created_at
  };
}

export function NoteQuizSection({ noteId, unsaved, unsavedReason }: NoteQuizSectionProps) {
  const [quizzes, setQuizzes] = useState<NoteQuizSummary[] | null>(null);
  const [listError, setListError] = useState<string | null>(null);
  const [isGenerating, setIsGenerating] = useState(false);
  const [generateError, setGenerateError] = useState<string | null>(null);
  const [deleteError, setDeleteError] = useState<string | null>(null);
  const [openModal, setOpenModal] = useState<OpenModalState | null>(null);
  const requestRef = useRef(0);
  const activeNoteIdRef = useRef(noteId);
  activeNoteIdRef.current = noteId;

  const loadQuizzes = useCallback((): void => {
    const requestId = ++requestRef.current;
    if (noteId === null) {
      setQuizzes([]);
      setListError(null);
      return;
    }
    setQuizzes(null);
    setListError(null);
    getNoteQuizzes(noteId)
      .then((items) => {
        if (requestId === requestRef.current) {
          setQuizzes(items);
        }
      })
      .catch((error: unknown) => {
        if (requestId !== requestRef.current) {
          return;
        }
        const status = error instanceof ApiError ? error.status : null;
        setListError(noteQuizErrorMessage(status, apiErrorCode(error)));
      });
  }, [noteId]);

  useEffect(() => {
    setGenerateError(null);
    setDeleteError(null);
    setOpenModal(null);
    setIsGenerating(false);
    loadQuizzes();
  }, [loadQuizzes]);

  async function handleGenerate(opener: HTMLElement): Promise<void> {
    if (noteId === null || unsaved || isGenerating) {
      return;
    }
    setIsGenerating(true);
    setGenerateError(null);
    const activeNoteId = noteId;
    try {
      const created = await createNoteQuiz(activeNoteId);
      // Ignore result if the student switched notes while generation was running.
      if (activeNoteIdRef.current !== activeNoteId) {
        return;
      }
      setQuizzes((current) => [detailToSummary(created), ...(current ?? []).filter((item) => item.id !== created.id)]);
      setOpenModal({ noteId: created.note_id, quizId: created.id, initialQuiz: created, opener });
    } catch (error: unknown) {
      if (activeNoteIdRef.current === activeNoteId) {
        const status = error instanceof ApiError ? error.status : null;
        setGenerateError(noteQuizErrorMessage(status, apiErrorCode(error)));
      }
    } finally {
      if (activeNoteIdRef.current === activeNoteId) {
        setIsGenerating(false);
      }
    }
  }

  async function handleDelete(quiz: NoteQuizSummary): Promise<void> {
    if (noteId === null || quizzes === null) {
      return;
    }
    const confirmed = window.confirm("Xóa bộ câu hỏi ôn tập này? Hành động này không thể hoàn tác.");
    if (!confirmed) {
      return;
    }
    const previous = quizzes;
    setDeleteError(null);
    setQuizzes(previous.filter((item) => item.id !== quiz.id));
    try {
      await deleteNoteQuiz(noteId, quiz.id);
    } catch (error: unknown) {
      if (error instanceof ApiError && error.status === 404) {
        return;
      }
      setQuizzes(previous);
      setDeleteError("Không xóa được bộ câu hỏi. Vui lòng thử lại.");
    }
  }

  function handleSubmitted(quizId: string, response: NoteQuizSubmitResponse): void {
    if (response.saved === false) {
      return;
    }
    const now = new Date().toISOString();
    setQuizzes((current) =>
      current === null
        ? null
        : current.map((item) =>
            item.id === quizId
              ? { ...item, last_score: response.score, last_total: response.total, last_submitted_at: now }
              : item
          )
    );
  }

  return (
    <section
      aria-label="Trắc nghiệm ôn tập từ ghi chú"
      data-testid="note-quiz-section"
      className="flex min-w-0 flex-col gap-4 rounded-xl border border-border bg-card p-5 shadow-sm"
    >
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0">
          <h3 className="flex items-center gap-1.5 text-sm font-semibold text-foreground">
            <ClipboardCheck className="h-4 w-4 shrink-0 text-primary" aria-hidden="true" />
            <span>Trắc nghiệm ôn tập</span>
          </h3>
          <p className="mt-1 flex items-center gap-1.5 text-xs font-light text-muted-foreground">
            <Sparkles className="h-3.5 w-3.5 shrink-0 text-accent" aria-hidden="true" />
            <span>{NOTE_QUIZ_AI_LABEL}</span>
          </p>
        </div>

        <Button
          type="button"
          size="sm"
          data-testid="note-quiz-create"
          disabled={noteId === null || unsaved || isGenerating}
          onClick={(event) => void handleGenerate(event.currentTarget)}
          className="min-h-11 rounded-full sm:min-h-9"
        >
          {isGenerating ? (
            <>
              <Loader2 className="h-4 w-4 animate-spin" aria-hidden="true" />
              Đang tạo...
            </>
          ) : (
            "Tạo trắc nghiệm"
          )}
        </Button>
      </div>

      {unsaved && unsavedReason ? (
        <p data-testid="note-quiz-unsaved-hint" className="text-xs text-muted-foreground">
          {unsavedReason}
        </p>
      ) : null}

      {isGenerating ? (
        <div
          role="status"
          data-testid="note-quiz-generating"
          className="flex items-center gap-2 rounded-lg border border-border bg-background px-3 py-2.5 text-xs text-muted-foreground"
        >
          <Loader2 className="h-3.5 w-3.5 shrink-0 animate-spin text-primary" aria-hidden="true" />
          <span>Đang đối chiếu điều luật và tạo câu hỏi ôn tập (khoảng 6–12 giây)...</span>
        </div>
      ) : null}

      {generateError !== null ? (
        <div
          role="alert"
          data-testid="note-quiz-error"
          className="flex items-start gap-2 rounded-lg border border-red-200 bg-red-50 px-3 py-2.5 text-xs text-red-700"
        >
          <AlertCircle className="mt-0.5 h-4 w-4 shrink-0" aria-hidden="true" />
          <span className="min-w-0 flex-1 break-words">{generateError}</span>
        </div>
      ) : null}

      {deleteError !== null ? <p className="text-xs text-red-600">{deleteError}</p> : null}

      {noteId !== null ? (
        <>
          {listError !== null ? (
            <div
              role="alert"
              data-testid="note-quiz-list-error"
              className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-red-200 bg-red-50 px-3 py-2 text-xs text-red-700"
            >
              <span className="min-w-0 flex-1 break-words">{listError}</span>
              <Button type="button" variant="outline" size="sm" onClick={loadQuizzes}>
                Thử lại
              </Button>
            </div>
          ) : null}

          {quizzes === null && listError === null ? (
            <div className="space-y-2">
              <div className="h-14 animate-pulse rounded-lg border border-border bg-muted/60" />
            </div>
          ) : null}

          {quizzes !== null && quizzes.length === 0 ? (
            <p
              data-testid="note-quiz-empty"
              className="rounded-lg border border-dashed border-border px-4 py-4 text-xs text-muted-foreground"
            >
              Chưa có bộ câu hỏi ôn tập nào cho ghi chú này. Bấm &quot;Tạo trắc nghiệm&quot; để tạo từ các Điều luật trong ghi chú.
            </p>
          ) : null}

          {quizzes !== null && quizzes.length > 0 ? (
            <ul data-testid="note-quiz-list" className="flex flex-col gap-2">
              {quizzes.map((quiz) => {
                const attempted = quiz.last_score !== null && quiz.last_total !== null;
                return (
                  <li
                    key={quiz.id}
                    data-testid="note-quiz-item"
                    data-quiz-id={quiz.id}
                    className="flex flex-wrap items-center justify-between gap-3 rounded-lg border border-border bg-background px-3.5 py-3"
                  >
                    <div className="min-w-0 flex-1">
                      <p className="break-words text-sm font-medium text-foreground">
                        {`${quiz.question_count} câu hỏi`}
                        {attempted ? ` · Điểm gần nhất: ${quiz.last_score}/${quiz.last_total}` : " · Chưa làm"}
                      </p>
                      <p className="mt-0.5 text-xs text-muted-foreground">
                        {`Tạo ${formatNoteQuizDateTime(quiz.created_at)}`}
                      </p>
                    </div>
                    <div className="flex shrink-0 items-center gap-1.5">
                      <Button
                        type="button"
                        variant={attempted ? "outline" : "default"}
                        size="sm"
                        data-testid="note-quiz-start"
                        onClick={(event) =>
                          setOpenModal({
                            noteId: quiz.note_id,
                            quizId: quiz.id,
                            initialQuiz: null,
                            opener: event.currentTarget
                          })
                        }
                        className="min-h-11 rounded-full sm:min-h-9"
                      >
                        {attempted ? "Làm lại" : "Làm bài"}
                      </Button>
                      <button
                        type="button"
                        data-testid="note-quiz-delete"
                        aria-label="Xóa bộ câu hỏi"
                        onClick={() => void handleDelete(quiz)}
                        className="flex h-11 w-11 shrink-0 items-center justify-center rounded-md text-muted-foreground transition-colors hover:bg-red-100 hover:text-red-600"
                      >
                        <Trash2 className="h-4 w-4" />
                      </button>
                    </div>
                  </li>
                );
              })}
            </ul>
          ) : null}
        </>
      ) : null}

      {openModal !== null ? (
        <NoteQuizModal
          noteId={openModal.noteId}
          quizId={openModal.quizId}
          initialQuiz={openModal.initialQuiz}
          opener={openModal.opener}
          onClose={() => setOpenModal(null)}
          onSubmitted={handleSubmitted}
        />
      ) : null}
    </section>
  );
}
