import { createContext, useCallback, useContext, useEffect, useState, type ReactNode } from "react";

import { tokens } from "../api/client";
import * as api from "../api/endpoints";
import type { User } from "../api/types";
import { applyTheme } from "../lib/theme";
import { resumeSession } from "../lib/prefetch";

type AuthState =
  | { status: "loading" }
  | { status: "signed_out" }
  | { status: "signed_in"; user: User };

interface AuthValue {
  state: AuthState;
  signIn: (username: string, password: string) => Promise<void>;
  /** Finish "Sign in with Google" with the one-time hand-off code. */
  completeGoogle: (handoff: string) => Promise<void>;
  signOut: () => void;
  /** Replace the signed-in user (e.g. after saving preferences). */
  updateUser: (user: User) => void;
}

const AuthContext = createContext<AuthValue | null>(null);

export function AuthProvider({ children }: { children: ReactNode }) {
  const [state, setState] = useState<AuthState>({ status: "loading" });

  const loadUser = useCallback(async () => {
    try {
      const user = await api.me();
      applyTheme(user.ui_theme ?? "system"); // the account's choice wins over the local cache
      setState({ status: "signed_in", user });
    } catch {
      setState({ status: "signed_out" });
    }
  }, []);

  // Resume a session from the stored refresh token, if any.
  useEffect(() => {
    if (!tokens.hasRefreshToken) {
      setState({ status: "signed_out" });
      return;
    }
    // Started by main.tsx before the first render (lib/prefetch); one request.
    resumeSession().then((ok) => (ok ? loadUser() : setState({ status: "signed_out" })));
  }, [loadUser]);

  // Any request that ends in "signed out" (e.g. revoked session) drops to login.
  useEffect(
    () =>
      tokens.onChange((signedIn) => {
        if (!signedIn) setState({ status: "signed_out" });
      }),
    [],
  );

  const signIn = useCallback(
    async (username: string, password: string) => {
      await api.login(username, password);
      await loadUser();
    },
    [loadUser],
  );

  const completeGoogle = useCallback(
    async (handoff: string) => {
      await api.completeGoogleSignIn(handoff);
      await loadUser();
    },
    [loadUser],
  );

  const signOut = useCallback(() => tokens.clear(), []);
  const updateUser = useCallback(
    (user: User) => setState((prev) => (prev.status === "signed_in" ? { status: "signed_in", user } : prev)),
    [],
  );

  return <AuthContext.Provider value={{ state, signIn, completeGoogle, signOut, updateUser }}>{children}</AuthContext.Provider>;
}

export function useAuth(): AuthValue {
  const value = useContext(AuthContext);
  if (!value) throw new Error("useAuth outside AuthProvider");
  return value;
}

/** The signed-in user; only call inside routes guarded by RequireAuth. */
export function useUser(): User {
  const { state } = useAuth();
  if (state.status !== "signed_in") throw new Error("useUser while signed out");
  return state.user;
}

/** The signed-in user, or null outside the provider or while signed out (for parts
 *  that only add something for some people, such as admins). */
export function useOptionalUser(): User | null {
  const value = useContext(AuthContext);
  return value && value.state.status === "signed_in" ? value.state.user : null;
}
