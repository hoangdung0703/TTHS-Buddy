"use client";

import Link from "next/link";
import { useCallback, useEffect, useState } from "react";

import { QuizRunner } from "@/components/quiz/QuizRunner";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { getQuizV2, submitQuizV2 } from "@/lib/api";
import type { QuizAnswer, QuizQuestion } from "@/lib/types";

interface QuizSetRunnerProps {
  quizSetId: number;
}

export function QuizSetRunner({ quizSetId }: QuizSetRunnerProps) {
  const [questions, setQuestions] = useState<QuizQuestion[] | null>(null);
  const [loadError, setLoadError] = useState(false);

  const loadQuestions = useCallback((): void => {
    setLoadError(false);
    setQuestions(null);
    getQuizV2(quizSetId)
      .then(setQuestions)
      .catch(() => setLoadError(true));
  }, [quizSetId]);

  useEffect(() => {
    loadQuestions();
  }, [loadQuestions]);

  const label = `Bộ đề ${String(quizSetId).padStart(2, "0")}`;

  async function handleSubmit(answers: QuizAnswer[]) {
    return submitQuizV2(quizSetId, answers);
  }

  return (
    <div className="mx-auto max-w-3xl space-y-6 px-6 py-8">
      <div className="flex items-center justify-between">
        <Link href="/quiz" className="text-sm text-muted-foreground hover:text-foreground">
          ← Chọn bộ đề khác
        </Link>
        <Badge variant="outline">{label}</Badge>
      </div>

      {loadError ? (
        <div className="flex items-center justify-between rounded-lg border border-red-200 bg-red-50 px-4 py-3 text-sm text-red-700">
          <span>Không tải được câu hỏi cho bộ đề này.</span>
          <Button variant="outline" size="sm" onClick={loadQuestions}>
            Thử lại
          </Button>
        </div>
      ) : null}

      {questions === null && !loadError ? (
        <div className="space-y-4">
          {Array.from({ length: 3 }).map((_, index) => (
            <div key={index} className="h-40 animate-pulse rounded-lg border border-border bg-muted/60" />
          ))}
        </div>
      ) : null}

      {questions !== null ? (
        <QuizRunner
          questions={questions}
          onSubmit={handleSubmit}
          onRetry={loadQuestions}
          radioNamePrefix={`set-${quizSetId}-`}
          secondaryAction={
            <Button variant="outline" className="min-h-11 flex-1" asChild>
              <Link href="/quiz">Chọn bộ khác</Link>
            </Button>
          }
        />
      ) : null}
    </div>
  );
}
