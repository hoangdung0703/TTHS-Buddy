"use client";

import dynamic from "next/dynamic";
import { Search } from "lucide-react";
import { type FormEvent, useId, useState } from "react";

import { getPublicLegalArticle } from "@/lib/publicLegalApi";
import { type ArticleQuery, parseArticleQuery, PUBLIC_STATUTES } from "@/lib/publicLegal";

// Loaded on first click: the dialog (markdown renderer, signed-in API module) stays out of the
// landing page's initial bundle.
const ArticleModal = dynamic(() => import("@/components/chat/ArticleModal").then((module) => module.ArticleModal), { ssr: false });

// "Tra nhanh một điều luật": parses "Điều 173 BLHS" on the client, then opens the shared
// ArticleModal on the public route (found, 404 and 429 are all shown inside the dialog).
export function ArticleLookup() {
  const [value, setValue] = useState("");
  const [formatError, setFormatError] = useState(false);
  const [open, setOpen] = useState<{ query: ArticleQuery; opener: HTMLElement | null } | null>(null);
  const inputId = useId();
  const hintId = useId();

  function handleSubmit(event: FormEvent<HTMLFormElement>): void {
    event.preventDefault();
    const query = parseArticleQuery(value);
    setFormatError(query === null);
    if (query !== null) {
      // Focus returns to the input when the dialog closes.
      setOpen({ query, opener: document.getElementById(inputId) });
    }
  }

  return (
    <>
      <form onSubmit={handleSubmit} className="flex flex-col gap-2" data-testid="landing-lookup" noValidate>
        <label htmlFor={inputId} className="text-sm font-medium text-foreground">
          Số Điều và tên bộ luật
        </label>
        <div className="flex gap-2">
          <input
            id={inputId}
            type="text"
            inputMode="text"
            autoComplete="off"
            spellCheck={false}
            value={value}
            onChange={(event) => {
              setValue(event.target.value);
              setFormatError(false);
            }}
            placeholder="Ví dụ: Điều 173 BLHS"
            aria-describedby={hintId}
            aria-invalid={formatError}
            className="h-11 min-w-0 flex-1 rounded-sm border border-rule bg-card px-3 text-base text-foreground placeholder:text-muted-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
          />
          <button
            type="submit"
            className="inline-flex h-11 shrink-0 items-center gap-1.5 rounded-sm bg-primary px-5 text-sm font-medium text-primary-foreground transition-colors hover:bg-primary/90 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2 focus-visible:ring-offset-background"
          >
            <Search className="h-4 w-4" aria-hidden="true" />
            Tra
          </button>
        </div>
        <p id={hintId} className="text-xs text-muted-foreground">
          Không cần đăng nhập · BLTTHS hoặc BLHS; không ghi tên bộ luật thì tra BLTTHS.
        </p>
        <p role="alert" data-testid="landing-lookup-error" className="min-h-5 text-sm text-rubric">
          {formatError ? "Hãy nhập theo dạng “Điều 173 BLHS” hoặc “Điều 61 BLTTHS”." : ""}
        </p>
      </form>
      {open !== null ? (
        <ArticleModal
          citation={{ dieu_number: open.query.dieu, dieu_title: "", law_version: PUBLIC_STATUTES[open.query.code].lawVersion }}
          opener={open.opener}
          onClose={() => setOpen(null)}
          loadArticle={getPublicLegalArticle}
        />
      ) : null}
    </>
  );
}
