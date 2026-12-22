"use client";

import { ArrowLeft, Hash, NotebookPen, Pencil, Plus, Search, Sparkles, Trash2 } from "lucide-react";
import Link from "next/link";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { Suspense, useCallback, useEffect, useMemo, useRef, useState } from "react";

import { ArticleModal } from "@/components/chat/ArticleModal";
import { CitationPill } from "@/components/chat/CitationPill";
import { AuthenticatedLayout } from "@/components/layout/AuthenticatedLayout";
import { NoteQuizSection } from "@/components/notes/NoteQuizSection";
import { NotesAskPanel, type NotesAskPanelHandle, type WholeNoteAsk } from "@/components/notes/NotesAskPanel";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Textarea } from "@/components/ui/textarea";
import { analyzeNote, ApiError, apiErrorCode, createNote, deleteNote, getNote, getNotes, getNotesConfig, PASSAGE_MAX_CHARS, updateNote } from "@/lib/api";
import { isNoteQuizEnabled } from "@/lib/noteQuiz";
import { chapterLabel, chapterLabelFor, citedToCitation, displayTitle, noteAskLength, noteMatchesQuery } from "@/lib/notesText";
import type { Citation, Note, NoteChapter, NoteCitedArticle, NotesConfig, NoteUpsertRequest } from "@/lib/types";
import { cn } from "@/lib/utils";

interface NoteFormState {
  title: string;
  content: string;
  tag: string;
  chapter: string;
}

// What this backend can do (docs/vo-ghi/API-CONTRACT.md 1). "legacy" = a backend older than v2 (no
// /api/notes/config): no chương, no Điều chips, no history, search filtered here.
type Capabilities =
  | { kind: "loading" }
  | { kind: "legacy" }
  | { kind: "v2"; config: NotesConfig };

const PAGE_SIZE = 50;
const SEARCH_DEBOUNCE_MS = 300;
// Contract 6: analyze unsaved text with a debounce, well under its 60/min limit.
const ANALYZE_DEBOUNCE_MS = 800;

function formatUpdatedAt(updatedAt: string): string {
  return new Date(updatedAt).toLocaleString("vi-VN", {
    day: "2-digit",
    month: "2-digit",
    year: "numeric",
    hour: "2-digit",
    minute: "2-digit"
  });
}

function formatListDate(updatedAt: string): string {
  return new Date(updatedAt).toLocaleDateString("vi-VN", { day: "2-digit", month: "2-digit", year: "numeric" });
}

// The chips of the BLTTHS/BLHS Điều a note names (contract 2), each opening the full text.
function CitedArticles({ articles, testId }: { articles: NoteCitedArticle[]; testId: string }) {
  const [open, setOpen] = useState<{ citation: Citation; opener: HTMLElement } | null>(null);
  if (articles.length === 0) {
    return null;
  }
  return (
    <div data-testid={testId} className="flex min-w-0 flex-col gap-2">
      <p className="text-xs font-medium text-muted-foreground">Điều nhắc tới · {articles.length}</p>
      <div className="flex flex-wrap gap-2">
        {articles.map((article) => (
          <CitationPill
            key={`${article.document}-${article.dieu_number}`}
            citation={citedToCitation(article)}
            lawLabel={article.document}
            onOpen={(citation, opener) => setOpen({ citation, opener })}
          />
        ))}
      </div>
      {open !== null ? <ArticleModal citation={open.citation} opener={open.opener} onClose={() => setOpen(null)} /> : null}
    </div>
  );
}

function ChapterSelect({
  id,
  value,
  onChange,
  chapters,
  includeAll,
  ariaLabel,
  className
}: {
  id?: string;
  value: string;
  onChange: (value: string) => void;
  chapters: NoteChapter[];
  includeAll: boolean;
  ariaLabel?: string;
  className?: string;
}) {
  return (
    <select
      id={id}
      aria-label={ariaLabel}
      value={value}
      onChange={(event) => onChange(event.target.value)}
      className={cn(
        "h-10 w-full min-w-0 rounded-md border border-border bg-background px-2 text-sm text-foreground outline-none focus-visible:border-ring focus-visible:ring-2 focus-visible:ring-ring/40",
        className
      )}
    >
      {includeAll ? <option value="">Tất cả chương</option> : null}
      {/* The filter's "none" = notes without a chương (contract 3); in the editor "" = no chương. */}
      <option value={includeAll ? "none" : ""}>Chưa xếp chương</option>
      {chapters.map((chapter) => (
        <option key={chapter.number} value={chapter.number}>
          {chapterLabel(chapter)}
        </option>
      ))}
    </select>
  );
}

// Editor for a new note and for an existing one: explicit save, as before v2. editingNoteId=null ->
// POST, otherwise PUT /api/notes/{id}. With v2 it also picks the chương and shows the Điều the
// unsaved text names (POST /api/notes/analyze), with the suggested chương as a one-tap hint.
function NoteForm({
  editingNoteId,
  initial,
  initialCited,
  capabilities,
  onCancel,
  onSaved
}: {
  editingNoteId: string | null;
  initial: NoteFormState;
  initialCited: { cited_articles: NoteCitedArticle[] | null; suggested_chapter: string | null };
  capabilities: Capabilities;
  onCancel: () => void;
  onSaved: (note: Note) => void;
}) {
  const [form, setForm] = useState<NoteFormState>(initial);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [analysis, setAnalysis] = useState(initialCited);
  const config = capabilities.kind === "v2" ? capabilities.config : null;
  const chapters = config?.features.chapters ? config.chapters : [];
  // A chương is only kept once migration 0015 is in (contract 0): no picker before that.
  const chapterEnabled = config !== null && config.features.note_fields && chapters.length > 0;
  const canAnalyze = config !== null && config.features.chapters;
  const contentMax = config?.limits.content_max_chars ?? 20000;

  useEffect(() => {
    if (!canAnalyze) {
      return;
    }
    const content = form.content.trim();
    if (content.length === 0) {
      setAnalysis({ cited_articles: [], suggested_chapter: null });
      return;
    }
    if (content === initial.content.trim() && form.title.trim() === initial.title.trim()) {
      setAnalysis(initialCited);
      return;
    }
    let cancelled = false;
    const timer = window.setTimeout(() => {
      analyzeNote(form.title.trim() || null, content)
        .then((result) => {
          if (!cancelled) setAnalysis(result);
        })
        .catch(() => {
          // Only a hint: keep what is on screen.
        });
    }, ANALYZE_DEBOUNCE_MS);
    return () => {
      cancelled = true;
      window.clearTimeout(timer);
    };
    // initial/initialCited are fixed for the life of the form (it is keyed by note).
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [form.content, form.title, canAnalyze]);

  async function handleSubmit(event: React.FormEvent): Promise<void> {
    event.preventDefault();
    const content = form.content.trim();
    if (content.length === 0) {
      setError("Nội dung ghi chú không được để trống.");
      return;
    }

    setSaving(true);
    setError(null);

    const payload: NoteUpsertRequest = {
      title: form.title.trim() || null,
      content,
      tag: form.tag.trim() || null
    };
    // Without the picker the field is left out, so a PUT keeps the stored chương (contract 5).
    if (chapterEnabled) {
      payload.chapter = form.chapter || null;
    }

    try {
      const saved = editingNoteId !== null ? await updateNote(editingNoteId, payload) : await createNote(payload);
      onSaved(saved);
    } catch (saveError) {
      setError(
        apiErrorCode(saveError) === "invalid_chapter"
          ? "Chương đã chọn không còn trong danh mục. Bạn chọn lại chương nhé."
          : "Không lưu được ghi chú. Vui lòng thử lại."
      );
    } finally {
      setSaving(false);
    }
  }

  const suggested = analysis.suggested_chapter;
  const suggestedChapter = suggested ? chapters.find((chapter) => chapter.number === suggested) : undefined;

  return (
    <form
      onSubmit={handleSubmit}
      data-testid="note-form"
      className="flex min-w-0 flex-col gap-3 rounded-xl border border-border bg-card p-5 shadow-sm"
    >
      <Input
        value={form.title}
        onChange={(event) => setForm((current) => ({ ...current, title: event.target.value }))}
        placeholder="Tiêu đề (không bắt buộc)"
        aria-label="Tiêu đề"
        maxLength={200}
      />
      <Input
        value={form.tag}
        onChange={(event) => setForm((current) => ({ ...current, tag: event.target.value }))}
        placeholder="Chủ đề / tag (không bắt buộc, ví dụ: Điều 60, Bắt người)"
        aria-label="Chủ đề"
        maxLength={100}
      />
      {chapterEnabled ? (
        <div className="flex min-w-0 flex-col gap-1.5">
          <label htmlFor="note-chapter" className="text-xs font-medium text-muted-foreground">
            Chương BLTTHS
          </label>
          <ChapterSelect
            id="note-chapter"
            value={form.chapter}
            onChange={(chapter) => setForm((current) => ({ ...current, chapter }))}
            chapters={chapters}
            includeAll={false}
          />
          {suggestedChapter && suggestedChapter.number !== form.chapter ? (
            <button
              type="button"
              data-testid="note-chapter-suggestion"
              onClick={() => setForm((current) => ({ ...current, chapter: suggestedChapter.number }))}
              className="flex min-h-11 items-center gap-1.5 self-start rounded-full border border-dashed border-primary/30 px-3 py-1.5 text-left text-xs text-foreground transition-colors hover:bg-accent"
            >
              <Sparkles className="h-3.5 w-3.5 shrink-0 text-accent" />
              <span>
                Gợi ý: <span className="font-medium">{chapterLabel(suggestedChapter)}</span>
              </span>
            </button>
          ) : null}
        </div>
      ) : null}
      <Textarea
        value={form.content}
        onChange={(event) => setForm((current) => ({ ...current, content: event.target.value }))}
        placeholder="Nội dung ghi chú..."
        aria-label="Nội dung ghi chú"
        data-testid="note-form-content"
        maxLength={contentMax}
        className="min-h-[220px]"
        autoFocus
      />
      {analysis.cited_articles && analysis.cited_articles.length > 0 ? (
        <CitedArticles articles={analysis.cited_articles} testId="note-form-cited" />
      ) : null}
      {error ? <p className="text-sm text-red-600">{error}</p> : null}
      <div className="flex items-center gap-2">
        <Button type="submit" size="sm" disabled={saving}>
          {saving ? "Đang lưu..." : editingNoteId !== null ? "Lưu thay đổi" : "Thêm ghi chú"}
        </Button>
        <Button type="button" variant="outline" size="sm" onClick={onCancel} disabled={saving}>
          Hủy
        </Button>
      </div>
    </form>
  );
}

// The selected note, read only: title (automatic one lighter), chương, tag, content, Điều chips.
function NoteView({
  note,
  chapters,
  onEdit,
  onDelete
}: {
  note: Note;
  chapters: NoteChapter[];
  onEdit: () => void;
  onDelete: () => void;
}) {
  const title = displayTitle(note);
  return (
    <div className="flex min-w-0 flex-col gap-3 overflow-hidden rounded-xl border border-border bg-card p-5 shadow-sm">
      <div className="flex items-start justify-between gap-3">
        <div className="flex min-w-0 flex-col gap-1.5">
          {note.chapter || note.tag ? (
            <div className="flex flex-wrap gap-1.5">
              {note.chapter ? (
                <span data-testid="note-chapter" className="inline-flex max-w-full items-center break-words rounded-full border border-primary/15 bg-primary/[0.06] px-2 py-0.5 text-[0.7rem] font-medium text-foreground/80">
                  {chapterLabelFor(note.chapter, chapters)}
                </span>
              ) : null}
              {note.tag ? (
                <span className="inline-flex max-w-full items-center break-words rounded-full bg-accent/15 px-2 py-0.5 text-[0.7rem] font-medium text-accent-foreground/80">
                  {note.tag}
                </span>
              ) : null}
            </div>
          ) : null}
          <h2
            data-testid="note-title"
            data-auto={title.auto ? "true" : "false"}
            className={cn(
              "break-words font-serif text-xl font-light tracking-tight",
              title.auto ? "text-muted-foreground" : "text-foreground"
            )}
          >
            {title.text}
          </h2>
        </div>
        <div className="flex shrink-0 items-center gap-1">
          <button
            type="button"
            onClick={onEdit}
            aria-label="Sửa ghi chú"
            className="flex h-11 w-11 items-center justify-center rounded-md text-muted-foreground transition-colors hover:bg-accent hover:text-accent-foreground"
          >
            <Pencil className="h-4 w-4" />
          </button>
          <button
            type="button"
            onClick={onDelete}
            aria-label="Xóa ghi chú"
            className="flex h-11 w-11 items-center justify-center rounded-md text-muted-foreground transition-colors hover:bg-red-100 hover:text-red-600"
          >
            <Trash2 className="h-4 w-4" />
          </button>
        </div>
      </div>
      <p data-testid="note-content" className="min-w-0 whitespace-pre-wrap break-words text-sm font-light leading-relaxed text-foreground/90">
        {note.content}
      </p>
      {note.cited_articles && note.cited_articles.length > 0 ? <CitedArticles articles={note.cited_articles} testId="note-cited" /> : null}
      <p className="mt-1 text-xs text-muted-foreground">Cập nhật {formatUpdatedAt(note.updated_at)}</p>
    </div>
  );
}

function NoteListItem({ note, active, href, onPick }: { note: Note; active: boolean; href: string; onPick: () => void }) {
  const title = displayTitle(note);
  const citedCount = note.cited_articles?.length ?? 0;
  return (
    <li>
      <Link
        href={href}
        scroll={false}
        onClick={onPick}
        data-testid="note-list-item"
        data-note-id={note.id}
        aria-current={active ? "page" : undefined}
        className={cn(
          "flex min-h-11 min-w-0 flex-col gap-1 rounded-lg border px-3 py-2.5 transition-colors",
          active ? "border-primary/25 bg-card shadow-sm" : "border-transparent hover:bg-card/70"
        )}
      >
        <span
          data-testid="note-list-title"
          data-auto={title.auto ? "true" : "false"}
          className={cn("line-clamp-2 break-words text-sm", title.auto ? "font-light text-muted-foreground" : "font-medium text-foreground")}
        >
          {title.text}
        </span>
        <span className="flex flex-wrap items-center gap-x-2 gap-y-1 text-[0.7rem] text-muted-foreground">
          {note.chapter ? (
            <span data-testid="note-list-chapter" className="rounded-full border border-primary/15 px-1.5 py-px font-medium text-foreground/70">
              Ch. {note.chapter}
            </span>
          ) : null}
          <span>{formatListDate(note.updated_at)}</span>
          {citedCount > 0 ? (
            <span data-testid="note-list-cited" className="flex items-center gap-0.5" aria-label={`${citedCount} Điều nhắc tới`}>
              <Hash className="h-3 w-3" aria-hidden="true" />
              {citedCount} Điều
            </span>
          ) : null}
        </span>
      </Link>
    </li>
  );
}

// The text the student currently has selected inside the note column, or "" if none. Reads a
// textarea's own selection range when the editor has focus - window.getSelection() does not expose
// text selected inside a form control in every browser - and otherwise the document selection,
// counted only when it lies inside the note (selecting text in the AI panel, the list or the
// sidebar must not offer "Hỏi AI về đoạn này").
function useSelectionInside(containerRef: React.RefObject<HTMLElement | null>): string {
  const [selectedText, setSelectedText] = useState("");

  useEffect(() => {
    function read(): void {
      const container = containerRef.current;
      if (container === null) {
        setSelectedText("");
        return;
      }
      const active = document.activeElement;
      if (active instanceof HTMLTextAreaElement && container.contains(active)) {
        const text = active.value.slice(active.selectionStart ?? 0, active.selectionEnd ?? 0);
        setSelectedText(text.trim().length > 0 ? text : "");
        return;
      }
      const selection = window.getSelection();
      if (selection === null || selection.isCollapsed || selection.rangeCount === 0) {
        setSelectedText("");
        return;
      }
      const inside = container.contains(selection.getRangeAt(0).commonAncestorContainer);
      const text = selection.toString();
      setSelectedText(inside && text.trim().length > 0 ? text : "");
    }

    // selectionchange covers mouse, keyboard and touch-handle selection on the document; the
    // pointer/key listeners cover textarea selections in browsers that report those only on the
    // element itself.
    document.addEventListener("selectionchange", read);
    document.addEventListener("pointerup", read);
    document.addEventListener("keyup", read);
    return () => {
      document.removeEventListener("selectionchange", read);
      document.removeEventListener("pointerup", read);
      document.removeEventListener("keyup", read);
    };
  }, [containerRef]);

  return selectedText;
}

type DetailState = { status: "idle" } | { status: "loading" } | { status: "missing" } | { status: "error" } | { status: "ready"; note: Note };

function NotesWorkspace() {
  const router = useRouter();
  const pathname = usePathname();
  const searchParams = useSearchParams();
  const selectedId = searchParams.get("id");

  const [capabilities, setCapabilities] = useState<Capabilities>({ kind: "loading" });
  const [notes, setNotes] = useState<Note[] | null>(null);
  const [hasMore, setHasMore] = useState(false);
  const [nextOffset, setNextOffset] = useState<number | null>(null);
  const [loadingMore, setLoadingMore] = useState(false);
  const [loadError, setLoadError] = useState(false);
  const [queryInput, setQueryInput] = useState("");
  const [query, setQuery] = useState("");
  const [chapterFilter, setChapterFilter] = useState("");
  const [isCreating, setIsCreating] = useState(false);
  const [isEditing, setIsEditing] = useState(false);
  const [detail, setDetail] = useState<DetailState>({ status: "idle" });
  const listRequestRef = useRef(0);
  const deletedIdsRef = useRef(new Set<string>());
  // True once this page put an ?id= entry on the history stack, so "back" can pop it.
  const pushedRef = useRef(false);
  const noteColumnRef = useRef<HTMLDivElement>(null);
  const askPanelRef = useRef<NotesAskPanelHandle>(null);
  const selectedText = useSelectionInside(noteColumnRef);

  const config = capabilities.kind === "v2" ? capabilities.config : null;
  const chapters = useMemo(() => (config?.features.chapters ? config.chapters : []), [config]);
  const chapterFilterEnabled = config !== null && config.features.note_fields && chapters.length > 0;
  const noteQuizEnabled = isNoteQuizEnabled(config);

  useEffect(() => {
    getNotesConfig()
      .then((loaded) => setCapabilities({ kind: "v2", config: loaded }))
      .catch(() => setCapabilities({ kind: "legacy" }));
  }, []);

  useEffect(() => {
    const timer = window.setTimeout(() => setQuery(queryInput.trim()), SEARCH_DEBOUNCE_MS);
    return () => window.clearTimeout(timer);
  }, [queryInput]);

  const loadNotes = useCallback((): void => {
    const requestId = ++listRequestRef.current;
    setLoadError(false);
    setNotes(null);
    getNotes({ q: query || undefined, chapter: chapterFilter || undefined, limit: PAGE_SIZE })
      .then((response) => {
        if (requestId !== listRequestRef.current) return;
        setNotes(response.notes);
        setHasMore(response.has_more === true);
        setNextOffset(response.next_offset ?? null);
      })
      .catch(() => {
        if (requestId === listRequestRef.current) setLoadError(true);
      });
  }, [query, chapterFilter]);

  useEffect(() => {
    loadNotes();
  }, [loadNotes]);

  async function loadMore(): Promise<void> {
    if (nextOffset === null || loadingMore) return;
    const requestId = listRequestRef.current;
    setLoadingMore(true);
    try {
      const response = await getNotes({ q: query || undefined, chapter: chapterFilter || undefined, limit: PAGE_SIZE, offset: nextOffset });
      if (requestId !== listRequestRef.current) return;
      setNotes((current) => {
        const known = new Set((current ?? []).map((note) => note.id));
        return [...(current ?? []), ...response.notes.filter((note) => !known.has(note.id))];
      });
      setHasMore(response.has_more === true);
      setNextOffset(response.next_offset ?? null);
    } catch {
      setLoadError(true);
    } finally {
      setLoadingMore(false);
    }
  }

  // A backend older than v2 ignores `q`: the same accent-insensitive match is applied here.
  const visibleNotes = useMemo(() => {
    if (notes === null) return null;
    return capabilities.kind === "legacy" && query ? notes.filter((note) => noteMatchesQuery(note, query)) : notes;
  }, [notes, capabilities.kind, query]);

  const listLoading = notes === null;
  const listedSelected = selectedId !== null ? notes?.find((note) => note.id === selectedId) ?? null : null;

  // The selected note: from the list when it is there, otherwise read by id (a reload with ?id= and a
  // filter that hides it, or a list that is still loading).
  useEffect(() => {
    setIsEditing(false);
    if (selectedId === null) {
      setDetail({ status: "idle" });
      return;
    }
    setIsCreating(false);
  }, [selectedId]);

  useEffect(() => {
    if (selectedId === null) return;
    if (listedSelected !== null) {
      setDetail({ status: "ready", note: listedSelected });
      return;
    }
    // Already shown (the list is being reloaded for a new search, or the note was just deleted).
    if (detail.status === "ready" && detail.note.id === selectedId) return;
    if (deletedIdsRef.current.has(selectedId)) return;
    // The list is loading: it most likely holds the note (and a pre-v2 backend has no GET by id).
    if (listLoading) {
      setDetail({ status: "loading" });
      return;
    }
    let cancelled = false;
    setDetail({ status: "loading" });
    getNote(selectedId)
      .then((note) => {
        if (!cancelled) setDetail({ status: "ready", note });
      })
      .catch((error) => {
        if (cancelled) return;
        // 404 = not the caller's or deleted; 405/422 = a backend without this route, where the
        // full list (up to 500) is the only source and it is not in it.
        const missing = error instanceof ApiError && [404, 405, 422].includes(error.status);
        setDetail({ status: missing ? "missing" : "error" });
      });
    return () => {
      cancelled = true;
    };
    // detail is read only to skip a fetch already done.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [selectedId, listedSelected, listLoading]);

  const selectedNote = detail.status === "ready" && detail.note.id === selectedId ? detail.note : null;

  function hrefFor(noteId: string): string {
    return `${pathname}?id=${encodeURIComponent(noteId)}`;
  }

  function goToNote(noteId: string): void {
    pushedRef.current = true;
    router.push(hrefFor(noteId), { scroll: false });
  }

  function backToList(): void {
    if (isCreating) {
      setIsCreating(false);
      return;
    }
    if (pushedRef.current) {
      pushedRef.current = false;
      router.back();
    } else {
      router.replace(pathname, { scroll: false });
    }
  }

  function upsertInList(note: Note): void {
    setNotes((current) => [note, ...(current ?? []).filter((item) => item.id !== note.id)]);
    setDetail({ status: "ready", note });
  }

  function handleCreated(note: Note): void {
    upsertInList(note);
    setIsCreating(false);
    goToNote(note.id);
  }

  function handleUpdated(note: Note): void {
    upsertInList(note);
    setIsEditing(false);
  }

  async function handleDelete(note: Note): Promise<void> {
    const confirmed = window.confirm(`Xóa ghi chú "${displayTitle(note).text}"? Hành động này không thể hoàn tác.`);
    if (!confirmed) {
      return;
    }

    const previous = notes;
    deletedIdsRef.current.add(note.id);
    setNotes((current) => (current ?? []).filter((item) => item.id !== note.id));

    try {
      await deleteNote(note.id);
      pushedRef.current = false;
      router.replace(pathname, { scroll: false });
    } catch {
      deletedIdsRef.current.delete(note.id);
      setNotes(previous ?? null);
    }
  }

  function startCreating(): void {
    setIsEditing(false);
    setIsCreating(true);
    if (selectedId !== null) {
      pushedRef.current = false;
      router.replace(pathname, { scroll: false });
    }
  }

  const showDetail = selectedId !== null || isCreating;
  const filtering = query.length > 0 || chapterFilter.length > 0;

  const wholeNote: WholeNoteAsk | null =
    capabilities.kind === "v2" && selectedNote !== null && !isCreating
      ? {
          enabled: !isEditing,
          disabledReason: isEditing ? "Lưu ghi chú trước khi đối chiếu cả ghi chú." : null,
          length: noteAskLength(selectedNote),
          maxChars: config?.limits.note_ask_max_chars ?? PASSAGE_MAX_CHARS
        }
      : null;

  return (
    <>
      <div className="mx-auto grid max-w-[96rem] grid-cols-1 gap-6 px-4 py-6 sm:px-6 lg:grid-cols-[minmax(0,18rem)_minmax(0,1fr)] lg:py-8">
        {/* ------------------------------------------------------------------ list pane */}
        <div data-testid="notes-list-pane" className={cn("flex min-w-0 flex-col gap-4 lg:sticky lg:top-6 lg:max-h-[calc(100vh-7rem)] lg:self-start lg:overflow-y-auto lg:pr-1", showDetail && "max-lg:hidden")}>
          <div className="flex flex-wrap items-end justify-between gap-3">
            <div className="min-w-0">
              <h1 className="mb-1 font-serif text-3xl font-light tracking-tight text-foreground">Vở ghi cá nhân</h1>
              <p className="text-sm font-light text-muted-foreground">Ghi chú tự do theo chủ đề bạn đang học</p>
            </div>
            <Button size="sm" onClick={startCreating}>
              <Plus className="h-4 w-4" />
              Ghi chú mới
            </Button>
          </div>

          <div className="flex min-w-0 flex-col gap-2">
            <div className="relative">
              <Search className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-muted-foreground" />
              <Input
                type="search"
                value={queryInput}
                onChange={(event) => setQueryInput(event.target.value)}
                placeholder="Tìm ghi chú, không cần dấu"
                aria-label="Tìm ghi chú"
                data-testid="notes-search"
                maxLength={200}
                className="pl-9"
              />
            </div>
            {chapterFilterEnabled ? (
              <ChapterSelect
                value={chapterFilter}
                onChange={setChapterFilter}
                chapters={chapters}
                includeAll
                ariaLabel="Lọc theo chương"
              />
            ) : null}
          </div>

          {loadError ? (
            <div className="flex items-center justify-between gap-2 rounded-lg border border-red-200 bg-red-50 px-3 py-2 text-sm text-red-700">
              <span>Không tải được danh sách ghi chú.</span>
              <Button variant="outline" size="sm" onClick={loadNotes}>
                Thử lại
              </Button>
            </div>
          ) : null}

          {visibleNotes === null && !loadError ? (
            <div className="flex flex-col gap-2">
              {Array.from({ length: 4 }).map((_, index) => (
                <div key={index} className="h-14 animate-pulse rounded-lg border border-border bg-muted/60" />
              ))}
            </div>
          ) : null}

          {visibleNotes !== null && visibleNotes.length === 0 ? (
            filtering ? (
              <p data-testid="notes-no-match" className="rounded-lg border border-dashed border-border px-3 py-6 text-center text-sm text-muted-foreground">
                Không có ghi chú nào khớp.
              </p>
            ) : (
              <div data-testid="notes-empty" className="flex flex-col items-center gap-3 rounded-xl border border-dashed border-border px-3 py-12 text-center">
                <NotebookPen className="h-8 w-8 text-muted-foreground" strokeWidth={1.4} />
                <p className="text-sm text-muted-foreground">Bạn chưa có ghi chú nào. Bắt đầu bằng nút &quot;Ghi chú mới&quot;.</p>
              </div>
            )
          ) : null}

          {visibleNotes !== null && visibleNotes.length > 0 ? (
            <ul data-testid="notes-list" className="flex flex-col gap-1">
              {visibleNotes.map((note) => (
                <NoteListItem
                  key={note.id}
                  note={note}
                  active={note.id === selectedId}
                  href={hrefFor(note.id)}
                  onPick={() => {
                    pushedRef.current = true;
                  }}
                />
              ))}
            </ul>
          ) : null}

          {hasMore ? (
            <Button variant="outline" size="sm" onClick={() => void loadMore()} disabled={loadingMore} className="self-center">
              {loadingMore ? "Đang tải..." : "Tải thêm"}
            </Button>
          ) : null}
        </div>

        {/* ------------------------------------------------------------------ note pane */}
        <div data-testid="notes-detail-pane" className={cn("min-w-0", !showDetail && "max-lg:hidden")}>
          {showDetail ? (
            <button
              type="button"
              data-testid="notes-back"
              onClick={backToList}
              className="mb-3 flex min-h-11 items-center gap-1.5 rounded-md pr-3 text-sm font-medium text-muted-foreground hover:text-foreground lg:hidden"
            >
              <ArrowLeft className="h-4 w-4" />
              Danh sách ghi chú
            </button>
          ) : null}

          <div className="grid min-w-0 grid-cols-1 gap-6 2xl:grid-cols-[minmax(0,1fr)_minmax(0,24rem)]">
            <div data-testid="notes-note-column" className="flex min-w-0 flex-col gap-6">
              <div ref={noteColumnRef} className="min-w-0">
                {isCreating ? (
                  <NoteForm
                    key="new"
                    editingNoteId={null}
                    initial={{ title: "", content: "", tag: "", chapter: "" }}
                    initialCited={{ cited_articles: [], suggested_chapter: null }}
                    capabilities={capabilities}
                    onCancel={() => setIsCreating(false)}
                    onSaved={handleCreated}
                  />
                ) : selectedNote !== null ? (
                  isEditing ? (
                    <NoteForm
                      key={`edit-${selectedNote.id}`}
                      editingNoteId={selectedNote.id}
                      initial={{
                        title: selectedNote.title ?? "",
                        content: selectedNote.content,
                        tag: selectedNote.tag ?? "",
                        chapter: selectedNote.chapter ?? ""
                      }}
                      initialCited={{
                        cited_articles: selectedNote.cited_articles ?? null,
                        suggested_chapter: selectedNote.suggested_chapter ?? null
                      }}
                      capabilities={capabilities}
                      onCancel={() => setIsEditing(false)}
                      onSaved={handleUpdated}
                    />
                  ) : (
                    <NoteView
                      note={selectedNote}
                      chapters={chapters}
                      onEdit={() => setIsEditing(true)}
                      onDelete={() => void handleDelete(selectedNote)}
                    />
                  )
                ) : selectedId !== null && detail.status === "missing" ? (
                  <p data-testid="note-missing" className="rounded-xl border border-dashed border-border px-4 py-12 text-center text-sm text-muted-foreground">
                    Không tìm thấy ghi chú này. Có thể nó đã bị xóa.
                  </p>
                ) : selectedId !== null && detail.status === "error" ? (
                  <p className="rounded-lg border border-red-200 bg-red-50 px-4 py-3 text-sm text-red-700">Không tải được ghi chú. Vui lòng thử lại.</p>
                ) : selectedId !== null ? (
                  <div className="h-48 animate-pulse rounded-xl border border-border bg-muted/60" />
                ) : (
                  <div data-testid="notes-pick" className="flex flex-col items-center gap-3 rounded-xl border border-dashed border-border px-4 py-16 text-center">
                    <NotebookPen className="h-8 w-8 text-muted-foreground" strokeWidth={1.4} />
                    <p className="text-sm text-muted-foreground">Chọn một ghi chú trong danh sách, hoặc tạo ghi chú mới.</p>
                  </div>
                )}
              </div>

              {noteQuizEnabled && (isCreating || selectedNote !== null) ? (
                <NoteQuizSection
                  noteId={isCreating ? null : selectedNote?.id ?? null}
                  unsaved={isCreating || isEditing}
                  unsavedReason={
                    isCreating
                      ? "Lưu ghi chú trước khi tạo câu hỏi ôn tập."
                      : isEditing
                        ? "Lưu thay đổi trước khi tạo bộ câu hỏi mới."
                        : null
                  }
                />
              ) : null}
            </div>

            <div className="min-w-0 2xl:sticky 2xl:top-6 2xl:max-h-[calc(100vh-7rem)] 2xl:self-start 2xl:overflow-y-auto">
              <NotesAskPanel
                key={selectedId ?? (isCreating ? "new" : "none")}
                ref={askPanelRef}
                noteId={capabilities.kind === "v2" && selectedNote !== null && !isCreating ? selectedNote.id : null}
                wholeNote={wholeNote}
                historyEnabled={config?.features.ai_history === true}
              />
            </div>
          </div>
        </div>
      </div>

      {selectedText.length > 0 ? (
        <button
          type="button"
          data-testid="ask-about-selection"
          // preventDefault on press keeps the selection alive until the click lands - otherwise the
          // press itself collapses it on some browsers and the text is gone before we read it.
          onPointerDown={(event) => event.preventDefault()}
          onMouseDown={(event) => event.preventDefault()}
          onClick={() => askPanelRef.current?.loadPassage(selectedText)}
          className="fixed bottom-5 left-1/2 z-40 flex max-w-[calc(100vw-2rem)] -translate-x-1/2 items-center gap-2 rounded-full bg-primary px-5 py-3 text-sm font-medium text-primary-foreground shadow-lg transition hover:bg-primary/90"
        >
          <Sparkles className="h-4 w-4 shrink-0" />
          <span className="truncate">Hỏi AI về đoạn này</span>
          <span className="shrink-0 text-xs font-light opacity-80">
            {selectedText.length.toLocaleString("vi-VN")} ký tự
          </span>
        </button>
      ) : null}
    </>
  );
}

export default function NotesPage() {
  return (
    <AuthenticatedLayout title="Vở ghi">
      {/* useSearchParams needs a Suspense boundary for the static build. */}
      <Suspense fallback={null}>
        <NotesWorkspace />
      </Suspense>
    </AuthenticatedLayout>
  );
}
