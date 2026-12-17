"use client";

import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { Suspense, useEffect, useState, type FormEvent } from "react";

import { AuthLoading } from "@/components/AuthStatus";
import { AdminHeading, AdminOnly } from "@/components/admin/AdminOnly";
import { Alert } from "@/components/ui/Alert";
import { Button } from "@/components/ui/Button";
import { api, type AuditAction, type AuditLogEntry, type User } from "@/lib/api/client";
import { NETWORK_ERROR_MESSAGE, apiErrorMessage } from "@/lib/api/errors";
import { ACTIONS, ACTION_LABELS, summarizeDetail } from "@/lib/audit";
import { formatDateTime } from "@/lib/documents";

const PAGE_SIZE = 50;

interface Filters {
  dateFrom: string;
  dateTo: string;
  action: AuditAction | "";
  actorId: string;
  documentId: string;
}

type Page = { ok: true; entries: AuditLogEntry[]; hasNext: boolean } | { ok: false; message: string };

/** 日付入力（現地の日付）を、その日の始まり・終わりの日時（ISO 8601）にする。 */
function dayBoundary(value: string, end: boolean): string | undefined {
  if (!value) {
    return undefined;
  }
  return new Date(`${value}T${end ? "23:59:59.999" : "00:00:00"}`).toISOString();
}

async function fetchPage(filters: Filters, page: number): Promise<Page> {
  try {
    const { data, error } = await api.GET("/api/v1/audit-logs", {
      params: {
        query: {
          date_from: dayBoundary(filters.dateFrom, false),
          date_to: dayBoundary(filters.dateTo, true),
          action: filters.action || undefined,
          actor_id: filters.actorId || undefined,
          document_id: filters.documentId.trim() || undefined,
          limit: PAGE_SIZE + 1,
          offset: page * PAGE_SIZE,
        },
      },
    });
    if (!data) {
      return { ok: false, message: apiErrorMessage(error, "監査ログを読み込めませんでした。") };
    }
    return { ok: true, entries: data.slice(0, PAGE_SIZE), hasNext: data.length > PAGE_SIZE };
  } catch {
    return { ok: false, message: NETWORK_ERROR_MESSAGE };
  }
}

function AuditLogsView({ initialDocumentId }: { initialDocumentId: string }) {
  const [draft, setDraft] = useState<Filters>({ dateFrom: "", dateTo: "", action: "", actorId: "", documentId: initialDocumentId });
  const [applied, setApplied] = useState<Filters>(draft);
  const [page, setPage] = useState(0);
  const [result, setResult] = useState<Page | null>(null);
  const [users, setUsers] = useState<User[]>([]);

  useEffect(() => {
    let active = true;
    api
      .GET("/api/v1/users")
      .then(({ data }) => {
        if (active && data) {
          setUsers(data);
        }
      })
      .catch(() => {
        // 利用者の一覧が取れなくても、ログの閲覧はできる。
      });
    return () => {
      active = false;
    };
  }, []);

  useEffect(() => {
    let active = true;
    void fetchPage(applied, page).then((next) => {
      if (active) {
        setResult(next);
      }
    });
    return () => {
      active = false;
    };
  }, [applied, page]);

  function search(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setPage(0);
    setApplied({ ...draft });
  }

  function clear() {
    const empty: Filters = { dateFrom: "", dateTo: "", action: "", actorId: "", documentId: "" };
    setDraft(empty);
    setPage(0);
    setApplied(empty);
  }

  const inputClass = "rounded-md border border-primary/40 bg-on-primary px-3 py-2 text-sm";

  return (
    <div className="flex flex-col gap-6">
      <AdminHeading
        title="監査ログ"
        description="誰が・いつ・何をしたか（登録・AI 抽出・修正・承認・閲覧・出力・利用者の変更）を新しい順に表示します。監査ログは追記専用で、変更・削除はできません。"
      />

      <form onSubmit={search} className="grid gap-4 rounded-lg border border-primary/20 bg-on-primary p-5 sm:grid-cols-2 lg:grid-cols-5">
        <div className="flex flex-col gap-1">
          <label htmlFor="audit-from" className="text-sm font-semibold">期間（から）</label>
          <input id="audit-from" type="date" value={draft.dateFrom} onChange={(event) => setDraft({ ...draft, dateFrom: event.target.value })} className={inputClass} />
        </div>
        <div className="flex flex-col gap-1">
          <label htmlFor="audit-to" className="text-sm font-semibold">期間（まで）</label>
          <input id="audit-to" type="date" value={draft.dateTo} onChange={(event) => setDraft({ ...draft, dateTo: event.target.value })} className={inputClass} />
        </div>
        <div className="flex flex-col gap-1">
          <label htmlFor="audit-action" className="text-sm font-semibold">操作</label>
          <select id="audit-action" value={draft.action} onChange={(event) => setDraft({ ...draft, action: event.target.value as AuditAction | "" })} className={inputClass}>
            <option value="">すべて</option>
            {ACTIONS.map((action) => (
              <option key={action} value={action}>{ACTION_LABELS[action]}</option>
            ))}
          </select>
        </div>
        <div className="flex flex-col gap-1">
          <label htmlFor="audit-actor" className="text-sm font-semibold">利用者</label>
          <select id="audit-actor" value={draft.actorId} onChange={(event) => setDraft({ ...draft, actorId: event.target.value })} className={inputClass}>
            <option value="">すべて</option>
            {users.map((user) => (
              <option key={user.id} value={user.id}>{user.display_name}（{user.username}）</option>
            ))}
          </select>
        </div>
        <div className="flex flex-col gap-1">
          <label htmlFor="audit-document" className="text-sm font-semibold">文書ID</label>
          <input id="audit-document" value={draft.documentId} onChange={(event) => setDraft({ ...draft, documentId: event.target.value })} className={`${inputClass} font-mono`} placeholder="文書詳細から移動すると入ります" />
        </div>
        <div className="flex gap-3 sm:col-span-2 lg:col-span-5">
          <Button type="submit">絞り込む</Button>
          <Button variant="outline" onClick={clear}>条件をクリア</Button>
        </div>
      </form>

      {result === null ? <AuthLoading /> : null}
      {result && !result.ok ? <Alert tone="error">{result.message}</Alert> : null}
      {result && result.ok ? (
        result.entries.length === 0 ? (
          <p className="rounded-lg border border-primary/20 bg-on-primary p-8 text-center text-sm text-text/80">条件に合う記録はありません。</p>
        ) : (
          <div className="overflow-x-auto rounded-lg border border-primary/20 bg-on-primary">
            <table className="w-full text-left text-sm">
              <caption className="sr-only">監査ログ（新しい順）</caption>
              <thead className="border-b border-primary/20 bg-primary/5 text-xs text-text/80">
                <tr>
                  <th scope="col" className="px-3 py-2">日時</th>
                  <th scope="col" className="px-3 py-2">操作</th>
                  <th scope="col" className="px-3 py-2">操作者</th>
                  <th scope="col" className="px-3 py-2">文書</th>
                  <th scope="col" className="px-3 py-2">内容</th>
                </tr>
              </thead>
              <tbody>
                {result.entries.map((entry) => {
                  const lines = summarizeDetail(entry);
                  return (
                    <tr key={entry.id} className="border-b border-primary/10 align-top last:border-b-0">
                      <td className="px-3 py-2 whitespace-nowrap tabular-nums">{formatDateTime(entry.created_at)}</td>
                      <td className="px-3 py-2 whitespace-nowrap font-semibold">
                        {entry.action === "LOGIN_FAILED" ? <span className="text-failed">× </span> : null}
                        {ACTION_LABELS[entry.action]}
                      </td>
                      <td className="px-3 py-2 whitespace-nowrap">{entry.actor_name ?? <span className="text-text/70">システム</span>}</td>
                      <td className="px-3 py-2">
                        {entry.document_id ? (
                          <Link href={`/documents/${entry.document_id}`} className="text-primary underline-offset-4 hover:underline break-all">
                            {entry.document_filename ?? entry.document_id}
                          </Link>
                        ) : (
                          "―"
                        )}
                      </td>
                      <td className="px-3 py-2">
                        {lines.length > 0 ? (
                          <ul className="flex flex-col gap-0.5">
                            {lines.map((line, index) => (
                              <li key={index} className="break-all">{line}</li>
                            ))}
                          </ul>
                        ) : (
                          "―"
                        )}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )
      ) : null}

      {result && result.ok ? (
        <div className="flex items-center justify-center gap-4 text-sm">
          <Button variant="outline" disabled={page === 0} onClick={() => setPage(page - 1)}>← 新しい記録</Button>
          <span className="tabular-nums">{page + 1} ページ目</span>
          <Button variant="outline" disabled={!result.hasNext} onClick={() => setPage(page + 1)}>古い記録 →</Button>
        </div>
      ) : null}
    </div>
  );
}

function AuditLogsContent() {
  const searchParams = useSearchParams();
  const documentId = searchParams.get("document_id") ?? "";
  return <AdminOnly>{() => <AuditLogsView key={documentId} initialDocumentId={documentId} />}</AdminOnly>;
}

/** 管理画面：監査ログの閲覧。 */
export default function AuditLogsPage() {
  return (
    <Suspense fallback={<AuthLoading />}>
      <AuditLogsContent />
    </Suspense>
  );
}
