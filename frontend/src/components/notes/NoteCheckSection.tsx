"use client";

import { AlertCircle, CheckCircle2, Loader2, RefreshCw, Scale, Sparkles } from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";

import { ArticleModal } from "@/components/chat/ArticleModal";
import { CitationPill } from "@/components/chat/CitationPill";
import { Button } from "@/components/ui/button";
import { ApiError, apiErrorCode, getNoteCheck, runNoteCheck } from "@/lib/api";
import {
  formatNoteCheckDateTime,
  noteCheckErrorMessage,
  noteCheckFlagHeading,
  resolveNoteCheckCitation
} from "@/lib/noteCheck";
import type { Citation, NoteCheckFlag, NoteCheckResponse } from "@/lib/types";

interface NoteCheckSectionProps {
  // Null while creating a brand-new unsaved note.
  noteId: string | null;
  unsaved: boolean;
  unsavedReason: string | null;
  // Incremented whenever the student edits the note's title or content so a "fresh" result
  // transitions immediately to "stale" and hides old flags without calling POST /check.
  editRevision: number;
  onAskFlag: (flag: NoteCheckFlag) => void;
}

export function NoteCheckSection({
  noteId,
  unsaved,
  unsavedReason,
  editRevision,
  onAskFlag
}: NoteCheckSectionProps) {
  const [result, setResult] = useState<NoteCheckResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [isChecking, setIsChecking] = useState(false);
  const [runError, setRunError] = useState<string | null>(null);
  const [openArticle, setOpenArticle] = useState<{ citation: Citation; opener: HTMLElement } | null>(null);

  const requestRef = useRef(0);
  const activeNoteIdRef = useRef(noteId);
  activeNoteIdRef.current = noteId;
  const prevEditRevisionRef = useRef(editRevision);

  const loadCheck = useCallback((): void => {
    const requestId = ++requestRef.current;
    if (noteId === null) {
      setResult(null);
      setLoadError(null);
      setLoading(false);
      return;
    }
    setLoading(true);
    setLoadError(null);
    setResult(null);
    getNoteCheck(noteId)
      .then((data) => {
        if (requestId === requestRef.current) {
          setResult(data);
        }
      })
      .catch((error: unknown) => {
        if (requestId !== requestRef.current) {
          return;
        }
        // 404/405: note was deleted or feature is off on this backend.
        if (error instanceof ApiError && (error.status === 404 || error.status === 405)) {
          setResult(null);
          setLoadError(null);
          return;
        }
        const status = error instanceof ApiError ? error.status : null;
        setLoadError(noteCheckErrorMessage(status, apiErrorCode(error)));
      })
      .finally(() => {
        if (requestId === requestRef.current) {
          setLoading(false);
        }
      });
  }, [noteId]);

  useEffect(() => {
    setRunError(null);
    setIsChecking(false);
    setOpenArticle(null);
    prevEditRevisionRef.current = editRevision;
    loadCheck();
    // editRevision is handled separately below so editing does not trigger GET /check.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [loadCheck]);

  // Immediately mark a fresh check as stale and hide old flags as soon as the student edits the
  // note's title or content, so stale warnings are never shown against changed text.
  useEffect(() => {
    if (editRevision === prevEditRevisionRef.current) {
      return;
    }
    prevEditRevisionRef.current = editRevision;
    if (editRevision <= 0) {
      return;
    }
    setResult((current) => {
      if (current === null || current.status !== "fresh") {
        return current;
      }
      return { ...current, status: "stale", flags: [] };
    });
  }, [editRevision]);

  async function handleRunCheck(): Promise<void> {
    if (noteId === null || unsaved || isChecking) {
      return;
    }
    setIsChecking(true);
    setRunError(null);
    const activeNoteId = noteId;
    try {
      const checked = await runNoteCheck(activeNoteId);
      if (activeNoteIdRef.current !== activeNoteId) {
        return;
      }
      setResult(checked);
      setLoadError(null);
    } catch (error: unknown) {
      if (activeNoteIdRef.current === activeNoteId) {
        const status = error instanceof ApiError ? error.status : null;
        setRunError(noteCheckErrorMessage(status, apiErrorCode(error)));
      }
    } finally {
      if (activeNoteIdRef.current === activeNoteId) {
        setIsChecking(false);
      }
    }
  }

  const checkedTime = result?.checked_at ? formatNoteCheckDateTime(result.checked_at) : "";

  return (
    <section
      aria-label="Kiểm tra ghi chú với luật"
      data-testid="note-check-section"
      className="flex min-w-0 flex-col gap-4 rounded-xl border border-border bg-card p-5 shadow-sm"
    >
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0 flex-1">
          <h3 className="flex items-center gap-1.5 text-sm font-semibold text-foreground">
            <Scale className="h-4 w-4 shrink-0 text-primary" aria-hidden="true" />
            <span>Kiểm tra với luật</span>
          </h3>
          <p className="mt-1 text-xs font-light text-muted-foreground">
            Đối chiếu ghi chú với các Điều BLTTHS/BLHS được nhắc · chỉ mang tính gợi ý tham khảo
          </p>
        </div>

        <Button
          type="button"
          variant="outline"
          size="sm"
          data-testid="note-check-run"
          disabled={noteId === null || unsaved || isChecking}
          onClick={() => void handleRunCheck()}
          className="min-h-11 shrink-0 rounded-full sm:min-h-9"
        >
          {isChecking ? (
            <>
              <Loader2 className="h-4 w-4 animate-spin" aria-hidden="true" />
              Đang kiểm tra...
            </>
          ) : (
            "Kiểm tra với luật"
          )}
        </Button>
      </div>

      {unsaved && unsavedReason ? (
        <p data-testid="note-check-unsaved-hint" className="text-xs text-muted-foreground">
          {unsavedReason}
        </p>
      ) : null}

      {isChecking ? (
        <div
          role="status"
          data-testid="note-check-running"
          className="flex items-center gap-2 rounded-lg border border-border bg-background px-3 py-2.5 text-xs text-muted-foreground"
        >
          <Loader2 className="h-3.5 w-3.5 shrink-0 animate-spin text-primary" aria-hidden="true" />
          <span>Đang đối chiếu ghi chú với các Điều luật được nhắc (khoảng 2–5 giây)...</span>
        </div>
      ) : null}

      {runError !== null ? (
        <div
          role="alert"
          data-testid="note-check-error"
          className="flex items-start gap-2 rounded-lg border border-red-200 bg-red-50 px-3 py-2.5 text-xs text-red-700"
        >
          <AlertCircle className="mt-0.5 h-4 w-4 shrink-0" aria-hidden="true" />
          <span className="min-w-0 flex-1 break-words">{runError}</span>
        </div>
      ) : null}

      {noteId !== null ? (
        <>
          {loadError !== null ? (
            <div
              role="alert"
              data-testid="note-check-load-error"
              className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-red-200 bg-red-50 px-3 py-2 text-xs text-red-700"
            >
              <span className="min-w-0 flex-1 break-words">{loadError}</span>
              <Button type="button" variant="outline" size="sm" onClick={loadCheck}>
                Thử lại
              </Button>
            </div>
          ) : null}

          {loading && loadError === null ? (
            <div className="h-14 animate-pulse rounded-lg border border-border bg-muted/60" />
          ) : null}

          {!loading && result !== null && result.status === "none" ? (
            <p
              data-testid="note-check-none"
              className="rounded-lg border border-dashed border-border px-4 py-4 text-xs text-muted-foreground"
            >
              Bấm &quot;Kiểm tra với luật&quot; để đối chiếu ghi chú với các Điều BLTTHS/BLHS được nhắc tới.
            </p>
          ) : null}

          {!loading && result !== null && result.status === "stale" ? (
            <div
              data-testid="note-check-stale"
              className="flex items-start gap-2.5 rounded-lg border border-amber-200/80 bg-amber-50/50 px-3.5 py-3 text-xs text-amber-950"
            >
              <RefreshCw className="mt-0.5 h-3.5 w-3.5 shrink-0 text-amber-700" aria-hidden="true" />
              <span className="min-w-0 flex-1 break-words">
                Nội dung đã thay đổi sau lần kiểm tra gần nhất — bấm Kiểm tra với luật để cập nhật.
              </span>
            </div>
          ) : null}

          {!loading && result !== null && result.status === "fresh" && result.flags.length === 0 ? (
            <div
              data-testid="note-check-clean"
              className="flex items-start gap-2.5 rounded-lg border border-emerald-200/80 bg-emerald-50/50 px-3.5 py-3 text-xs text-emerald-950"
            >
              <CheckCircle2 className="mt-0.5 h-4 w-4 shrink-0 text-emerald-700" aria-hidden="true" />
              <div className="min-w-0 flex-1">
                <p className="break-words font-medium">
                  Chưa phát hiện điểm mâu thuẫn rõ ràng với các Điều luật được nhắc.
                </p>
                {checkedTime ? <p className="mt-0.5 text-emerald-900/75">{`Kiểm tra lúc ${checkedTime}`}</p> : null}
              </div>
            </div>
          ) : null}

          {!loading && result !== null && result.status === "fresh" && result.flags.length > 0 ? (
            <div className="flex min-w-0 flex-col gap-3">
              <p data-testid="note-check-summary" className="text-xs text-muted-foreground">
                {`Gợi ý đối chiếu · ${result.flags.length} điểm${checkedTime ? ` · Kiểm tra lúc ${checkedTime}` : ""}`}
              </p>
              <ul data-testid="note-check-flags" className="flex flex-col gap-3">
                {result.flags.map((flag, index) => {
                  const resolved = resolveNoteCheckCitation(
                    flag.source_document,
                    flag.dieu_number,
                    result.cited_articles
                  );
                  return (
                    <li
                      key={`${flag.source_document}-${flag.dieu_number}-${index}`}
                      data-testid="note-check-flag"
                      className="flex min-w-0 flex-col gap-2.5 rounded-lg border border-amber-200/90 bg-amber-50/40 p-3.5"
                    >
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <p
                          data-testid="note-check-flag-heading"
                          className="min-w-0 break-words text-sm font-semibold text-foreground"
                        >
                          {noteCheckFlagHeading(flag)}
                        </p>
                        {resolved !== null ? (
                          <CitationPill
                            citation={resolved.citation}
                            lawLabel={resolved.lawLabel}
                            onOpen={(citation, opener) => setOpenArticle({ citation, opener })}
                          />
                        ) : null}
                      </div>

                      <blockquote
                        data-testid="note-check-excerpt"
                        className="min-w-0 break-words border-l-2 border-amber-400/80 pl-3 text-xs italic leading-relaxed text-foreground/85"
                      >
                        {flag.note_excerpt}
                      </blockquote>

                      <p
                        data-testid="note-check-reason"
                        className="min-w-0 break-words text-xs leading-relaxed text-foreground/90"
                      >
                        {flag.brief_reason}
                      </p>

                      <Button
                        type="button"
                        variant="outline"
                        size="sm"
                        data-testid="note-check-ask"
                        onClick={() => onAskFlag(flag)}
                        className="min-h-11 self-start rounded-full sm:min-h-9"
                      >
                        <Sparkles className="h-3.5 w-3.5 shrink-0 text-accent" aria-hidden="true" />
                        Hỏi AI đối chiếu
                      </Button>
                    </li>
                  );
                })}
              </ul>
            </div>
          ) : null}
        </>
      ) : null}

      {openArticle !== null ? (
        <ArticleModal
          citation={openArticle.citation}
          opener={openArticle.opener}
          onClose={() => setOpenArticle(null)}
        />
      ) : null}
    </section>
  );
}
