"use client";

import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { Suspense, useCallback, useEffect, useMemo, useState } from "react";

import { AuthLoading } from "@/components/AuthStatus";
import { UploadPanel } from "@/components/documents/UploadPanel";
import { StatusBadge } from "@/components/StatusBadge";
import { Alert } from "@/components/ui/Alert";
import { Button } from "@/components/ui/Button";
import {
  api,
  type BulkApproveResult,
  type DocumentItem,
  type DocumentStatus,
  type User,
} from "@/lib/api/client";
import { NETWORK_ERROR_MESSAGE, apiErrorMessage } from "@/lib/api/errors";
import { useAuth } from "@/lib/auth/AuthProvider";
import {
  STATUS_LABELS,
  STATUS_ORDER,
  canBulkApprove,
  formatConfidence,
  formatDateTime,
  isStatus,
} from "@/lib/documents";
import { useSystemInfo } from "@/lib/useSystemInfo";

const POLL_INTERVAL_MS = 5000;
const PAGE_SIZE = 100;
const MAX_LIMIT = 500;
const LOAD_FAILED = "文書一覧を読み込めませんでした。";

type Counts = Record<DocumentStatus, number>;

type LoadResult =
  | { ok: true; documents: DocumentItem[]; counts: Counts; total: number }
  | { ok: false; message: string };

/** 一覧とステータス別件数をまとめて取得する（状態は変えない）。 */
async function fetchDocuments(status: DocumentStatus | null, limit: number): Promise<LoadResult> {
  try {
    const [list, summary] = await Promise.all([
      api.GET("/api/v1/documents", { params: { query: { status, limit } } }),
      api.GET("/api/v1/documents/status-counts"),
    ]);
    if (list.data && summary.data) {
      return { ok: true, documents: list.data, counts: summary.data.counts as Counts, total: summary.data.total };
    }
    return { ok: false, message: apiErrorMessage(list.error ?? summary.error, LOAD_FAILED) };
  } catch {
    return { ok: false, message: NETWORK_ERROR_MESSAGE };
  }
}

function DocumentsView({ user }: { user: User }) {
  const router = useRouter();
  const searchParams = useSearchParams();
  const statusParam = searchParams.get("status");
  const status: DocumentStatus | null = isStatus(statusParam) ? statusParam : null;
  const systemInfo = useSystemInfo();

  const [documents, setDocuments] = useState<DocumentItem[] | null>(null);
  const [counts, setCounts] = useState<Counts | null>(null);
  const [total, setTotal] = useState(0);
  const [limit, setLimit] = useState(PAGE_SIZE);
  const [error, setError] = useState<string | null>(null);
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [bulkBusy, setBulkBusy] = useState(false);
  const [bulkResult, setBulkResult] = useState<BulkApproveResult | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);

  const applyResult = useCallback((result: LoadResult) => {
    if (result.ok) {
      setDocuments(result.documents);
      setCounts(result.counts);
      setTotal(result.total);
      setError(null);
    } else {
      setError(result.message);
    }
  }, []);

  const load = useCallback(async () => {
    applyResult(await fetchDocuments(status, limit));
  }, [status, limit, applyResult]);

  // 絞り込みや件数を変えたら読み直す。結果は届いたときに反映する（画面を離れていたら反映しない）。
  useEffect(() => {
    let active = true;
    void fetchDocuments(status, limit).then((result) => {
      if (active) {
        applyResult(result);
      }
    });
    return () => {
      active = false;
    };
  }, [status, limit, applyResult]);

  // 処理中（PENDING）の文書があるあいだは5秒ごとに読み直す。
  const hasPending = (counts?.PENDING ?? 0) > 0;
  useEffect(() => {
    if (!hasPending) {
      return;
    }
    const timer = window.setInterval(() => void load(), POLL_INTERVAL_MS);
    return () => window.clearInterval(timer);
  }, [hasPending, load]);

  const selectable = useMemo(
    () => (documents ?? []).filter((document) => canBulkApprove(user, document)),
    [documents, user],
  );
  const selectedIds = selectable.filter((document) => selected.has(document.document_id)).map((d) => d.document_id);

  function changeStatus(next: DocumentStatus | null) {
    setSelected(new Set());
    setBulkResult(null);
    setLimit(PAGE_SIZE);
    router.replace(next ? `/documents?status=${next}` : "/documents");
  }

  function toggle(documentId: string) {
    setSelected((current) => {
      const next = new Set(current);
      if (next.has(documentId)) {
        next.delete(documentId);
      } else {
        next.add(documentId);
      }
      return next;
    });
  }

  function toggleAll() {
    setSelected((current) =>
      selectedIds.length === selectable.length && selectable.length > 0
        ? new Set()
        : new Set([...current, ...selectable.map((document) => document.document_id)]),
    );
  }

  async function approveSelected() {
    if (selectedIds.length === 0) {
      return;
    }
    if (!window.confirm(`選択した ${selectedIds.length} 件を AI の抽出結果のまま承認し、正式フォルダへ移動します。よろしいですか？`)) {
      return;
    }
    setBulkBusy(true);
    setActionError(null);
    try {
      const { data, error: apiError } = await api.POST("/api/v1/documents/approve-bulk", {
        body: { document_ids: selectedIds },
      });
      if (data) {
        setBulkResult(data);
        setSelected(new Set());
        await load();
      } else {
        setActionError(apiErrorMessage(apiError, "一括承認できませんでした。"));
      }
    } catch {
      setActionError(NETWORK_ERROR_MESSAGE);
    } finally {
      setBulkBusy(false);
    }
  }

  async function retry(documentId: string) {
    setActionError(null);
    try {
      const { error: apiError, response } = await api.POST("/api/v1/documents/{document_id}/retry", {
        params: { path: { document_id: documentId } },
      });
      if (!response.ok) {
        setActionError(apiErrorMessage(apiError, "再処理できませんでした。"));
      }
      await load();
    } catch {
      setActionError(NETWORK_ERROR_MESSAGE);
    }
  }

  const tabs: { key: DocumentStatus | null; label: string; count: number | null }[] = [
    { key: null, label: "すべて", count: counts ? total : null },
    ...STATUS_ORDER.map((key) => ({ key, label: STATUS_LABELS[key], count: counts ? counts[key] : null })),
  ];
  const isApprover = user.role === "APPROVER";
  const isRegistrar = user.role === "REGISTRAR";
  const shownLimitReached = documents !== null && documents.length >= limit && limit < MAX_LIMIT;

  return (
    <div className="flex flex-col gap-6">
      <div className="flex flex-wrap items-end justify-between gap-4">
        <div>
          <h1 className="text-2xl font-bold text-primary">文書一覧</h1>
          <div aria-hidden="true" className="mt-2 h-1 w-16 rounded bg-accent-gold" />
        </div>
        {hasPending ? (
          <p role="status" className="text-sm text-text/80">
            解析中の文書があります（5秒ごとに自動で更新します）
          </p>
        ) : null}
      </div>

      {isRegistrar ? <UploadPanel maxUploadMb={systemInfo?.max_upload_mb ?? null} onUploaded={() => void load()} /> : null}

      <nav aria-label="ステータスで絞り込む" className="flex flex-wrap gap-2">
        {tabs.map((tab) => {
          const active = tab.key === status;
          return (
            <button
              key={tab.key ?? "all"}
              type="button"
              aria-pressed={active}
              onClick={() => changeStatus(tab.key)}
              className={`rounded-full border px-3 py-1 text-sm ${
                active ? "border-primary bg-primary text-on-primary" : "border-primary/30 bg-on-primary text-primary hover:bg-primary/5"
              }`}
            >
              {tab.label}
              {tab.count !== null ? <span className="ml-1 font-semibold">{tab.count}</span> : null}
            </button>
          );
        })}
      </nav>

      {error ? <Alert tone="error">{error}</Alert> : null}
      {actionError ? <Alert tone="error">{actionError}</Alert> : null}

      {isApprover ? (
        <div className="flex flex-wrap items-center gap-3 rounded-lg border border-primary/20 bg-on-primary p-3">
          <span className="text-sm">
            一括承認の対象は<strong>承認待ち</strong>の文書だけです（要確認は1件ずつ確認して承認します。自分で登録した文書は選べません）。
          </span>
          <Button
            onClick={() => void approveSelected()}
            disabled={bulkBusy || selectedIds.length === 0}
            variant="approve"
            className="ml-auto"
          >
            {bulkBusy ? "承認しています…" : `選択した ${selectedIds.length} 件を一括承認`}
          </Button>
        </div>
      ) : null}

      {bulkResult ? (
        <div role="status" className="flex flex-col gap-2 rounded-lg border border-primary/20 bg-on-primary p-3 text-sm">
          <p>
            <span className="font-semibold text-approved-strong">✓ 成功 {bulkResult.succeeded.length} 件</span>
            <span className="ml-3 font-semibold text-failed">× 失敗 {bulkResult.failed.length} 件</span>
          </p>
          {bulkResult.failed.length > 0 ? (
            <ul className="list-inside list-disc text-failed-on-bg">
              {bulkResult.failed.map((failure) => {
                const name = documents?.find((d) => d.document_id === failure.document_id)?.filename;
                return (
                  <li key={failure.document_id}>
                    {name ?? failure.document_id}：{failure.message}
                  </li>
                );
              })}
            </ul>
          ) : null}
        </div>
      ) : null}

      {documents === null ? (
        <AuthLoading />
      ) : documents.length === 0 ? (
        <p className="rounded-lg border border-primary/20 bg-on-primary p-8 text-center text-sm text-text/80">
          {status ? `「${STATUS_LABELS[status]}」の文書はありません。` : "まだ文書が登録されていません。"}
        </p>
      ) : (
        <div className="overflow-x-auto rounded-lg border border-primary/20 bg-on-primary">
          <table className="w-full text-left text-sm">
            <caption className="sr-only">文書一覧（新しい順）</caption>
            <thead className="border-b border-primary/20 bg-primary/5 text-xs text-text/80">
              <tr>
                {isApprover ? (
                  <th scope="col" className="w-10 px-3 py-2">
                    <input
                      type="checkbox"
                      aria-label="承認待ちの文書をすべて選択"
                      checked={selectable.length > 0 && selectedIds.length === selectable.length}
                      disabled={selectable.length === 0}
                      onChange={toggleAll}
                    />
                  </th>
                ) : null}
                <th scope="col" className="px-3 py-2">ファイル名</th>
                <th scope="col" className="px-3 py-2">ステータス</th>
                <th scope="col" className="px-3 py-2">文書種別</th>
                <th scope="col" className="px-3 py-2 text-right">確信度</th>
                <th scope="col" className="px-3 py-2">登録者</th>
                <th scope="col" className="px-3 py-2">登録日時</th>
                <th scope="col" className="px-3 py-2"><span className="sr-only">操作</span></th>
              </tr>
            </thead>
            <tbody>
              {documents.map((document) => {
                const eligible = canBulkApprove(user, document);
                return (
                  <tr key={document.document_id} className="border-b border-primary/10 last:border-b-0 hover:bg-primary/5">
                    {isApprover ? (
                      <td className="px-3 py-2">
                        {eligible ? (
                          <input
                            type="checkbox"
                            aria-label={`${document.filename} を選択`}
                            checked={selected.has(document.document_id)}
                            onChange={() => toggle(document.document_id)}
                          />
                        ) : null}
                      </td>
                    ) : null}
                    <td className="max-w-xs px-3 py-2">
                      <Link href={`/documents/${document.document_id}`} className="font-medium text-primary underline-offset-4 hover:underline break-all">
                        {document.filename}
                      </Link>
                    </td>
                    <td className="px-3 py-2">
                      <StatusBadge status={document.status} />
                    </td>
                    <td className="px-3 py-2">{document.metadata?.document_type ?? "―"}</td>
                    <td className="px-3 py-2 text-right tabular-nums">{formatConfidence(document)}</td>
                    <td className="px-3 py-2">{document.uploaded_by_name ?? "―"}</td>
                    <td className="px-3 py-2 whitespace-nowrap tabular-nums">{formatDateTime(document.created_at)}</td>
                    <td className="px-3 py-2 text-right">
                      {isRegistrar && document.status === "FAILED" ? (
                        <Button variant="outline" className="px-2 py-1 text-xs" onClick={() => void retry(document.document_id)}>
                          再処理
                        </Button>
                      ) : null}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}

      {shownLimitReached ? (
        <div className="text-center">
          <Button variant="outline" onClick={() => setLimit((current) => Math.min(current + PAGE_SIZE, MAX_LIMIT))}>
            さらに表示する
          </Button>
        </div>
      ) : null}
    </div>
  );
}

function DocumentsPageContent() {
  const { state } = useAuth();
  if (state.status !== "authenticated") {
    return null;
  }
  return <DocumentsView user={state.user} />;
}

/** 文書一覧・アップロード画面。 */
export default function DocumentsPage() {
  return (
    <Suspense fallback={<AuthLoading />}>
      <DocumentsPageContent />
    </Suspense>
  );
}
