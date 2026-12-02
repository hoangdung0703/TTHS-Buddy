import { ApiError } from "@/lib/apiError";
import { publicStatuteCode } from "@/lib/publicLegal";
import type { LegalArticle } from "@/lib/types";

// GET /api/public/legal/articles/{dieu}?code=bltths|blhs - the landing page's anonymous lookup. Kept
// out of api.ts so the landing bundle does not pull in the Supabase client or the mock data: no
// auth header, no session read (statute text is public and the visitor is signed out). Same
// response and the same ApiError statuses (404 not found, 429 rate limited) as getLegalArticle, so
// ArticleModal handles both alike.
export async function getPublicLegalArticle(dieuNumber: string, lawVersion: string): Promise<LegalArticle> {
  const code = publicStatuteCode(lawVersion);
  if (code === null) {
    throw new ApiError(404, "Statute not available without signing in");
  }
  const base = process.env.NEXT_PUBLIC_API_BASE_URL ?? "http://localhost:8000";
  const query = new URLSearchParams({ code });
  const response = await fetch(`${base}/api/public/legal/articles/${encodeURIComponent(dieuNumber)}?${query.toString()}`);
  if (!response.ok) {
    throw new ApiError(response.status, `Request failed with status ${response.status}`);
  }
  return (await response.json()) as LegalArticle;
}
