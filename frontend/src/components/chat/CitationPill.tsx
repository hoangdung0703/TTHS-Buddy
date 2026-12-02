import { Hash } from "lucide-react";

import type { Citation } from "@/lib/types";

// The citation chip of a Chat answer ("# Điều 61 <law_version>"). Its own module, with no dialog or
// API import, so the static landing page can show the same chip without pulling those in.
// `lawLabel` replaces the law_version text when a shorter name reads better (landing: "BLTTHS");
// Chat leaves it unset and shows law_version as it always has.
export function CitationPill({
  citation,
  onOpen,
  lawLabel
}: {
  citation: Citation;
  onOpen: (citation: Citation, opener: HTMLElement) => void;
  lawLabel?: string;
}) {
  return (
    <button
      type="button"
      onClick={(event) => onOpen(citation, event.currentTarget)}
      className="flex min-h-11 items-center gap-1 rounded-full border border-primary/20 bg-accent px-3 py-1.5 text-left text-xs font-medium text-accent-foreground transition-colors hover:bg-primary/15"
    >
      <Hash className="h-3 w-3" aria-hidden="true" />
      {`Điều ${citation.dieu_number} ${lawLabel ?? citation.law_version}`}
    </button>
  );
}
