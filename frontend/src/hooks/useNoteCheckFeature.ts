"use client";

import { useEffect, useState } from "react";

import {
  getNoteCheckFeatureStatus,
  probeNoteCheckFeature,
  subscribeNoteCheckFeature,
  type TrialFeatureStatus
} from "@/lib/api";

// Whether B7 note contradiction check (features.note_check) is enabled for the signed-in user.
// Shares the per-user /api/notes/config cache in api.ts with useNoteQuizFeature; returns "unknown"
// while probing or signed out (hidden).
export function useNoteCheckFeature(): TrialFeatureStatus {
  const [status, setStatus] = useState<TrialFeatureStatus>(getNoteCheckFeatureStatus);

  useEffect(() => {
    let cancelled = false;
    const unsubscribe = subscribeNoteCheckFeature((next) => {
      if (!cancelled) {
        setStatus(next);
      }
    });
    void probeNoteCheckFeature().then((result) => {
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
