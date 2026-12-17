"use client";

import { createContext, useCallback, useContext, useEffect, useMemo, useState, type ReactNode } from "react";

import { api, type User } from "@/lib/api/client";

export type AuthState =
  | { status: "loading" }
  | { status: "anonymous" }
  | { status: "authenticated"; user: User }
  | { status: "error" };

interface AuthContextValue {
  state: AuthState;
  /** /auth/me を呼び直してログイン状態を更新する。ログイン中なら利用者を返す。 */
  refresh: () => Promise<User | null>;
  /** ログイン直後など、応答で受け取った利用者をそのまま反映する。 */
  signedIn: (user: User) => void;
  /** ログアウトして Cookie を消す。 */
  logout: () => Promise<void>;
}

const AuthContext = createContext<AuthContextValue | null>(null);

/** /auth/me でログイン状態を調べる（Cookie は HttpOnly で JavaScript から読めないため API に聞く）。 */
async function fetchAuthState(): Promise<AuthState> {
  try {
    const { data, response } = await api.GET("/api/v1/auth/me");
    if (data) {
      return { status: "authenticated", user: data };
    }
    return response.status === 401 ? { status: "anonymous" } : { status: "error" };
  } catch {
    return { status: "error" };
  }
}

/** ログイン中の利用者を画面全体で共有する。認証はバックエンドの HttpOnly Cookie で行う。 */
export function AuthProvider({ children }: { children: ReactNode }) {
  const [state, setState] = useState<AuthState>({ status: "loading" });

  const refresh = useCallback(async (): Promise<User | null> => {
    const next = await fetchAuthState();
    setState(next);
    return next.status === "authenticated" ? next.user : null;
  }, []);

  const signedIn = useCallback((user: User) => {
    setState({ status: "authenticated", user });
  }, []);

  const logout = useCallback(async () => {
    try {
      await api.POST("/api/v1/auth/logout");
    } finally {
      setState({ status: "anonymous" });
    }
  }, []);

  useEffect(() => {
    // 初回表示時にログイン状態を確かめ、結果が届いたら反映する（画面を離れていたら反映しない）。
    let active = true;
    void fetchAuthState().then((next) => {
      if (active) {
        setState(next);
      }
    });
    return () => {
      active = false;
    };
  }, []);

  const value = useMemo(() => ({ state, refresh, signedIn, logout }), [state, refresh, signedIn, logout]);
  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}

/** ログイン状態と操作を取り出す。AuthProvider の内側でだけ使う。 */
export function useAuth(): AuthContextValue {
  const context = useContext(AuthContext);
  if (context === null) {
    throw new Error("useAuth は AuthProvider の内側で使ってください。");
  }
  return context;
}
