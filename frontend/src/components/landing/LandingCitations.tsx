"use client";

import dynamic from "next/dynamic";
import { useState } from "react";

import { CitationPill } from "@/components/chat/CitationPill";
import { PUBLIC_STATUTES, type PublicStatuteCode } from "@/lib/publicLegal";
import { getPublicLegalArticle } from "@/lib/publicLegalApi";
import type { Citation } from "@/lib/types";

// Loaded on first click: the dialog (markdown renderer, signed-in API module) stays out of the
// landing page's initial bundle.
const ArticleModal = dynamic(() => import("@/components/chat/ArticleModal").then((module) => module.ArticleModal), { ssr: false });

// The "Căn cứ" row of the landing page's static chat card: the same chip as a Chat answer
// (CitationPill), labelled "Điều 61 BLTTHS". Like Chat, the chip names the Điều only; its khoản and
// điểm are read in the full text the dialog opens, fetched from the public route.
export function LandingCitations({ items }: { items: { dieu: string; code: PublicStatuteCode }[] }) {
  const [open, setOpen] = useState<{ citation: Citation; opener: HTMLElement } | null>(null);

  return (
    <div className="flex flex-wrap items-center gap-2" data-testid="landing-citations">
      <span className="text-xs font-medium text-muted-foreground">Căn cứ:</span>
      {items.map(({ dieu, code }) => (
        <CitationPill
          key={`${dieu}-${code}`}
          citation={{ dieu_number: dieu, dieu_title: "", law_version: PUBLIC_STATUTES[code].lawVersion }}
          lawLabel={PUBLIC_STATUTES[code].label}
          onOpen={(citation, opener) => setOpen({ citation, opener })}
        />
      ))}
      {open !== null ? (
        <ArticleModal citation={open.citation} opener={open.opener} onClose={() => setOpen(null)} loadArticle={getPublicLegalArticle} />
      ) : null}
    </div>
  );
}
