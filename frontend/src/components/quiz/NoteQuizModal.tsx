"use client";

import { AlertCircle, Sparkles, X } from "lucide-react";
import { useCallback, useEffect, useId, useRef, useState } from "react";
import { createPortal } from "react-dom";

import { QuizRunner } from "@/components/quiz/QuizRunner";
import { Button } from "@/components/ui/button";
import { useModalLayer } from "@/hooks/useModalLayer";
import { ApiError, apiErrorCode, getNoteQuiz, submitNoteQuiz } from "@/lib/api";
import { formatQuizNoteTitle, NOTE_QUIZ_AI_LABEL, noteQuizErrorMessage } from "@/lib/noteQuiz";
import type { NoteQuizDetail, NoteQuizSubmitResponse, QuizAnswer } from "@/lib/types";

interface NoteQuizModalProps {
  noteId: string;
  quizId: string;
  // Passed directly after POST /api/notes/{note_id}/quizzes to avoid an immediate redundant GET.
  initialQuiz?: NoteQuizDetail | null;
  // The control that opened the dialog (event.currentTarget), where focus returns on close.
  opener: HTMLElement | null;
  onClose: () => void;
  onSubmitted?: (quizId: string, response: NoteQuizSubmitResponse) => void;
}

function errorToMessage(error: unknown): string {
  const status = error instanceof ApiError ? error.status : null;
  return noteQuizErrorMessage(status, apiErrorCode(error));
}

// Body-portalled dialog (z-dialog = 60) hosting the shared QuizRunner for one note practice quiz.
// Uses useModalLayer for scroll lock, focus trap, Esc stacking (ArticleModal can open on top), and
// Safari-safe focus return to the opener element.
export function NoteQuizModal({
  noteId,
  quizId,
  initialQuiz = null,
  opener,
  onClose,
  onSubmitted
}: NoteQuizModalProps) {
  const [quiz, setQuiz] = useState<NoteQuizDetail | null>(initialQuiz);
  const [isLoading, setIsLoading] = useState<boolean>(initialQuiz === null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const dialogRef = useRef<HTMLDivElement>(null);
  const bodyRef = useRef<HTMLDivElement>(null);
  const closeRef = useRef<HTMLButtonElement>(null);
  const openerRef = useRef(opener);
  const requestRef = useRef(0);
  const titleId = useId();

  const loadQuiz = useCallback((): void => {
    const requestId = ++requestRef.current;
    setIsLoading(true);
    setLoadError(null);
    bodyRef.current?.scrollTo({ top: 0 });
    getNoteQuiz(noteId, quizId)
      .then((loaded) => {
        if (requestId === requestRef.current) {
          setQuiz(loaded);
        }
      })
      .catch((error: unknown) => {
        if (requestId === requestRef.current) {
          setLoadError(errorToMessage(error));
        }
      })
      .finally(() => {
        if (requestId === requestRef.current) {
          setIsLoading(false);
        }
      });
  }, [noteId, quizId]);

  useEffect(() => {
    if (initialQuiz !== null && initialQuiz.id === quizId && initialQuiz.note_id === noteId) {
      setQuiz(initialQuiz);
      setIsLoading(false);
      setLoadError(null);
      return;
    }
    loadQuiz();
  }, [initialQuiz, noteId, quizId, loadQuiz]);

  useModalLayer({
    open: true,
    containerRef: dialogRef,
    initialFocusRef: closeRef,
    returnFocusRef: openerRef,
    onClose
  });

  async function handleSubmit(answers: QuizAnswer[]): Promise<NoteQuizSubmitResponse> {
    const response = await submitNoteQuiz(noteId, quizId, answers);
    onSubmitted?.(quizId, response);
    // Bring the score summary card into view after clicking "Nộp bài" at the bottom of the dialog.
    requestAnimationFrame(() => bodyRef.current?.scrollTo({ top: 0 }));
    return response;
  }

  return createPortal(
    <div
      data-testid="note-quiz-modal-overlay"
      className="fixed inset-0 z-dialog flex items-center justify-center bg-black/40 p-3 sm:px-4 sm:py-6 print:hidden"
      onClick={(event) => {
        event.stopPropagation();
        onClose();
      }}
      role="presentation"
    >
      <div
        ref={dialogRef}
        role="dialog"
        aria-modal="true"
        aria-labelledby={titleId}
        data-testid="note-quiz-modal"
        className="flex max-h-[90vh] w-full max-w-3xl flex-col overflow-hidden rounded-xl border border-border bg-card shadow-xl"
        onClick={(event) => event.stopPropagation()}
      >
        <div className="flex shrink-0 items-start justify-between gap-3 border-b border-border px-4 py-4 sm:px-6">
          <div className="min-w-0">
            <h2 id={titleId} className="break-words font-serif text-xl font-light tracking-tight text-foreground">
              {quiz !== null ? formatQuizNoteTitle(quiz.note_title) : "Bộ câu hỏi ôn tập"}
            </h2>
            <p
              data-testid="note-quiz-ai-label"
              className="mt-1 flex items-center gap-1.5 text-xs text-muted-foreground"
            >
              <Sparkles className="h-3.5 w-3.5 shrink-0 text-accent" aria-hidden="true" />
              <span>{NOTE_QUIZ_AI_LABEL}</span>
            </p>
          </div>
          <button
            ref={closeRef}
            type="button"
            onClick={onClose}
            aria-label="Đóng"
            className="flex h-11 w-11 shrink-0 items-center justify-center rounded-full text-muted-foreground transition-colors hover:bg-accent hover:text-foreground"
          >
            <X className="h-4 w-4" />
          </button>
        </div>

        <div ref={bodyRef} className="min-w-0 flex-1 overflow-y-auto overscroll-contain p-4 sm:p-6">
          {isLoading ? (
            <div className="space-y-4">
              {Array.from({ length: 3 }).map((_, index) => (
                <div key={index} className="h-36 animate-pulse rounded-lg border border-border bg-muted/60" />
              ))}
            </div>
          ) : null}

          {!isLoading && loadError !== null ? (
            <div
              role="alert"
              data-testid="note-quiz-modal-error"
              className="flex flex-wrap items-center justify-between gap-3 rounded-lg border border-red-200 bg-red-50 px-4 py-3 text-sm text-red-700"
            >
              <div className="flex min-w-0 flex-1 items-start gap-2">
                <AlertCircle className="mt-0.5 h-4 w-4 shrink-0" />
                <span className="break-words">{loadError}</span>
              </div>
              <Button type="button" variant="outline" size="sm" onClick={loadQuiz}>
                Thử lại
              </Button>
            </div>
          ) : null}

          {!isLoading && loadError === null && quiz !== null ? (
            <QuizRunner
              questions={quiz.questions}
              citedArticles={quiz.cited_articles}
              onSubmit={handleSubmit}
              onRetry={loadQuiz}
              formatSubmitError={errorToMessage}
              radioNamePrefix={`note-quiz-${quiz.id}-`}
              secondaryAction={
                <Button type="button" variant="outline" className="min-h-11 flex-1" onClick={onClose}>
                  Đóng
                </Button>
              }
            />
          ) : null}
        </div>
      </div>
    </div>,
    document.body
  );
}
