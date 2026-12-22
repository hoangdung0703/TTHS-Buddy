"use client";

import { AlertCircle, BookOpen, Sparkles, Trash2 } from "lucide-react";
import Link from "next/link";
import { useCallback, useEffect, useState } from "react";

import { AuthenticatedLayout } from "@/components/layout/AuthenticatedLayout";
import { NoteQuizModal } from "@/components/quiz/NoteQuizModal";
import { ProgressRing } from "@/components/quiz/ProgressRing";
import { Button } from "@/components/ui/button";
import { useNoteQuizFeature } from "@/hooks/useNoteQuizFeature";
import { ApiError, apiErrorCode, deleteNoteQuiz, getAllNoteQuizzes, getQuizSetsV2 } from "@/lib/api";
import {
  formatNoteQuizDateTime,
  formatQuizNoteTitle,
  NOTE_QUIZ_AI_LABEL,
  noteQuizErrorMessage
} from "@/lib/noteQuiz";
import type { NoteQuizSubmitResponse, NoteQuizSummary, QuizSetSummaryV2 } from "@/lib/types";
import { cn } from "@/lib/utils";

function QuizSetCard({ set }: { set: QuizSetSummaryV2 }) {
  const { status } = set;
  const isDone = status.kind === "done";
  const label = `Bộ đề ${String(set.quiz_set_id).padStart(2, "0")}`;

  return (
    <Link
      href={`/quiz/${set.quiz_set_id}`}
      className={cn(
        "group flex flex-col gap-2.5 rounded-xl border px-4 py-4 shadow-sm transition-all hover:-translate-y-0.5 hover:shadow-md",
        isDone ? "border-accent/30 bg-accent/[0.06]" : "border-border bg-card hover:bg-primary/[0.03]"
      )}
    >
      <div className="flex items-center justify-between">
        <span
          className={cn(
            "font-sans text-xs font-semibold uppercase tracking-wider",
            isDone ? "rounded-full bg-accent px-2 py-0.5 text-accent-foreground" : "text-primary"
          )}
        >
          {label}
        </span>
        {isDone && <ProgressRing correct={status.correct_count} total={set.total_questions} />}
      </div>

      <div className="min-h-[1.1rem] font-sans text-xs">
        {isDone ? (
          status.correct_count === set.total_questions ? (
            <span className="inline-flex items-center rounded-full bg-accent px-2 py-0.5 text-[0.7rem] font-medium text-accent-foreground">
              Hoàn thành · {set.total_questions}/{set.total_questions} đúng
            </span>
          ) : (
            <span className="text-muted-foreground">Đã hoàn thành · {status.correct_count}/{set.total_questions} đúng</span>
          )
        ) : (
          <span className="text-muted-foreground">Chưa làm</span>
        )}
      </div>

      <span className="rounded-full bg-primary px-3 py-1 text-center font-sans text-xs font-medium text-primary-foreground opacity-0 transition-opacity max-md:opacity-100 group-hover:opacity-100">
        {isDone ? "Làm lại" : "Bắt đầu"}
      </span>
    </Link>
  );
}

function Stat({ label, value }: { label: string; value: string }) {
  return (
    <div className="flex flex-col gap-0.5">
      <span className="font-sans text-[0.7rem] font-normal uppercase tracking-wide text-muted-foreground">{label}</span>
      <span className="font-serif text-base font-normal tracking-tight text-foreground">{value}</span>
    </div>
  );
}

function ProgressSummary({ sets }: { sets: QuizSetSummaryV2[] }) {
  const done = sets.filter((set) => set.status.kind === "done").length;
  const totalCorrect = sets.reduce((acc, set) => (set.status.kind === "done" ? acc + set.status.correct_count : acc), 0);
  const totalAttempted = sets.reduce(
    (acc, set) => (set.status.kind === "done" ? acc + set.total_questions : acc),
    0
  );

  return (
    <div className="mb-10 flex flex-wrap gap-x-8 gap-y-2 rounded-xl border border-border bg-primary/[0.04] px-5 py-3.5">
      <Stat label="Bộ đề hoàn thành" value={`${done} / ${sets.length}`} />
      <div className="w-px self-stretch bg-border" />
      <Stat label="Tổng số câu đúng" value={totalAttempted > 0 ? `${totalCorrect} / ${totalAttempted}` : "-"} />
    </div>
  );
}

// "mỗi bộ N câu" chỉ nói được khi mọi bộ cùng số câu - ngân hàng đề mới có thể chia các bộ dài
// ngắn khác nhau, lúc đó bỏ hẳn mệnh đề này thay vì nêu một con số không đúng cho mọi bộ.
function describeSets(sets: QuizSetSummaryV2[]): string {
  const sizes = new Set(sets.map((set) => set.total_questions));
  const base = `Chọn 1 trong ${sets.length} bộ đề`;
  return sizes.size === 1 ? `${base}, mỗi bộ ${sets[0].total_questions} câu` : base;
}

function EmptyBank() {
  return (
    <div className="rounded-xl border border-border bg-card px-6 py-10 text-center shadow-sm">
      <p className="mb-2 font-serif text-xl font-light tracking-tight text-foreground">
        Ngân hàng đề đang được cập nhật
      </p>
      <p className="mx-auto max-w-md text-sm font-light text-muted-foreground">
        Bộ đề trắc nghiệm mới đang được nhóm biên soạn hoàn thiện. Trong lúc chờ, bạn vẫn có thể hỏi
        trợ lý AI hoặc xem lại Vở ghi của mình.
      </p>
      <div className="mt-5 flex flex-wrap justify-center gap-2">
        <Button asChild className="rounded-full">
          <Link href="/chat">Hỏi trợ lý AI</Link>
        </Button>
        <Button asChild variant="outline" className="rounded-full">
          <Link href="/notes">Mở Vở ghi</Link>
        </Button>
      </div>
    </div>
  );
}

// B8-1: Separate section for practice quizzes generated from study notes. Completely independent
// from the curated question bank and never mixed into Dashboard quiz stats.
function NoteQuizzesSection() {
  const [quizzes, setQuizzes] = useState<NoteQuizSummary[] | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [deleteError, setDeleteError] = useState<string | null>(null);
  const [openModal, setOpenModal] = useState<{ noteId: string; quizId: string; opener: HTMLElement | null } | null>(null);

  const loadQuizzes = useCallback((): void => {
    setLoadError(null);
    setQuizzes(null);
    getAllNoteQuizzes()
      .then(setQuizzes)
      .catch((error: unknown) => {
        const status = error instanceof ApiError ? error.status : null;
        setLoadError(noteQuizErrorMessage(status, apiErrorCode(error)));
      });
  }, []);

  useEffect(() => {
    loadQuizzes();
  }, [loadQuizzes]);

  async function handleDelete(quiz: NoteQuizSummary): Promise<void> {
    if (quizzes === null) {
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
      await deleteNoteQuiz(quiz.note_id, quiz.id);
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
      data-testid="quiz-note-section"
      aria-labelledby="quiz-note-heading"
      className="mt-10 border-t border-rule pt-8"
    >
      <div className="mb-5 flex flex-wrap items-end justify-between gap-3">
        <div className="min-w-0">
          <h2 id="quiz-note-heading" className="font-serif text-2xl font-light tracking-tight text-foreground">
            Ôn tập từ Vở ghi
          </h2>
          <p className="mt-1 flex items-center gap-1.5 text-xs text-muted-foreground">
            <Sparkles className="h-3.5 w-3.5 shrink-0 text-accent" aria-hidden="true" />
            <span>{NOTE_QUIZ_AI_LABEL}</span>
          </p>
        </div>
        <Button asChild variant="outline" size="sm" className="min-h-11 rounded-full sm:min-h-9">
          <Link href="/notes">Mở Vở ghi</Link>
        </Button>
      </div>

      {deleteError !== null ? <p className="mb-3 text-xs text-red-600">{deleteError}</p> : null}

      {loadError !== null ? (
        <div
          role="alert"
          data-testid="quiz-note-error"
          className="flex flex-wrap items-center justify-between gap-3 rounded-lg border border-red-200 bg-red-50 px-4 py-3 text-sm text-red-700"
        >
          <div className="flex min-w-0 flex-1 items-start gap-2">
            <AlertCircle className="mt-0.5 h-4 w-4 shrink-0" aria-hidden="true" />
            <span className="break-words">{loadError}</span>
          </div>
          <Button type="button" variant="outline" size="sm" onClick={loadQuizzes}>
            Thử lại
          </Button>
        </div>
      ) : null}

      {quizzes === null && loadError === null ? (
        <div className="grid grid-cols-1 gap-4 md:grid-cols-2">
          {Array.from({ length: 2 }).map((_, index) => (
            <div key={index} className="h-32 animate-pulse rounded-xl border border-border bg-muted/60" />
          ))}
        </div>
      ) : null}

      {quizzes !== null && quizzes.length === 0 ? (
        <div
          data-testid="quiz-note-empty"
          className="flex flex-col items-center gap-3 rounded-xl border border-dashed border-border bg-card/60 px-6 py-8 text-center"
        >
          <BookOpen className="h-7 w-7 text-muted-foreground" strokeWidth={1.4} aria-hidden="true" />
          <p className="max-w-md text-sm font-light text-muted-foreground">
            Bạn chưa có bộ câu hỏi nào từ Vở ghi. Hãy mở một ghi chú có nêu Điều luật và bấm &quot;Tạo trắc nghiệm&quot; để bắt đầu ôn tập.
          </p>
          <Button asChild variant="outline" size="sm" className="rounded-full">
            <Link href="/notes">Đi tới Vở ghi</Link>
          </Button>
        </div>
      ) : null}

      {quizzes !== null && quizzes.length > 0 ? (
        <div data-testid="quiz-note-list" className="grid grid-cols-1 gap-4 md:grid-cols-2">
          {quizzes.map((quiz) => {
            const attempted = quiz.last_score !== null && quiz.last_total !== null;
            const citedPreview = quiz.cited_articles
              .slice(0, 4)
              .map((article) => `Điều ${article.dieu_number} ${article.document}`)
              .join(", ");
            return (
              <article
                key={quiz.id}
                data-testid="quiz-note-item"
                data-quiz-id={quiz.id}
                className={cn(
                  "flex min-w-0 flex-col justify-between gap-3 rounded-xl border p-4 shadow-sm",
                  attempted ? "border-accent/30 bg-accent/[0.06]" : "border-border bg-card"
                )}
              >
                <div className="flex items-start justify-between gap-2">
                  <div className="min-w-0">
                    <h3 className="break-words font-serif text-lg font-light tracking-tight text-foreground">
                      {formatQuizNoteTitle(quiz.note_title)}
                    </h3>
                    <p className="mt-1 text-xs text-muted-foreground">
                      {`${quiz.question_count} câu`}
                      {attempted ? ` · Điểm gần nhất: ${quiz.last_score}/${quiz.last_total}` : " · Chưa làm"}
                    </p>
                    <p className="mt-0.5 text-xs text-muted-foreground">
                      {`Tạo ${formatNoteQuizDateTime(quiz.created_at)}`}
                    </p>
                    {citedPreview.length > 0 ? (
                      <p className="mt-1.5 break-words text-xs text-foreground/75">
                        {`Căn cứ: ${citedPreview}${quiz.cited_articles.length > 4 ? "…" : ""}`}
                      </p>
                    ) : null}
                  </div>
                  <button
                    type="button"
                    data-testid="quiz-note-delete"
                    aria-label="Xóa bộ câu hỏi"
                    onClick={() => void handleDelete(quiz)}
                    className="flex h-11 w-11 shrink-0 items-center justify-center rounded-md text-muted-foreground transition-colors hover:bg-red-100 hover:text-red-600"
                  >
                    <Trash2 className="h-4 w-4" />
                  </button>
                </div>

                <div className="flex flex-wrap items-center gap-2 pt-1">
                  <Button
                    type="button"
                    size="sm"
                    variant={attempted ? "outline" : "default"}
                    data-testid="quiz-note-start"
                    onClick={(event) =>
                      setOpenModal({ noteId: quiz.note_id, quizId: quiz.id, opener: event.currentTarget })
                    }
                    className="min-h-11 rounded-full sm:min-h-9"
                  >
                    {attempted ? "Làm lại" : "Làm bài"}
                  </Button>
                  <Button asChild variant="ghost" size="sm" className="min-h-11 rounded-full sm:min-h-9">
                    <Link href={`/notes?id=${encodeURIComponent(quiz.note_id)}`}>Xem ghi chú</Link>
                  </Button>
                </div>
              </article>
            );
          })}
        </div>
      ) : null}

      {openModal !== null ? (
        <NoteQuizModal
          noteId={openModal.noteId}
          quizId={openModal.quizId}
          opener={openModal.opener}
          onClose={() => setOpenModal(null)}
          onSubmitted={handleSubmitted}
        />
      ) : null}
    </section>
  );
}

export default function QuizPage() {
  const [sets, setSets] = useState<QuizSetSummaryV2[] | null>(null);
  const [loadError, setLoadError] = useState(false);
  const noteQuizFeature = useNoteQuizFeature();

  useEffect(() => {
    loadSets();
  }, []);

  function loadSets(): void {
    setLoadError(false);
    setSets(null);
    getQuizSetsV2()
      .then(setSets)
      .catch(() => setLoadError(true));
  }

  return (
    <AuthenticatedLayout title="Trắc nghiệm">
      <div className="mx-auto max-w-5xl px-6 py-8">
        <div className="mb-6">
          <h1 className="mb-1.5 font-serif text-3xl font-light tracking-tight text-foreground">Trắc nghiệm</h1>
          {sets === null || sets.length > 0 ? (
            <p className="text-sm font-light text-muted-foreground">
              {sets === null ? "Đang tải danh sách bộ đề..." : describeSets(sets)}
            </p>
          ) : null}
        </div>

        {loadError ? (
          <div className="flex items-center justify-between rounded-lg border border-red-200 bg-red-50 px-4 py-3 text-sm text-red-700">
            <span>Không tải được danh sách bộ đề.</span>
            <Button variant="outline" size="sm" onClick={loadSets}>
              Thử lại
            </Button>
          </div>
        ) : null}

        {sets === null && !loadError ? (
          <div className="grid grid-cols-2 gap-3 sm:grid-cols-3 md:grid-cols-4 lg:grid-cols-5">
            {Array.from({ length: 10 }).map((_, index) => (
              <div key={index} className="h-24 animate-pulse rounded-xl border border-border bg-muted/60" />
            ))}
          </div>
        ) : null}

        {sets !== null && sets.length === 0 ? <EmptyBank /> : null}

        {sets !== null && sets.length > 0 ? (
          <>
            <ProgressSummary sets={sets} />

            <div className="grid grid-cols-2 gap-3 sm:grid-cols-3 md:grid-cols-4 lg:grid-cols-5">
              {sets.map((set) => (
                <QuizSetCard key={set.quiz_set_id} set={set} />
              ))}
            </div>
          </>
        ) : null}

        {noteQuizFeature === "enabled" ? <NoteQuizzesSection /> : null}

        <p className="mt-10 text-center text-xs text-muted-foreground">
          Chỉ dành cho mục đích học tập · Không thay thế tư vấn pháp lý chuyên nghiệp
        </p>
      </div>
    </AuthenticatedLayout>
  );
}
