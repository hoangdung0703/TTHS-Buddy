// The two statutes anyone can look up without signing in (landing page): short code of the public
// route GET /api/public/legal/articles/{dieu}?code=..., and the corpus law_version it maps to.
// Pure module (no "@/" imports) so `node --test` can load it.

export type PublicStatuteCode = "bltths" | "blhs";

export const PUBLIC_STATUTES: Record<PublicStatuteCode, { label: string; lawVersion: string }> = {
  bltths: { label: "BLTTHS", lawVersion: "BLTTHS 2015 (số 101/2015/QH13, sửa đổi bổ sung 2021)" },
  blhs: { label: "BLHS", lawVersion: "BLHS - Văn bản hợp nhất năm 2025" }
};

export function publicStatuteCode(lawVersion: string): PublicStatuteCode | null {
  for (const code of Object.keys(PUBLIC_STATUTES) as PublicStatuteCode[]) {
    if (PUBLIC_STATUTES[code].lawVersion === lawVersion) {
      return code;
    }
  }
  return null;
}

export interface ArticleQuery {
  dieu: string;
  code: PublicStatuteCode;
}

// Statute names a student may type after the number. Whole-string matches, so "tố tụng hình sự"
// can never be read as "hình sự".
const STATUTE_PATTERNS: [RegExp, PublicStatuteCode][] = [
  [/^(?:bộ\s*luật\s*tố\s*tụng\s*hình\s*sự|bltths|tths)(?:\s*2015)?$/u, "bltths"],
  [/^(?:bộ\s*luật\s*hình\s*sự|blhs)(?:\s*2015)?$/u, "blhs"]
];

/**
 * "Điều 173 BLHS", "điều 61 bltths", "Đ.217a BLHS", "173 blhs", "Điều 61" (BLTTHS by default).
 * Returns null for anything else; the number keeps the corpus format (no leading zero, optional
 * lowercase letter suffix, at most 3 digits), the same rule the backend enforces.
 */
export function parseArticleQuery(input: string): ArticleQuery | null {
  const text = input.normalize("NFC").trim().toLowerCase().replace(/\s+/g, " ");
  const match = /^(?:(?:điều|đ)\s*\.?\s*)?([1-9]\d{0,2}[a-zđ]?)(?:\s*(?:,|-|–)?\s*(.*))?$/u.exec(text);
  if (match === null) {
    return null;
  }
  const dieu = match[1];
  if (/đ$/u.test(dieu)) {
    return null;
  }
  const rest = (match[2] ?? "").trim();
  if (rest === "") {
    return { dieu, code: "bltths" };
  }
  for (const [pattern, code] of STATUTE_PATTERNS) {
    if (pattern.test(rest)) {
      return { dieu, code };
    }
  }
  return null;
}
