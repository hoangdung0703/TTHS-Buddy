"use client";

import { useEffect, useState } from "react";

import {
  getNoteQuizFeatureStatus,
  probeNoteQuizFeature,
  subscribeNoteQuizFeature,
  type TrialFeatureStatus
} from "@/lib/api";

// Whether B8-1 note-based practice quizzes (features.note_quiz) are enabled for the signed-in user.
// Cached in memory per user_id in api.ts; returns "unknown" while probing or signed out (hidden).
export function useNoteQuizFeature(): TrialFeatureStatus {
  const [status, setStatus] = useState<TrialFeatureStatus>(getNoteQuizFeatureStatus);

  useEffect(() => {
    let cancelled = false;
    const unsubscribe = subscribeNoteQuizFeature((next) => {
      if (!cancelled) {
        setStatus(next);
      }
    });
    void probeNoteQuizFeature().then((result) => {
      if (!cancelled) {
        setStatus(result);
      }
    });
    return () => {
      cancelled = true;
      unsubscribe();
    };
  }, []);

  return status;
}
