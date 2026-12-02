"use client";

import { useState } from "react";

import { ArticleModal } from "@/components/chat/ArticleModal";
import { CitationPill } from "@/components/chat/CitationPill";
import type { Citation } from "@/lib/types";

interface CitationListProps {
  citations: Citation[];
}

export function CitationList({ citations }: CitationListProps) {
  // The open citation and the pill clicked for it (event.currentTarget), where focus returns.
  const [openCitation, setOpenCitation] = useState<{ citation: Citation; opener: HTMLElement } | null>(null);

  if (citations.length === 0) {
    return null;
  }

  return (
    <div className="mt-4 space-y-2 border-t border-border pt-3">
      <p className="text-xs font-medium text-muted-foreground">Căn cứ pháp lý · {citations.length}</p>
      <div className="flex flex-wrap gap-2">
        {citations.map((citation) => (
          <CitationPill
            key={`${citation.dieu_number}-${citation.law_version}`}
            citation={citation}
            onOpen={(picked, opener) => setOpenCitation({ citation: picked, opener })}
          />
        ))}
      </div>

      {openCitation !== null ? (
        <ArticleModal citation={openCitation.citation} opener={openCitation.opener} onClose={() => setOpenCitation(null)} />
      ) : null}
    </div>
  );
}
