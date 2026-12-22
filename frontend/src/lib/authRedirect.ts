// Where to go after signing in. Pure module (tested with `node --test`).

export const DEFAULT_AFTER_SIGN_IN = "/dashboard";
// sessionStorage key that carries the post-OAuth destination across the Google redirect to /auth/callback.
export const OAUTH_NEXT_STORAGE_KEY = "tths.auth.oauth_next";

/**
 * The `next` query value if it is a same-origin path, else the dashboard. Rejects absolute URLs,
 * protocol-relative "//host" and "/\host" (browsers treat a backslash as a slash), and control
 * characters, so the parameter cannot send a student to another site.
 */
export function safeNextPath(next: string | null | undefined): string {
  if (typeof next !== "string" || next.length === 0 || next.length > 512) {
    return DEFAULT_AFTER_SIGN_IN;
  }
  if (!next.startsWith("/") || next.startsWith("//") || next.startsWith("/\\") || /[\u0000-\u001f\u007f\\]/.test(next)) {
    return DEFAULT_AFTER_SIGN_IN;
  }
  return next;
}

// "/login?next=..." for a page that needs a session; "/login" when the target is the default.
export function signInPath(next: string, page: "/login" | "/register" = "/login"): string {
  const target = safeNextPath(next);
  return target === DEFAULT_AFTER_SIGN_IN ? page : `${page}?next=${encodeURIComponent(target)}`;
}
