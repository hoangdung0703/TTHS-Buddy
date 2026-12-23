"use client";

import { AlertCircle, ChevronDown, FileSearch, History, RotateCcw, Sparkles, Trash2 } from "lucide-react";
import { forwardRef, useCallback, useEffect, useImperativeHandle, useRef, useState } from "react";

import { CitationList } from "@/components/chat/CitationList";
import { FormattedAnswer } from "@/components/chat/FormattedAnswer";
import { Button } from "@/components/ui/button";
import { Textarea } from "@/components/ui/textarea";
import { useSlowRequestNotice } from "@/hooks/useSlowRequestNotice";
import {
  ApiError,
  apiErrorCode,
  askAboutPassage,
  deleteNoteAiHistoryItem,
  getNoteAiHistory,
  NOTES_QUESTION_MAX_CHARS,
  PASSAGE_MAX_CHARS
} from "@/lib/api";
import { SLOW_REQUEST_NOTICE } from "@/lib/serverWakeup";
import type { Citation, NoteAiHistoryItem } from "@/lib/types";

type AskScope = "selection" | "note";

interface AskTurn {
  id: string;
  scope: AskScope;
  passage: string;
  question: string;
  answer: string;
  citations: Citation[];
  contextUnavailable: boolean;
}

export interface NotesAskPanelHandle {
  // Called by the page when the student presses "Hỏi AI về đoạn này" or "Hỏi AI đối chiếu" on a
  // B7 flag card. A new passage starts a new conversation: follow-up questions are about the
  // passage they were asked against.
  loadPassage: (passage: string, initialQuestion?: string) => void;
}

// "Đối chiếu cả ghi chú" for the note shown on the page (docs/vo-ghi/API-CONTRACT.md 7). The
// server reads the SAVED note, so the page passes `enabled: false` while it is being edited.
export interface WholeNoteAsk {
  enabled: boolean;
  disabledReason: string | null;
  length: number;
  maxChars: number;
}

interface NotesAskPanelProps {
  // The note the questions are about; null while a new note is being written.
  noteId: string | null;
  wholeNote: WholeNoteAsk | null;
  // False when GET /api/notes/config said the history table is missing, or the backend is pre-v2.
  historyEnabled: boolean;
}

const WHOLE_NOTE_QUESTION = "Ghi chú này có đúng với luật không?";
export const NOTE_TOO_LONG_MESSAGE = (max: number) =>
  `Ghi chú dài quá ${max.toLocaleString("vi-VN")} ký tự. Hãy bôi đen phần muốn kiểm tra.`;

// How much of the passage each turn shows above its question - enough to recognise which
// selection the answer is about, not a second copy of the note.
const TURN_PASSAGE_PREVIEW_CHARS = 160;

function previewPassage(passage: string): string {
  const flat = passage.replace(/\s+/g, " ").trim();
  return flat.length > TURN_PASSAGE_PREVIEW_CHARS ? `${flat.slice(0, TURN_PASSAGE_PREVIEW_CHARS)}…` : flat;
}

function messageForError(error: unknown, noteAskMax: number): string {
  if (apiErrorCode(error) === "note_too_long") {
    return NOTE_TOO_LONG_MESSAGE(noteAskMax);
  }
  if (error instanceof ApiError) {
    if (error.status === 429) {
      return "Bạn đã hỏi 10 lần trong một phút. Đợi một chút rồi hỏi tiếp nhé.";
    }
    if (error.status === 422) {
      return `Đoạn chọn tối đa ${PASSAGE_MAX_CHARS.toLocaleString("vi-VN")} ký tự, câu hỏi tối đa ${NOTES_QUESTION_MAX_CHARS.toLocaleString("vi-VN")} ký tự.`;
    }
    if (error.status === 401) {
      return "Phiên đăng nhập đã hết hạn. Bạn tải lại trang và đăng nhập lại nhé.";
    }
    if (error.status === 404) {
      return "Không tìm thấy ghi chú này, có thể nó đã bị xóa.";
    }
  }
  return "Không thể lấy câu trả lời, vui lòng thử lại.";
}

function formatHistoryTime(value: string): string {
  return new Date(value).toLocaleString("vi-VN", { day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit" });
}

let turnCounter = 0;
function createTurnId(): string {
  turnCounter += 1;
  return `ask-${Date.now()}-${turnCounter}`;
}

type HistoryState = { status: "hidden" } | { status: "loading" } | { status: "error" } | { status: "ready"; items: NoteAiHistoryItem[] };

// The AI history of one note: what was asked and the answer as it was shown (after Rule 9). A
// backend without the table answers available:false (or, before v2, has no route): the section is
// then simply not shown.
function useNoteAiHistory(noteId: string | null, enabled: boolean) {
  const [state, setState] = useState<HistoryState>({ status: "hidden" });
  const requestRef = useRef(0);

  const reload = useCallback(async (): Promise<void> => {
    const requestId = ++requestRef.current;
    if (noteId === null || !enabled) {
      setState({ status: "hidden" });
      return;
    }
    try {
      const history = await getNoteAiHistory(noteId);
      if (requestId !== requestRef.current) return;
      setState(history.available ? { status: "ready", items: history.items } : { status: "hidden" });
    } catch (error) {
      if (requestId !== requestRef.current) return;
      // 404/405/422: a backend older than this route. Not an error the student can act on.
      const missingRoute = error instanceof ApiError && [404, 405, 422].includes(error.status);
      setState(missingRoute ? { status: "hidden" } : { status: "error" });
    }
  }, [noteId, enabled]);

  useEffect(() => {
    setState(noteId !== null && enabled ? { status: "loading" } : { status: "hidden" });
    void reload();
  }, [noteId, enabled, reload]);

  return { state, setState, reload };
}

export const NotesAskPanel = forwardRef<NotesAskPanelHandle, NotesAskPanelProps>(function NotesAskPanel(
  { noteId, wholeNote, historyEnabled },
  ref
) {
  // Folded by default below lg (the panel sits under the note there); open on wider screens. Decided
  // after mount, so the server render and the first client render agree.
  const [expanded, setExpanded] = useState(false);
  const [scope, setScope] = useState<AskScope>("selection");
  const [passage, setPassage] = useState("");
  const [question, setQuestion] = useState("");
  const [turns, setTurns] = useState<AskTurn[]>([]);
  // The turn being answered right now, rendered live as answer_delta events arrive.
  const [pendingTurn, setPendingTurn] = useState<AskTurn | null>(null);
  const [conversationId, setConversationId] = useState<string | null>(null);
  const [isSending, setIsSending] = useState(false);
  const [statusMessage, setStatusMessage] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [lastFailedQuestion, setLastFailedQuestion] = useState<string | null>(null);
  const [openHistoryId, setOpenHistoryId] = useState<string | null>(null);
  const [historyError, setHistoryError] = useState<string | null>(null);
  const slowRequest = useSlowRequestNotice();
  const panelRef = useRef<HTMLElement>(null);
  const questionRef = useRef<HTMLTextAreaElement>(null);
  const history = useNoteAiHistory(noteId, historyEnabled);
  const noteAskMax = wholeNote?.maxChars ?? PASSAGE_MAX_CHARS;
  const wholeNoteTooLong = wholeNote !== null && wholeNote.length > wholeNote.maxChars;

  useEffect(() => {
    setExpanded(window.matchMedia("(min-width: 1024px)").matches);
  }, []);

  function reveal(): void {
    setExpanded(true);
    // Below lg the panel sits under the note, so bring it into view before focusing. The question
    // box only exists once the panel is open: focus on the next frame.
    requestAnimationFrame(() => {
      panelRef.current?.scrollIntoView({ behavior: "smooth", block: "start" });
      questionRef.current?.focus({ preventScroll: true });
    });
  }

  useImperativeHandle(ref, () => ({
    loadPassage: (nextPassage: string, initialQuestion?: string) => {
      setScope("selection");
      setPassage(nextPassage);
      if (initialQuestion !== undefined) {
        setQuestion(initialQuestion);
      }
      setTurns([]);
      setConversationId(null);
      setError(null);
      setLastFailedQuestion(null);
      reveal();
    }
  }));

  const passageLength = passage.length;
  const passageTooLong = passageLength > PASSAGE_MAX_CHARS;
  const hasSubject = scope === "note" || passage.trim().length > 0;
  const canSend = !isSending && hasSubject && (scope === "note" || !passageTooLong) && question.trim().length > 0;

  async function send(questionText: string, sendScope: AskScope, sendConversationId: string | null): Promise<void> {
    const trimmed = questionText.trim();
    if (isSending || trimmed.length === 0) {
      return;
    }
    if (sendScope === "selection" && (passage.trim().length === 0 || passageTooLong)) {
      return;
    }
    if (sendScope === "note" && (noteId === null || wholeNoteTooLong)) {
      if (wholeNoteTooLong) setError(NOTE_TOO_LONG_MESSAGE(noteAskMax));
      return;
    }

    setIsSending(true);
    setError(null);
    setLastFailedQuestion(null);
    setStatusMessage(null);
    slowRequest.start();

    const turn: AskTurn = {
      id: createTurnId(),
      scope: sendScope,
      passage: sendScope === "note" ? "" : passage,
      question: trimmed,
      answer: "",
      citations: [],
      contextUnavailable: false
    };
    let answered = false;
    let failed = false;

    try {
      await askAboutPassage(
        turn.passage,
        trimmed,
        sendConversationId,
        {
          onStatus: (event) => {
            slowRequest.stop();
            setStatusMessage(event.message);
          },
          onDelta: (event) => {
            slowRequest.stop();
            setStatusMessage(null);
            answered = true;
            turn.answer += event.delta;
            setPendingTurn({ ...turn });
          },
          onCitations: (event) => {
            setConversationId(event.conversation_id);
            turn.citations = event.citations;
            turn.contextUnavailable = event.context_unavailable === true;
            setPendingTurn({ ...turn });
          },
          onError: (event) => {
            failed = true;
            setError(event.message);
          }
        },
        { noteId, scope: sendScope }
      );
      if (answered && !failed) {
        setTurns((current) => [...current, { ...turn }]);
        setQuestion("");
        // The history entry is written once the stream is done (contract 8).
        void history.reload();
      } else if (!failed) {
        failed = true;
        setError("Không nhận được câu trả lời, vui lòng thử lại.");
      }
    } catch (askError) {
      failed = true;
      setError(messageForError(askError, noteAskMax));
    } finally {
      if (failed) {
        setLastFailedQuestion(trimmed);
      }
      setPendingTurn(null);
      setIsSending(false);
      setStatusMessage(null);
      slowRequest.stop();
    }
  }

  function handleSubmit(event: React.FormEvent): void {
    event.preventDefault();
    void send(question, scope, conversationId);
  }

  function resetConversation(): void {
    setTurns([]);
    setConversationId(null);
    setError(null);
    setLastFailedQuestion(null);
  }

  // One press: a new conversation about the whole saved note, with the standard question.
  function checkWholeNote(): void {
    if (wholeNote === null || !wholeNote.enabled || isSending) {
      return;
    }
    setScope("note");
    setPassage("");
    setTurns([]);
    setConversationId(null);
    setLastFailedQuestion(null);
    if (wholeNoteTooLong) {
      setError(NOTE_TOO_LONG_MESSAGE(noteAskMax));
      return;
    }
    void send(WHOLE_NOTE_QUESTION, "note", null);
  }

  async function removeHistoryItem(item: NoteAiHistoryItem): Promise<void> {
    if (noteId === null || history.state.status !== "ready") {
      return;
    }
    if (!window.confirm("Xóa mục này khỏi lịch sử hỏi AI?")) {
      return;
    }
    const previous = history.state.items;
    setHistoryError(null);
    history.setState({ status: "ready", items: previous.filter((entry) => entry.id !== item.id) });
    try {
      await deleteNoteAiHistoryItem(noteId, item.id);
    } catch (deleteError) {
      // Already gone server-side: the list is right as it is now.
      if (deleteError instanceof ApiError && deleteError.status === 404) {
        return;
      }
      history.setState({ status: "ready", items: previous });
      setHistoryError("Không xóa được mục này. Vui lòng thử lại.");
    }
  }

  const showConversation = scope === "note" ? turns.length > 0 || isSending || error !== null : passage.length > 0;

  return (
    <section
      ref={panelRef}
      aria-label="Hỏi AI về ghi chú"
      data-testid="notes-ask-panel"
      data-expanded={expanded ? "true" : "false"}
      className="flex min-w-0 scroll-mt-20 flex-col gap-4 rounded-xl border border-primary/[0.08] bg-card p-5 shadow-[0_2px_20px_rgba(30,36,96,0.05)]"
    >
      <div className="flex items-start justify-between gap-3">
        <button
          type="button"
          data-testid="notes-ask-toggle"
          aria-expanded={expanded}
          aria-controls="notes-ask-body"
          onClick={() => setExpanded((value) => !value)}
          className="-m-1 flex min-h-11 min-w-0 flex-1 items-start gap-2 rounded-md p-1 text-left"
        >
          <span className="min-w-0">
            <span className="flex items-center gap-1.5 text-sm font-semibold text-foreground">
              <Sparkles className="h-4 w-4 shrink-0 text-accent" />
              Hỏi AI về ghi chú
            </span>
            <span className="mt-1 block text-xs font-light text-muted-foreground">
              AI giải thích, đối chiếu với điều luật và gợi ý chỗ cần sửa, không viết lại hộ bạn.
            </span>
          </span>
          <ChevronDown className={`ml-auto mt-0.5 h-4 w-4 shrink-0 text-muted-foreground transition-transform ${expanded ? "rotate-180" : ""}`} />
        </button>
        {expanded && turns.length > 0 ? (
          <button
            type="button"
            onClick={resetConversation}
            disabled={isSending}
            className="flex shrink-0 items-center gap-1 rounded-md px-2 py-1 text-xs text-muted-foreground transition-colors hover:bg-accent/15 hover:text-foreground disabled:opacity-50"
          >
            <RotateCcw className="h-3.5 w-3.5" />
            Hỏi lại từ đầu
          </button>
        ) : null}
      </div>

      {/* Kept in the DOM while folded (class, not unmount), so an answer in progress survives. */}
      <div id="notes-ask-body" data-testid="notes-ask-body" className={expanded ? "flex min-w-0 flex-col gap-4" : "hidden"}>
        {wholeNote !== null ? (
          <div className="flex flex-col gap-1.5">
            <Button
              type="button"
              variant="outline"
              size="sm"
              data-testid="notes-ask-whole-note"
              onClick={checkWholeNote}
              disabled={!wholeNote.enabled || wholeNoteTooLong || isSending}
              className="self-start rounded-full"
            >
              <FileSearch className="h-4 w-4" />
              Đối chiếu cả ghi chú
            </Button>
            {wholeNoteTooLong ? (
              <p data-testid="notes-ask-note-too-long" className="text-xs text-red-600">
                {NOTE_TOO_LONG_MESSAGE(noteAskMax)}
              </p>
            ) : !wholeNote.enabled && wholeNote.disabledReason ? (
              <p className="text-xs text-muted-foreground">{wholeNote.disabledReason}</p>
            ) : null}
          </div>
        ) : null}

        {!showConversation ? (
          <p data-testid="notes-ask-empty" className="rounded-lg border border-dashed border-border px-4 py-6 text-center text-sm text-muted-foreground">
            Bôi chọn một đoạn trong ghi chú, rồi bấm &quot;Hỏi AI về đoạn này&quot;.
          </p>
        ) : (
          <>
            {[...turns, ...(pendingTurn ? [pendingTurn] : [])].map((turn) => (
              <article key={turn.id} data-testid="notes-ask-turn" data-scope={turn.scope} className="flex min-w-0 flex-col gap-2 border-b border-border pb-4 last:border-b-0">
                <blockquote className="break-words border-l-2 border-accent/60 pl-3 text-xs italic text-muted-foreground">
                  {turn.scope === "note" ? "Cả ghi chú (bản đã lưu)" : previewPassage(turn.passage)}
                </blockquote>
                <p className="break-words text-sm font-medium text-foreground">{turn.question}</p>
                {turn.contextUnavailable ? (
                  <p data-testid="notes-context-unavailable" className="text-xs italic text-muted-foreground">
                    Các câu hỏi trước về đoạn này tạm thời không đọc được, câu trả lời có thể thiếu ngữ cảnh.
                  </p>
                ) : null}
                <div className="min-w-0 break-words text-sm">
                  <FormattedAnswer text={turn.answer} />
                </div>
                <CitationList citations={turn.citations} />
              </article>
            ))}

            <form onSubmit={handleSubmit} className="flex flex-col gap-2">
              {scope === "selection" ? (
                <>
                  <label htmlFor="notes-ask-passage" className="text-xs font-medium text-muted-foreground">
                    Đoạn bạn chọn
                  </label>
                  <Textarea
                    id="notes-ask-passage"
                    data-testid="notes-ask-passage"
                    value={passage}
                    onChange={(event) => setPassage(event.target.value)}
                    disabled={isSending || turns.length > 0}
                    className="min-h-[96px] resize-y break-words text-xs leading-relaxed"
                  />
                  <p
                    data-testid="notes-ask-counter"
                    className={`text-right text-xs tabular-nums ${passageTooLong ? "font-medium text-red-600" : "text-muted-foreground"}`}
                  >
                    {passageLength.toLocaleString("vi-VN")}/{PASSAGE_MAX_CHARS.toLocaleString("vi-VN")} ký tự
                  </p>
                  {passageTooLong ? (
                    <p data-testid="notes-ask-too-long" className="text-xs text-red-600">
                      Đoạn chọn dài quá {PASSAGE_MAX_CHARS.toLocaleString("vi-VN")} ký tự. Hãy chọn đoạn ngắn hơn hoặc xóa bớt phần không cần hỏi.
                    </p>
                  ) : null}
                </>
              ) : null}

              <label htmlFor="notes-ask-question" className="mt-1 text-xs font-medium text-muted-foreground">
                {turns.length > 0 ? (scope === "note" ? "Hỏi tiếp về ghi chú này" : "Hỏi tiếp về đoạn này") : "Câu hỏi của bạn"}
              </label>
              <Textarea
                id="notes-ask-question"
                ref={questionRef}
                data-testid="notes-ask-question"
                value={question}
                onChange={(event) => setQuestion(event.target.value)}
                onKeyDown={(event) => {
                  if (event.key === "Enter" && !event.shiftKey && !event.nativeEvent.isComposing) {
                    event.preventDefault();
                    void send(question, scope, conversationId);
                  }
                }}
                placeholder="Ví dụ: Đoạn này mình ghi có đúng với luật không?"
                maxLength={NOTES_QUESTION_MAX_CHARS}
                disabled={isSending}
                className="min-h-[72px] resize-y"
              />
              <Button type="submit" size="sm" disabled={!canSend} className="self-end rounded-full">
                {isSending ? "Đang hỏi..." : "Hỏi AI"}
              </Button>
            </form>
          </>
        )}

        {isSending && pendingTurn === null ? (
          <div data-testid="notes-ask-status" className="flex items-center gap-2 rounded-lg border border-border bg-background px-3 py-2 text-xs text-muted-foreground">
            <span className="flex gap-1">
              <span className="h-1.5 w-1.5 animate-pulse rounded-full bg-muted-foreground" />
              <span className="h-1.5 w-1.5 animate-pulse rounded-full bg-muted-foreground [animation-delay:150ms]" />
              <span className="h-1.5 w-1.5 animate-pulse rounded-full bg-muted-foreground [animation-delay:300ms]" />
            </span>
            {statusMessage ?? "TTHS Buddy đang soạn câu trả lời..."}
          </div>
        ) : null}

        {isSending && slowRequest.isSlow ? (
          <p data-testid="notes-ask-slow" className="rounded-lg border border-border bg-muted/40 px-3 py-2 text-xs text-muted-foreground">
            {SLOW_REQUEST_NOTICE}
          </p>
        ) : null}

        {error !== null ? (
          <div data-testid="notes-ask-error" className="flex flex-wrap items-center gap-2 rounded-lg border border-red-200 bg-red-50 px-3 py-2 text-xs text-red-700">
            <AlertCircle className="h-4 w-4 shrink-0" />
            <span className="min-w-0 flex-1 break-words">{error}</span>
            {lastFailedQuestion !== null && !wholeNoteTooLong ? (
              <Button variant="outline" size="sm" onClick={() => void send(lastFailedQuestion, scope, conversationId)} disabled={isSending}>
                Thử lại
              </Button>
            ) : null}
          </div>
        ) : null}

        {history.state.status === "error" ? (
          <div data-testid="notes-history-error" className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-red-200 bg-red-50 px-3 py-2 text-xs text-red-700">
            <span>Không tải được lịch sử hỏi AI.</span>
            <Button variant="outline" size="sm" onClick={() => void history.reload()}>
              Thử lại
            </Button>
          </div>
        ) : null}

        {history.state.status === "ready" ? (
          <div data-testid="notes-history" className="flex min-w-0 flex-col gap-2 border-t border-border pt-4">
            <h3 className="flex items-center gap-1.5 text-xs font-semibold uppercase tracking-wide text-muted-foreground">
              <History className="h-3.5 w-3.5" />
              Lịch sử hỏi AI · {history.state.items.length}
            </h3>
            {historyError !== null ? <p className="text-xs text-red-600">{historyError}</p> : null}
            {history.state.items.length === 0 ? (
              <p data-testid="notes-history-empty" className="text-xs text-muted-foreground">
                Chưa có câu hỏi nào về ghi chú này.
              </p>
            ) : (
              <ul className="flex flex-col gap-2">
                {history.state.items.map((item) => {
                  const isOpen = openHistoryId === item.id;
                  return (
                    <li key={item.id} data-testid="notes-history-item" className="min-w-0 rounded-lg border border-border bg-background">
                      <div className="flex items-start gap-1">
                        <button
                          type="button"
                          aria-expanded={isOpen}
                          onClick={() => setOpenHistoryId(isOpen ? null : item.id)}
                          className="flex min-h-11 min-w-0 flex-1 flex-col items-start gap-0.5 px-3 py-2 text-left"
                        >
                          <span className="text-[0.7rem] text-muted-foreground">
                            {item.scope === "note" ? "Cả ghi chú" : "Một đoạn"} · {formatHistoryTime(item.created_at)}
                          </span>
                          <span className="w-full break-words text-sm font-medium text-foreground">{item.question}</span>
                        </button>
                        <button
                          type="button"
                          aria-label="Xóa mục lịch sử"
                          onClick={() => void removeHistoryItem(item)}
                          className="flex h-11 w-11 shrink-0 items-center justify-center rounded-md text-muted-foreground transition-colors hover:bg-red-100 hover:text-red-600"
                        >
                          <Trash2 className="h-3.5 w-3.5" />
                        </button>
                      </div>
                      {isOpen ? (
                        <div data-testid="notes-history-answer" className="min-w-0 break-words border-t border-border px-3 pb-3 pt-2 text-sm">
                          <FormattedAnswer text={item.answer} />
                          <CitationList citations={item.citations} />
                        </div>
                      ) : null}
                    </li>
                  );
                })}
              </ul>
            )}
          </div>
        ) : null}
      </div>
    </section>
  );
});
