"use client";

import { useRouter } from "next/navigation";
import { useEffect, useRef } from "react";

import { OAUTH_NEXT_STORAGE_KEY, safeNextPath, signInPath } from "@/lib/authRedirect";
import { getSupabaseClient } from "@/lib/supabaseClient";

const OAUTH_EXCHANGE_TIMEOUT_MS = 8000;

// Fixed OAuth callback route (registered in Supabase redirect allowlist). Consumes the post-login
// destination saved in sessionStorage before the Google redirect, waits for the Supabase session
// to settle, and sends the student back to their chosen destination (e.g. /trial/new?role=ksv).
export default function AuthCallbackPage() {
  const router = useRouter();
  const targetRef = useRef<string | null>(null);

  useEffect(() => {
    if (targetRef.current === null) {
      let stored: string | null = null;
      try {
        stored = window.sessionStorage.getItem(OAUTH_NEXT_STORAGE_KEY);
        window.sessionStorage.removeItem(OAUTH_NEXT_STORAGE_KEY);
      } catch {
        stored = null;
      }
      const fromQuery = new URLSearchParams(window.location.search).get("next");
      targetRef.current = safeNextPath(stored ?? fromQuery);
    }

    const target = targetRef.current;
    const params = new URLSearchParams(window.location.search);
    const hash = window.location.hash;
    const hasOAuthPayload = params.has("code") || hash.includes("access_token=");
    const hasOAuthError = params.has("error") || hash.includes("error=");

    if (hasOAuthError) {
      router.replace(signInPath(target));
      return;
    }

    const supabase = getSupabaseClient();
    let done = false;
    let fallbackTimer: number | null = null;

    const finish = (destination: string): void => {
      if (done) {
        return;
      }
      done = true;
      if (fallbackTimer !== null) {
        window.clearTimeout(fallbackTimer);
        fallbackTimer = null;
      }
      router.replace(destination);
    };

    const { data: subscription } = supabase.auth.onAuthStateChange((_event, session) => {
      if (session !== null) {
        finish(target);
      }
    });

    void supabase.auth.getSession().then(({ data }) => {
      if (data.session !== null) {
        finish(target);
        return;
      }
      if (!hasOAuthPayload) {
        finish(signInPath(target));
        return;
      }
      fallbackTimer = window.setTimeout(() => {
        finish(signInPath(target));
      }, OAUTH_EXCHANGE_TIMEOUT_MS);
    });

    return () => {
      done = true;
      if (fallbackTimer !== null) {
        window.clearTimeout(fallbackTimer);
      }
      subscription.subscription.unsubscribe();
    };
  }, [router]);

  return (
    <main className="flex min-h-screen items-center justify-center bg-background px-4">
      <p className="text-sm text-muted-foreground">Đang hoàn tất đăng nhập...</p>
    </main>
  );
}
