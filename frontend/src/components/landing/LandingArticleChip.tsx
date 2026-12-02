"use client";

import dynamic from "next/dynamic";
import { useState } from "react";

import { getPublicLegalArticle } from "@/lib/publicLegalApi";
import { PUBLIC_STATUTES, type PublicStatuteCode } from "@/lib/publicLegal";

// Loaded on first click: the dialog (markdown renderer, signed-in API module) stays out of the
// landing page's initial bundle.
const ArticleModal = dynamic(() => import("@/components/chat/ArticleModal").then((module) => module.ArticleModal), { ssr: false });

// A citation chip of the landing page's static chat card: "điểm h khoản 2 · Điều 61 BLTTHS", the
// Điều number in rubric red. Opens the shared ArticleModal with the article's full text from the
// public route (the visitor is signed out).
export function LandingArticleChip({ dieu, code, detail }: { dieu: string; code: PublicStatuteCode; detail?: string }) {
  const [opener, setOpener] = useState<HTMLElement | null>(null);
  const statute = PUBLIC_STATUTES[code];
  const label = `${detail ? `${detail} ` : ""}Điều ${dieu} ${statute.label}`;

  return (
    <>
      <button
        type="button"
        data-testid={`landing-chip-${dieu}`}
        onClick={(event) => setOpener(event.currentTarget)}
        aria-label={`Xem toàn văn ${label}`}
        className="inline-flex min-h-8 items-center gap-0 whitespace-pre rounded-sm border border-rule bg-background px-2 py-0.5 text-xs text-foreground transition-colors hover:border-primary/40 hover:bg-card focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
      >
        {detail ? <span className="text-muted-foreground">{detail}</span> : null}{detail ? " " : null}
        <span className="font-serif font-semibold text-rubric">Điều {dieu}</span>{" "}
        <span className="font-medium">{statute.label}</span>
      </button>
      {opener !== null ? (
        <ArticleModal
          citation={{ dieu_number: dieu, dieu_title: "", law_version: statute.lawVersion }}
          opener={opener}
          onClose={() => setOpener(null)}
          loadArticle={getPublicLegalArticle}
        />
      ) : null}
    </>
  );
}
