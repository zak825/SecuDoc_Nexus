"use client";

import { Alert } from "@/components/ui/Alert";
import { Button } from "@/components/ui/Button";
import { NETWORK_ERROR_MESSAGE } from "@/lib/api/errors";
import { useAuth } from "@/lib/auth/AuthProvider";

/** ログイン状態を確認中の表示。 */
export function AuthLoading() {
  return (
    <p role="status" className="p-8 text-center text-sm text-text/75">
      読み込み中です…
    </p>
  );
}

/** ログイン状態を確認できなかった（サーバーに届かない）ときの表示。 */
export function AuthUnavailable() {
  const { refresh } = useAuth();
  return (
    <div className="mx-auto flex max-w-md flex-col gap-4 p-8">
      <Alert tone="error">{NETWORK_ERROR_MESSAGE}</Alert>
      <Button variant="outline" onClick={() => void refresh()}>
        再読み込み
      </Button>
    </div>
  );
}
