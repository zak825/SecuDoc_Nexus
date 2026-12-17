"use client";

import type { ReactNode } from "react";

import { Alert } from "@/components/ui/Alert";
import type { User } from "@/lib/api/client";
import { useAuth } from "@/lib/auth/AuthProvider";

/** 管理者だけに中身を見せる（API 側でも管理者以外は 403 になる）。 */
export function AdminOnly({ children }: { children: (user: User) => ReactNode }) {
  const { state } = useAuth();
  if (state.status !== "authenticated") {
    return null;
  }
  if (state.user.role !== "ADMIN") {
    return <Alert tone="error">この画面は管理者だけが使えます。</Alert>;
  }
  return <>{children(state.user)}</>;
}

/** 管理画面の見出し。 */
export function AdminHeading({ title, description }: { title: string; description: string }) {
  return (
    <div>
      <h1 className="text-2xl font-bold text-primary">{title}</h1>
      <div aria-hidden="true" className="mt-2 h-1 w-16 rounded bg-accent-gold" />
      <p className="mt-4 text-sm text-text/80">{description}</p>
    </div>
  );
}
