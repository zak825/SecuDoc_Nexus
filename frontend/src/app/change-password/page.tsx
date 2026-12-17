"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useState, type FormEvent } from "react";

import { AuthCard } from "@/components/AuthCard";
import { AuthLoading, AuthUnavailable } from "@/components/AuthStatus";
import { Alert } from "@/components/ui/Alert";
import { Button } from "@/components/ui/Button";
import { TextField } from "@/components/ui/TextField";
import { api } from "@/lib/api/client";
import { NETWORK_ERROR_MESSAGE, apiErrorMessage } from "@/lib/api/errors";
import { useAuth } from "@/lib/auth/AuthProvider";

/** バックエンドの PASSWORD_MIN_LENGTH と同じ。 */
const PASSWORD_MIN_LENGTH = 12;
const CHANGE_FAILED = "パスワードを変更できませんでした。";

/** 入力内容を送信前に確かめ、問題があればメッセージを返す。 */
function validate(current: string, next: string, confirm: string): string | null {
  if (!current) {
    return "現在のパスワードを入力してください。";
  }
  if (next.length < PASSWORD_MIN_LENGTH) {
    return `新しいパスワードは ${PASSWORD_MIN_LENGTH} 文字以上にしてください。`;
  }
  if (!next.trim()) {
    return "空白だけのパスワードは使えません。";
  }
  if (next === current) {
    return "新しいパスワードは現在のものと別にしてください。";
  }
  if (next !== confirm) {
    return "新しいパスワード（確認）が一致しません。";
  }
  return null;
}

/** パスワード変更画面。初回ログイン時は変更が済むまで他の画面に進めない。 */
export default function ChangePasswordPage() {
  const { state, refresh } = useAuth();
  const router = useRouter();

  const [current, setCurrent] = useState("");
  const [next, setNext] = useState("");
  const [confirm, setConfirm] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);

  useEffect(() => {
    if (state.status === "anonymous") {
      router.replace("/login?next=%2Fchange-password");
    }
  }, [state.status, router]);

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const problem = validate(current, next, confirm);
    if (problem) {
      setError(problem);
      return;
    }
    setError(null);
    setSubmitting(true);
    try {
      const { error: apiError, response } = await api.POST("/api/v1/auth/change-password", {
        body: { current_password: current, new_password: next },
      });
      if (response.ok) {
        setCurrent("");
        setNext("");
        setConfirm("");
        await refresh();
        router.replace("/");
        return;
      }
      setError(apiErrorMessage(apiError, CHANGE_FAILED));
    } catch {
      setError(NETWORK_ERROR_MESSAGE);
    } finally {
      setSubmitting(false);
    }
  }

  if (state.status === "error") {
    return <AuthUnavailable />;
  }
  if (state.status !== "authenticated") {
    return <AuthLoading />;
  }

  const firstLogin = state.user.must_change_password;
  return (
    <AuthCard title="パスワード変更">
      <form onSubmit={handleSubmit} className="flex flex-col gap-4" noValidate>
        {firstLogin ? (
          <Alert tone="info">初回ログインのため、パスワードを変更してください。変更するまで他の画面は使えません。</Alert>
        ) : null}
        {error ? <Alert tone="error">{error}</Alert> : null}
        <p className="text-sm">
          ログイン中：<span className="font-semibold">{state.user.display_name}</span>（{state.user.username}）
        </p>
        <TextField
          label="現在のパスワード"
          type="password"
          autoComplete="current-password"
          required
          value={current}
          onChange={(event) => setCurrent(event.target.value)}
        />
        <TextField
          label="新しいパスワード"
          type="password"
          autoComplete="new-password"
          required
          minLength={PASSWORD_MIN_LENGTH}
          hint={`${PASSWORD_MIN_LENGTH} 文字以上。現在のパスワードとは別のものにしてください。`}
          value={next}
          onChange={(event) => setNext(event.target.value)}
        />
        <TextField
          label="新しいパスワード（確認）"
          type="password"
          autoComplete="new-password"
          required
          value={confirm}
          onChange={(event) => setConfirm(event.target.value)}
        />
        <Button type="submit" disabled={submitting} className="mt-2 w-full">
          {submitting ? "変更しています…" : "パスワードを変更する"}
        </Button>
        {firstLogin ? null : (
          <Link href="/" className="text-center text-sm text-primary underline-offset-4 hover:underline">
            変更せずに戻る
          </Link>
        )}
      </form>
    </AuthCard>
  );
}
