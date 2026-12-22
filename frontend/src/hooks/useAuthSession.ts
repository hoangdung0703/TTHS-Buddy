"use client";

import { useRouter } from "next/navigation";
import { useEffect, useState } from "react";

import { signInPath } from "@/lib/authRedirect";
import { getSupabaseClient } from "@/lib/supabaseClient";

interface AuthSessionState {
  loading: boolean;
  email: string | null;
}

// Redirects to /login whenever there is no active Supabase session, preserving the current path
// and query (?next=...) for unauthenticated visits so deep links like /trial/new?role=ksv survive
// sign-in, while explicit sign-outs land on plain /login.
export function useAuthSession(): AuthSessionState {
  const router = useRouter();
  const [state, setState] = useState<AuthSessionState>({ loading: true, email: null });

  useEffect(() => {
    const supabase = getSupabaseClient();
    const currentSignInUrl = (): string => signInPath(`${window.location.pathname}${window.location.search}`);

    const loadSession = async (): Promise<void> => {
      const { data } = await supabase.auth.getSession();
      const session = data.session;

      if (session === null) {
        router.replace(currentSignInUrl());
        return;
      }

      setState({ loading: false, email: session.user.email ?? null });
    };

    void loadSession();

    const { data: subscription } = supabase.auth.onAuthStateChange((event, session) => {
      if (session === null) {
        router.replace(event === "SIGNED_OUT" ? "/login" : currentSignInUrl());
        return;
      }

      setState({ loading: false, email: session.user.email ?? null });
    });

    return () => {
      subscription.subscription.unsubscribe();
    };
  }, [router]);

  return state;
}
