"use client";

import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import { useState } from "react";

import { Button } from "@/components/ui/Button";
import type { User } from "@/lib/api/client";
import { ROLE_LABELS } from "@/lib/auth/roles";
import { useAuth } from "@/lib/auth/AuthProvider";
import { menuForRole } from "@/lib/navigation";

/** 共通ヘッダー：システム名・権限に応じたメニュー・利用者名と権限・ログアウト。 */
export function AppHeader({ user }: { user: User }) {
  const { logout } = useAuth();
  const router = useRouter();
  const pathname = usePathname();
  const [signingOut, setSigningOut] = useState(false);
  const menu = menuForRole(user.role);

  async function handleLogout() {
    setSigningOut(true);
    await logout();
    router.replace("/login");
  }

  return (
    <header className="border-b-4 border-accent-gold bg-primary text-on-primary">
      <div className="mx-auto flex max-w-6xl flex-wrap items-center gap-x-6 gap-y-2 px-4 py-3">
        <Link href="/" className="text-lg font-bold tracking-wide">
          SecuDoc Nexus
        </Link>
        <nav aria-label="メインメニュー" className="flex flex-1 flex-wrap items-center gap-1">
          {menu.map((item) =>
            item.ready ? (
              <Link
                key={item.href}
                href={item.href}
                aria-current={pathname === item.href ? "page" : undefined}
                className="rounded px-3 py-1.5 text-sm hover:bg-on-primary/10 aria-[current=page]:bg-on-primary/15"
              >
                {item.label}
              </Link>
            ) : (
              <span
                key={item.href}
                aria-disabled="true"
                title="準備中"
                className="cursor-not-allowed rounded px-3 py-1.5 text-sm text-on-primary/60"
              >
                {item.label}
              </span>
            ),
          )}
        </nav>
        <div className="flex items-center gap-3 text-sm">
          <span>
            <span className="font-semibold">{user.display_name}</span>
            <span className="ml-2 rounded border border-on-primary/60 px-2 py-0.5 text-xs">
              {ROLE_LABELS[user.role]}
            </span>
          </span>
          <Link href="/change-password" className="underline-offset-4 hover:underline">
            パスワード変更
          </Link>
          <Button variant="inverse" onClick={handleLogout} disabled={signingOut} className="px-3 py-1">
            ログアウト
          </Button>
        </div>
      </div>
    </header>
  );
}
