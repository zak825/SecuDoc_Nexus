"use client";

import { useRouter, useSearchParams } from "next/navigation";
import { Suspense, useEffect, useState, type FormEvent } from "react";

import { AuthCard } from "@/components/AuthCard";
import { AuthLoading } from "@/components/AuthStatus";
import { Alert } from "@/components/ui/Alert";
import { Button } from "@/components/ui/Button";
import { TextField } from "@/components/ui/TextField";
import { api } from "@/lib/api/client";
import { NETWORK_ERROR_MESSAGE, apiErrorMessage } from "@/lib/api/errors";
import { useAuth } from "@/lib/auth/AuthProvider";
import { safeNextPath } from "@/lib/auth/roles";

const LOGIN_FAILED = "ログインできませんでした。ユーザー名とパスワードを確認してください。";

function LoginForm() {
  const { state, signedIn } = useAuth();
  const router = useRouter();
  const searchParams = useSearchParams();
  const nextPath = safeNextPath(searchParams.get("next"));

  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);

  // すでにログインしていれば、初回パスワード変更か元の画面へ移る。
  useEffect(() => {
    if (state.status === "authenticated") {
      router.replace(state.user.must_change_password ? "/change-password" : nextPath);
    }
  }, [state, nextPath, router]);

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setError(null);
    setSubmitting(true);
    try {
      const { data, error: apiError } = await api.POST("/api/v1/auth/login", {
        body: { username, password },
      });
      if (data) {
        setPassword("");
        signedIn(data);
        return;
      }
      setError(apiErrorMessage(apiError, LOGIN_FAILED));
    } catch {
      setError(NETWORK_ERROR_MESSAGE);
    } finally {
      setSubmitting(false);
    }
  }

  if (state.status === "loading" || state.status === "authenticated") {
    return <AuthLoading />;
  }

  return (
    <AuthCard title="ログイン">
      <form onSubmit={handleSubmit} className="flex flex-col gap-4" noValidate>
        {error ? <Alert tone="error">{error}</Alert> : null}
        {state.status === "error" ? <Alert tone="error">{NETWORK_ERROR_MESSAGE}</Alert> : null}
        <TextField
          label="ユーザー名"
          name="username"
          autoComplete="username"
          required
          value={username}
          onChange={(event) => setUsername(event.target.value)}
        />
        <TextField
          label="パスワード"
          name="password"
          type="password"
          autoComplete="current-password"
          required
          value={password}
          onChange={(event) => setPassword(event.target.value)}
        />
        <Button type="submit" disabled={submitting || !username || !password} className="mt-2 w-full">
          {submitting ? "確認しています…" : "ログイン"}
        </Button>
        <p className="text-xs text-text/75">
          アカウントは管理者が発行します。パスワードを忘れた場合は管理者に初期化を依頼してください。
        </p>
      </form>
    </AuthCard>
  );
}

/** ログイン画面。 */
export default function LoginPage() {
  // useSearchParams を使うため Suspense で囲む（静的に書き出す部分と分ける）。
  return (
    <Suspense fallback={<AuthLoading />}>
      <LoginForm />
    </Suspense>
  );
}
