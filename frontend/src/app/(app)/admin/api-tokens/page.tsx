"use client";

import { useEffect, useState, type FormEvent } from "react";

import { AdminHeading, AdminOnly } from "@/components/admin/AdminOnly";
import { Alert } from "@/components/ui/Alert";
import { Button } from "@/components/ui/Button";
import { TextField } from "@/components/ui/TextField";
import { api, type ApiTokenInfo } from "@/lib/api/client";
import { NETWORK_ERROR_MESSAGE, apiErrorMessage } from "@/lib/api/errors";
import { formatDateTime } from "@/lib/documents";

type Issued = { name: string; token: string };

async function fetchTokens(): Promise<ApiTokenInfo[] | string> {
  try {
    const { data, error } = await api.GET("/api/v1/api-tokens");
    return data ?? apiErrorMessage(error, "API トークンの一覧を読み込めませんでした。");
  } catch {
    return NETWORK_ERROR_MESSAGE;
  }
}

function ApiTokensView() {
  const [tokens, setTokens] = useState<ApiTokenInfo[] | null>(null);
  const [name, setName] = useState("");
  const [issued, setIssued] = useState<Issued | null>(null);
  const [copied, setCopied] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    let active = true;
    void fetchTokens().then((result) => {
      if (!active) {
        return;
      }
      if (typeof result === "string") {
        setError(result);
      } else {
        setTokens(result);
      }
    });
    return () => {
      active = false;
    };
  }, []);

  async function issue(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setBusy(true);
    setError(null);
    setCopied(false);
    try {
      const { data, error: apiError } = await api.POST("/api/v1/api-tokens", { body: { name } });
      if (data) {
        setIssued({ name: data.name, token: data.token });
        const { token: _plaintext, ...info } = data;
        void _plaintext;
        setTokens((current) => [info, ...(current ?? [])]);
        setName("");
      } else {
        setError(apiErrorMessage(apiError, "API トークンを発行できませんでした。"));
      }
    } catch {
      setError(NETWORK_ERROR_MESSAGE);
    } finally {
      setBusy(false);
    }
  }

  async function revoke(token: ApiTokenInfo) {
    if (!window.confirm(`「${token.name}」を失効させます。このトークンを使っている連携は止まります。よろしいですか？`)) {
      return;
    }
    setError(null);
    try {
      const { data, error: apiError } = await api.POST("/api/v1/api-tokens/{token_id}/revoke", {
        params: { path: { token_id: token.id } },
      });
      if (data) {
        setTokens((current) => (current ?? []).map((item) => (item.id === data.id ? data : item)));
      } else {
        setError(apiErrorMessage(apiError, "失効できませんでした。"));
      }
    } catch {
      setError(NETWORK_ERROR_MESSAGE);
    }
  }

  async function copy(token: string) {
    try {
      await navigator.clipboard.writeText(token);
      setCopied(true);
    } catch {
      setCopied(false);
    }
  }

  return (
    <div className="flex flex-col gap-6">
      <AdminHeading
        title="API トークン"
        description="外部システムが承認済み文書（/api/v1/approved）を読み取るための、読み取り専用のトークンです。サーバーにはハッシュだけを保存し、平文は発行時に1回だけ表示します。"
      />

      <form onSubmit={issue} className="flex flex-col gap-4 rounded-lg border border-primary/20 bg-on-primary p-5" noValidate>
        <h2 className="font-bold text-primary">トークンを発行</h2>
        <div className="grid items-end gap-4 sm:grid-cols-3">
          <div className="sm:col-span-2">
            <TextField label="名前（連携先）" hint="例：文書管理システム連携" value={name} maxLength={128} onChange={(event) => setName(event.target.value)} />
          </div>
          <Button type="submit" disabled={busy || !name.trim()}>
            {busy ? "発行しています…" : "発行する"}
          </Button>
        </div>
      </form>

      {issued ? (
        <section aria-live="polite" className="flex flex-col gap-3 rounded-lg border-2 border-review bg-review-bg p-5 text-review-on-bg">
          <h2 className="font-bold">! 「{issued.name}」のトークン（この画面を離れると二度と表示できません）</h2>
          <code className="block break-all rounded border border-review/60 bg-on-primary px-3 py-2 font-mono text-sm text-text">{issued.token}</code>
          <div className="flex flex-wrap items-center gap-3">
            <Button variant="outline" onClick={() => void copy(issued.token)}>{copied ? "コピーしました" : "コピー"}</Button>
            <Button variant="outline" onClick={() => setIssued(null)}>控えたので閉じる</Button>
          </div>
          <p className="text-sm">
            使い方：<code className="font-mono">Authorization: Bearer &lt;トークン&gt;</code> を付けて <code className="font-mono">GET /api/v1/approved</code> を呼びます。
          </p>
        </section>
      ) : null}

      {error ? <Alert tone="error">{error}</Alert> : null}

      <div className="overflow-x-auto rounded-lg border border-primary/20 bg-on-primary">
        <table className="w-full text-left text-sm">
          <caption className="sr-only">発行済みの API トークン</caption>
          <thead className="border-b border-primary/20 bg-primary/5 text-xs text-text/80">
            <tr>
              <th scope="col" className="px-3 py-2">名前</th>
              <th scope="col" className="px-3 py-2">識別子</th>
              <th scope="col" className="px-3 py-2">発行日時</th>
              <th scope="col" className="px-3 py-2">最終利用</th>
              <th scope="col" className="px-3 py-2">状態</th>
              <th scope="col" className="px-3 py-2"><span className="sr-only">操作</span></th>
            </tr>
          </thead>
          <tbody>
            {tokens !== null && tokens.length === 0 ? (
              <tr>
                <td colSpan={6} className="px-3 py-6 text-center text-text/75">まだ発行していません。</td>
              </tr>
            ) : null}
            {(tokens ?? []).map((token) => (
              <tr key={token.id} className="border-b border-primary/10 last:border-b-0">
                <td className="px-3 py-2">{token.name}</td>
                <td className="px-3 py-2 font-mono">{token.token_prefix}…</td>
                <td className="px-3 py-2 whitespace-nowrap tabular-nums">{formatDateTime(token.created_at)}</td>
                <td className="px-3 py-2 whitespace-nowrap tabular-nums">{formatDateTime(token.last_used_at)}</td>
                <td className="px-3 py-2">
                  {token.revoked_at ? <span className="text-failed">× 失効（{formatDateTime(token.revoked_at)}）</span> : "有効"}
                </td>
                <td className="px-3 py-2 text-right">
                  {token.revoked_at ? null : (
                    <Button variant="outline" className="px-2 py-1 text-xs" onClick={() => void revoke(token)}>
                      失効させる
                    </Button>
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}

/** 管理画面：API トークンの発行と失効。 */
export default function ApiTokensPage() {
  return <AdminOnly>{() => <ApiTokensView />}</AdminOnly>;
}
