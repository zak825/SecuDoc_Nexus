import type { ReactNode } from "react";

import { RequireAuth } from "@/components/RequireAuth";

/** ログインが必要な画面の共通レイアウト（ヘッダー・メニュー・フッター）。 */
export default function AuthenticatedLayout({ children }: { children: ReactNode }) {
  return <RequireAuth>{children}</RequireAuth>;
}
