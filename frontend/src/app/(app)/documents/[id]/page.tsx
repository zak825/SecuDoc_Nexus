"use client";

import Link from "next/link";
import { useParams } from "next/navigation";
import { useCallback, useEffect, useState } from "react";

import { AuthLoading } from "@/components/AuthStatus";
import { DocumentPreview } from "@/components/review/DocumentPreview";
import { ReviewForm } from "@/components/review/ReviewForm";
import { StatusBadge } from "@/components/StatusBadge";
import { Alert } from "@/components/ui/Alert";
import { Button } from "@/components/ui/Button";
import { api, type DocumentItem, type User } from "@/lib/api/client";
import { NETWORK_ERROR_MESSAGE, apiErrorMessage } from "@/lib/api/errors";
import { useAuth } from "@/lib/auth/AuthProvider";
import { STATUS_LABELS, formatDateTime, isOwnDocument } from "@/lib/documents";

const POLL_INTERVAL_MS = 5000;
// 確認フォームの「次の文書へ」と同じ見た目（承認後も同じ位置・同じ形で出す）。
const NEXT_LINK_CLASS =
  "inline-flex items-center rounded-md border border-primary px-4 py-2 text-sm font-semibold text-primary hover:bg-primary/5";
const REVIEWABLE = new Set(["AWAITING_APPROVAL", "NEEDS_REVIEW"]);

type Loaded = { ok: true; document: DocumentItem } | { ok: false; message: string; notFound: boolean };

async function fetchDocument(documentId: string): Promise<Loaded> {
  try {
    const { data, error, response } = await api.GET("/api/v1/documents/{document_id}", {
      params: { path: { document_id: documentId } },
    });
    if (data) {
      return { ok: true, document: data };
    }
    return {
      ok: false,
      message: apiErrorMessage(error, "文書を読み込めませんでした。"),
      notFound: response.status === 404,
    };
  } catch {
    return { ok: false, message: NETWORK_ERROR_MESSAGE, notFound: false };
  }
}

/** 同じステータスで、自分が承認できる次の文書を探す（一覧は新しい順）。 */
async function findNextDocumentId(user: User, current: DocumentItem): Promise<string | null> {
  if (user.role !== "APPROVER" || !REVIEWABLE.has(current.status)) {
    return null;
  }
  try {
    const { data } = await api.GET("/api/v1/documents", {
      params: { query: { status: current.status, limit: 200 } },
    });
    if (!data) {
      return null;
    }
    const candidates = data.filter((item) => !isOwnDocument(user, item));
    const index = candidates.findIndex((item) => item.document_id === current.document_id);
    const after = index >= 0 ? candidates.slice(index + 1) : candidates;
    const next = after[0] ?? candidates.find((item) => item.document_id !== current.document_id);
    return next ? next.document_id : null;
  } catch {
    return null;
  }
}

function DocumentDetail({ user, documentId }: { user: User; documentId: string }) {
  const [loaded, setLoaded] = useState<Loaded | null>(null);
  const [nextId, setNextId] = useState<string | null>(null);
  const [approved, setApproved] = useState<DocumentItem | null>(null);
  const [retryError, setRetryError] = useState<string | null>(null);

  useEffect(() => {
    let active = true;
    void fetchDocument(documentId).then((result) => {
      if (active) {
        setLoaded(result);
      }
    });
    return () => {
      active = false;
    };
  }, [documentId]);

  const document = loaded?.ok ? loaded.document : null;
  const status = document?.status ?? null;

  // 解析中のあいだは5秒ごとに読み直す。
  useEffect(() => {
    if (status !== "PENDING") {
      return;
    }
    const timer = window.setInterval(() => {
      void fetchDocument(documentId).then(setLoaded);
    }, POLL_INTERVAL_MS);
    return () => window.clearInterval(timer);
  }, [status, documentId]);

  // 承認者が次に確認する文書を用意する（承認した後も、承認前に見つけた次の文書を案内する）。
  useEffect(() => {
    if (!document || !REVIEWABLE.has(document.status)) {
      return;
    }
    let active = true;
    void findNextDocumentId(user, document).then((id) => {
      if (active) {
        setNextId(id);
      }
    });
    return () => {
      active = false;
    };
  }, [user, document]);

  const handleSaved = useCallback((saved: DocumentItem) => setLoaded({ ok: true, document: saved }), []);
  const handleApproved = useCallback((result: DocumentItem) => {
    setApproved(result);
    setLoaded({ ok: true, document: result });
  }, []);

  async function retry() {
    setRetryError(null);
    try {
      const { data, error } = await api.POST("/api/v1/documents/{document_id}/retry", {
        params: { path: { document_id: documentId } },
      });
      if (data) {
        setLoaded({ ok: true, document: data });
      } else {
        setRetryError(apiErrorMessage(error, "再処理できませんでした。"));
      }
    } catch {
      setRetryError(NETWORK_ERROR_MESSAGE);
    }
  }

  if (loaded === null) {
    return <AuthLoading />;
  }
  if (!loaded.ok) {
    return (
      <div className="flex flex-col gap-4">
        <Alert tone="error">{loaded.notFound ? "指定された文書が見つかりません。" : loaded.message}</Alert>
        <Link href="/documents" className="text-primary underline underline-offset-4">
          文書一覧に戻る
        </Link>
      </div>
    );
  }

  const current = loaded.document;
  const own = isOwnDocument(user, current);
  const editable = user.role === "APPROVER" && REVIEWABLE.has(current.status) && approved === null;
  const nextHref = nextId ? `/documents/${nextId}` : null;
  const listHref = REVIEWABLE.has(current.status) ? `/documents?status=${current.status}` : "/documents";

  return (
    <div className="flex flex-col gap-4">
      <div className="flex flex-wrap items-center gap-3">
        <Link href={listHref} className="text-sm text-primary underline-offset-4 hover:underline">
          ← 一覧に戻る
        </Link>
        {user.role === "ADMIN" ? (
          <Link
            href={`/admin/audit-logs?document_id=${encodeURIComponent(current.document_id)}`}
            className="ml-auto text-sm text-primary underline-offset-4 hover:underline"
          >
            この文書の操作履歴
          </Link>
        ) : null}
      </div>

      <header className="flex flex-col gap-1">
        <div className="flex flex-wrap items-center gap-3">
          <h1 className="text-xl font-bold text-primary break-all">{current.filename}</h1>
          <StatusBadge status={current.status} />
        </div>
        <p className="text-xs text-text/75">
          登録：{current.uploaded_by_name ?? "―"}（{formatDateTime(current.created_at)}）
          {current.approved_at ? `　承認：${current.approved_by_name ?? "―"}（${formatDateTime(current.approved_at)}）` : ""}
          {current.is_manually_corrected ? "　人手修正あり" : ""}
        </p>
      </header>

      {approved ? (
        <div role="status" className="flex flex-wrap items-center gap-3 rounded-lg border border-approved bg-approved-bg p-4 text-sm text-approved-on-bg">
          <span className="font-semibold">✓ 承認して正式フォルダへ移動しました。</span>
          <span className="font-mono break-all">{approved.destination_path?.split("/").slice(-3).join("/")}</span>
        </div>
      ) : null}

      <div className="grid gap-6 lg:grid-cols-2">
        <div className="lg:sticky lg:top-4 lg:h-[calc(100dvh-8rem)]">
          <DocumentPreview documentId={current.document_id} filename={current.filename} />
        </div>

        <div className="flex flex-col gap-4">
          {current.status === "PENDING" ? (
            <Alert tone="info">AI が解析しています。終わると自動で表示が切り替わります（5秒ごとに確認）。</Alert>
          ) : null}
          {current.status === "FAILED" ? (
            <div className="flex flex-col gap-3">
              <Alert tone="error">{current.error_message ?? "処理に失敗しました。"}</Alert>
              {user.role === "REGISTRAR" ? (
                <Button variant="outline" onClick={() => void retry()} className="self-start">
                  再処理する
                </Button>
              ) : null}
              {retryError ? <Alert tone="error">{retryError}</Alert> : null}
            </div>
          ) : null}
          {current.error_message && current.status !== "FAILED" ? <Alert tone="info">{current.error_message}</Alert> : null}
          {current.metadata ? (
            <ReviewForm
              key={current.document_id}
              document={current}
              editable={editable}
              ownDocument={own}
              onSaved={handleSaved}
              onApproved={handleApproved}
              nextHref={nextHref}
            />
          ) : null}
          {approved ? (
            // 承認すると確認フォームのボタン列が消えるため、同じ位置に次の操作を出す。
            <div className="flex flex-wrap items-center gap-3">
              {nextHref ? (
                <Link href={nextHref} className={NEXT_LINK_CLASS}>
                  次の文書へ →
                </Link>
              ) : (
                <p className="text-sm text-text/75">次に確認する文書はありません。</p>
              )}
              <Link href={listHref} className="text-sm text-primary underline-offset-4 hover:underline">
                一覧に戻る
              </Link>
            </div>
          ) : null}
          {!editable && current.metadata && user.role === "APPROVER" && approved === null ? (
            <p className="text-sm text-text/75">「{STATUS_LABELS[current.status]}」の文書は修正・承認できません。</p>
          ) : null}
        </div>
      </div>
    </div>
  );
}

function DocumentDetailContent() {
  const { state } = useAuth();
  const params = useParams<{ id: string }>();
  if (state.status !== "authenticated" || !params.id) {
    return null;
  }
  return <DocumentDetail user={state.user} documentId={params.id} />;
}

/** 2画面対比の確認画面（左：原本プレビュー、右：抽出結果の確認・修正・承認）。 */
export default function DocumentDetailPage() {
  return <DocumentDetailContent />;
}
