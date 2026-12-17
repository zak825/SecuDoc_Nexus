"use client";

import { usePathname, useRouter } from "next/navigation";
import { useEffect, type ReactNode } from "react";

import { AppHeader } from "@/components/AppHeader";
import { AuthLoading, AuthUnavailable } from "@/components/AuthStatus";
import { SystemFooter } from "@/components/SystemFooter";
import { useAuth } from "@/lib/auth/AuthProvider";

/**
 * ログイン済みの利用者だけに中身を見せる。未ログインならログイン画面へ、
 * 初回パスワード変更が済んでいなければパスワード変更画面へ移す。
 * 画面の出し分けは利便性のためで、権限の判定そのものはバックエンドの API が行う。
 */
export function RequireAuth({ children }: { children: ReactNode }) {
  const { state } = useAuth();
  const router = useRouter();
  const pathname = usePathname();

  const mustChangePassword = state.status === "authenticated" && state.user.must_change_password;

  useEffect(() => {
    if (state.status === "anonymous") {
      router.replace(`/login?next=${encodeURIComponent(pathname)}`);
    } else if (mustChangePassword) {
      router.replace("/change-password");
    }
  }, [state.status, mustChangePassword, pathname, router]);

  if (state.status === "error") {
    return <AuthUnavailable />;
  }
  if (state.status !== "authenticated" || mustChangePassword) {
    return <AuthLoading />;
  }
  return (
    <div className="flex min-h-dvh flex-col">
      <AppHeader user={state.user} />
      <main className="mx-auto w-full max-w-6xl flex-1 px-4 py-8">{children}</main>
      <SystemFooter />
    </div>
  );
}
