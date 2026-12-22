"use client";

import { AlertCircle, CheckCircle2, XCircle } from "lucide-react";
import type { ReactNode } from "react";
import { useEffect, useState } from "react";

import { ArticleModal } from "@/components/chat/ArticleModal";
import { CitationPill } from "@/components/chat/CitationPill";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { resolveNoteQuizCitation } from "@/lib/noteQuiz";
import type { Citation, NoteCitedArticle, QuizAnswer } from "@/lib/types";

export interface QuizRunnerQuestion {
  question_id: string;
  question_text: string;
  mcq_options: string[];
  // Optional metadata for note quizzes; answer keys are never assumed before submit.
  source_document?: "BLTTHS" | "BLHS";
  dieu_number?: string;
}

export interface QuizRunnerResultItem {
  question_id: string;
  is_correct: boolean;
  mcq_correct: string;
  explanation: string | null;
  source_document?: "BLTTHS" | "BLHS";
  dieu_number?: string;
  evidence_quote?: string;
}

export interface QuizRunnerResult {
  score: number;
  total: number;
  results: QuizRunnerResultItem[];
  saved?: boolean;
}

interface QuizRunnerProps {
  questions: QuizRunnerQuestion[];
  onSubmit: (answers: QuizAnswer[]) => Promise<QuizRunnerResult>;
  onRetry: () => void;
  formatSubmitError?: (error: unknown) => string;
  // Rendered above the question list / results (e.g. AI disclaimer label for note quizzes).
  headerNotice?: ReactNode;
  // Optional cited articles metadata for resolving (source_document, dieu_number) chips to full text.
  citedArticles?: NoteCitedArticle[];
  // Optional second action next to "Làm lại" on the results screen.
  secondaryAction?: ReactNode;
  // Prefix for radio input `name` attributes so multiple runners never collide.
  radioNamePrefix?: string;
  onSubmitted?: (result: QuizRunnerResult) => void;
}

export function QuizRunner({
  questions,
  onSubmit,
  onRetry,
  formatSubmitError,
  headerNotice,
  citedArticles = [],
  secondaryAction,
  radioNamePrefix = "",
  onSubmitted
}: QuizRunnerProps) {
  const [selectedOptions, setSelectedOptions] = useState<Record<string, string>>({});
  const [result, setResult] = useState<QuizRunnerResult | null>(null);
  const [isSubmitting, setIsSubmitting] = useState(false);
  const [submitError, setSubmitError] = useState<string | null>(null);
  const [openArticle, setOpenArticle] = useState<{ citation: Citation; opener: HTMLElement } | null>(null);

  // Reset attempt state whenever a fresh set of questions is loaded (including on retry).
  useEffect(() => {
    setSelectedOptions({});
    setResult(null);
    setSubmitError(null);
    setOpenArticle(null);
  }, [questions]);

  const allAnswered =
    questions.length > 0 && questions.every((question) => selectedOptions[question.question_id] !== undefined);

  async function handleSubmit(): Promise<void> {
    if (questions.length === 0 || isSubmitting) {
      return;
    }
    setIsSubmitting(true);
    setSubmitError(null);
    const answers: QuizAnswer[] = questions.map((question) => ({
      question_id: question.question_id,
      selected_option: selectedOptions[question.question_id] ?? ""
    }));
    try {
      const response = await onSubmit(answers);
      setResult(response);
      onSubmitted?.(response);
    } catch (error) {
      setSubmitError(formatSubmitError ? formatSubmitError(error) : "Không thể chấm điểm lúc này. Vui lòng thử lại.");
    } finally {
      setIsSubmitting(false);
    }
  }

  function handleRetry(): void {
    setSelectedOptions({});
    setResult(null);
    setSubmitError(null);
    setOpenArticle(null);
    onRetry();
  }

  return (
    <div className="space-y-4">
      {headerNotice}

      {submitError !== null ? (
        <div
          role="alert"
          data-testid="quiz-submit-error"
          className="flex items-start gap-2 rounded-lg border border-red-200 bg-red-50 px-4 py-3 text-sm text-red-700"
        >
          <AlertCircle className="mt-0.5 h-4 w-4 shrink-0" />
          <span className="min-w-0 flex-1 break-words">{submitError}</span>
        </div>
      ) : null}

      {result === null
        ? questions.map((question, index) => (
            <Card key={question.question_id} data-testid="quiz-question-card">
              <CardHeader>
                <CardTitle>Câu {index + 1}</CardTitle>
                <p className="pt-1 break-words text-sm font-normal text-foreground">{question.question_text}</p>
              </CardHeader>
              <CardContent className="space-y-2">
                {question.mcq_options.map((option, optionIndex) => (
                  <label
                    key={`${question.question_id}-${optionIndex}`}
                    className="flex min-h-11 cursor-pointer items-start gap-3 rounded-md border border-border px-3 py-3 text-sm transition-colors hover:bg-accent/10"
                  >
                    <input
                      type="radio"
                      name={`${radioNamePrefix}${question.question_id}`}
                      checked={selectedOptions[question.question_id] === option}
                      onChange={() => setSelectedOptions((current) => ({ ...current, [question.question_id]: option }))}
                      className="mt-0.5 shrink-0"
                    />
                    <span className="min-w-0 break-words">{option}</span>
                  </label>
                ))}
              </CardContent>
            </Card>
          ))
        : null}

      {result === null ? (
        <Button
          type="button"
          data-testid="quiz-submit-button"
          className="w-full rounded-full"
          disabled={!allAnswered || isSubmitting}
          onClick={() => void handleSubmit()}
        >
          {isSubmitting ? "Đang chấm điểm..." : "Nộp bài"}
        </Button>
      ) : null}

      {result !== null ? (
        <div data-testid="quiz-result-summary" className="space-y-4">
          <Card className="border-accent/30 bg-accent/[0.06]">
            <CardHeader>
              <CardTitle>Kết quả</CardTitle>
            </CardHeader>
            <CardContent>
              <p data-testid="quiz-result-score" className="font-serif text-3xl font-normal text-foreground">
                {result.score}/{result.total}
              </p>
              <p className="text-sm text-muted-foreground">câu trả lời đúng</p>
            </CardContent>
          </Card>

          {/* The grade above is real either way; only storing it failed, so the attempt will not
              count towards progress or stats. Strictly === false: an older backend sends no
              field at all, which means saved. Resubmitting sends the same answers again. */}
          {result.saved === false ? (
            <div
              role="status"
              data-testid="quiz-unsaved-notice"
              className="flex flex-wrap items-center justify-between gap-3 rounded-lg border border-amber-200 bg-amber-50 px-4 py-3 text-sm text-amber-800"
            >
              <span>Chưa lưu được kết quả, bạn có thể nộp lại.</span>
              <Button variant="outline" size="sm" disabled={isSubmitting} onClick={() => void handleSubmit()}>
                {isSubmitting ? "Đang nộp lại..." : "Nộp lại"}
              </Button>
            </div>
          ) : null}

          {questions.map((question, index) => {
            const questionResult = result.results.find((item) => item.question_id === question.question_id);
            const isCorrect = questionResult?.is_correct ?? false;
            const sourceDoc = questionResult?.source_document ?? question.source_document;
            const dieuNum = questionResult?.dieu_number ?? question.dieu_number;
            const resolvedCitation =
              sourceDoc && dieuNum ? resolveNoteQuizCitation(sourceDoc, dieuNum, citedArticles) : null;

            return (
              <Card
                key={question.question_id}
                data-testid="quiz-result-card"
                data-correct={isCorrect ? "true" : "false"}
                className={
                  isCorrect
                    ? "border-l-4 border-l-emerald-800 bg-emerald-50"
                    : "border-l-4 border-l-red-700 bg-red-50"
                }
              >
                <CardHeader>
                  <div className="flex items-center gap-2">
                    {isCorrect ? (
                      <CheckCircle2 className="h-4 w-4 shrink-0 text-emerald-800" />
                    ) : (
                      <XCircle className="h-4 w-4 shrink-0 text-red-700" />
                    )}
                    <CardTitle>Câu {index + 1}</CardTitle>
                  </div>
                  <p className="pt-1 break-words text-sm font-normal text-foreground">{question.question_text}</p>
                </CardHeader>
                <CardContent className="space-y-2 text-sm">
                  <p className={isCorrect ? "break-words text-muted-foreground" : "break-words text-red-700"}>
                    Bạn chọn:{" "}
                    <span className={isCorrect ? "text-foreground" : "font-medium text-red-700"}>
                      {selectedOptions[question.question_id]}
                    </span>
                  </p>
                  {!isCorrect ? (
                    <p className="break-words font-medium text-emerald-800">
                      Đáp án đúng: {questionResult?.mcq_correct}
                    </p>
                  ) : null}
                  {questionResult?.explanation ? (
                    <p className="break-words text-muted-foreground">{questionResult.explanation}</p>
                  ) : null}
                  {questionResult?.evidence_quote ? (
                    <blockquote className="break-words border-l-2 border-primary/25 pl-3 text-xs italic text-muted-foreground">
                      &ldquo;{questionResult.evidence_quote}&rdquo;
                    </blockquote>
                  ) : null}
                  {resolvedCitation !== null ? (
                    <div className="pt-1">
                      <CitationPill
                        citation={resolvedCitation.citation}
                        lawLabel={resolvedCitation.lawLabel}
                        onOpen={(citation, opener) => setOpenArticle({ citation, opener })}
                      />
                    </div>
                  ) : null}
                </CardContent>
              </Card>
            );
          })}

          <div className="flex flex-wrap gap-3">
            <Button type="button" variant="secondary" className="min-h-11 flex-1" onClick={handleRetry}>
              Làm lại
            </Button>
            {secondaryAction}
          </div>
        </div>
      ) : null}

      {openArticle !== null ? (
        <ArticleModal
          citation={openArticle.citation}
          opener={openArticle.opener}
          onClose={() => setOpenArticle(null)}
        />
      ) : null}
    </div>
  );
}
