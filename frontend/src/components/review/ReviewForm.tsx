"use client";

import Link from "next/link";
import { useEffect, useId, useMemo, useState, type FormEvent } from "react";

import { Alert } from "@/components/ui/Alert";
import { Button } from "@/components/ui/Button";
import {
  api,
  type DestinationPreview,
  type DocumentItem,
  type FieldCheck,
  type MetadataDraft,
} from "@/lib/api/client";
import { NETWORK_ERROR_MESSAGE, apiErrorMessage } from "@/lib/api/errors";
import { DOCUMENT_TYPES, FIELD_LABELS, FIELD_NAMES, type FieldName } from "@/lib/documents";

const PREVIEW_DEBOUNCE_MS = 400;
const REQUIRED_FIELDS: readonly FieldName[] = ["document_type", "issue_date"];

type Draft = Record<FieldName, string>;

/** 文書の現在の値を入力欄の値（空欄は ""）にする。 */
export function draftFromDocument(document: DocumentItem): Draft {
  const metadata = document.metadata;
  return {
    document_type: metadata?.document_type ?? "",
    issue_date: metadata?.issue_date ?? "",
    document_number: metadata?.document_number ?? "",
    sender: metadata?.sender ?? "",
    recipient: metadata?.recipient ?? "",
  };
}

/** 入力欄の値を API に送る形（空欄は null）にする。 */
function toPayload(draft: Draft): MetadataDraft {
  const value = (text: string): string | null => (text.trim() === "" ? null : text.trim());
  return {
    document_type: value(draft.document_type),
    issue_date: value(draft.issue_date),
    document_number: value(draft.document_number),
    sender: value(draft.sender),
    recipient: value(draft.recipient),
  };
}

/** 疑いのある項目に添える説明。 */
function checkMessages(check: FieldCheck | undefined): string[] {
  if (!check || !check.suspicious) {
    return [];
  }
  const messages: string[] = [];
  if (check.missing) {
    messages.push("AI が値を読み取れませんでした。");
  }
  if (check.in_ocr === false) {
    messages.push("文書の文字（OCR）の中に見つかりません。読み違いの可能性があります。");
  }
  if (check.truncated === true) {
    messages.push("途中で切れている可能性があります（部署名などの欠落）。");
  }
  if (check.rule_match === false) {
    messages.push("書式から読み取った値と一致しません。");
  }
  if (check.allowed_value === false) {
    messages.push("決められた文書種別ではありません。");
  }
  return messages;
}

interface ReviewFormProps {
  document: DocumentItem;
  /** 承認者として操作できるか（権限と状態）。false なら読み取り専用。 */
  editable: boolean;
  /** 自分で登録した文書（職務分離のため承認できない）。 */
  ownDocument: boolean;
  onSaved: (document: DocumentItem) => void;
  onApproved: (document: DocumentItem) => void;
  nextHref: string | null;
}

/**
 * 右側の確認フォーム：5項目・確信度・疑わしい項目の強調・標準ファイル名と保存先のプレビュー・
 * 下書き保存・「承認して移動」。命名規則はバックエンドの destination-preview に任せる。
 */
export function ReviewForm({ document, editable, ownDocument, onSaved, onApproved, nextHref }: ReviewFormProps) {
  const formId = useId();
  const initial = useMemo(() => draftFromDocument(document), [document]);
  const [draft, setDraft] = useState<Draft>(initial);
  const [preview, setPreview] = useState<DestinationPreview | null>(null);
  const [previewError, setPreviewError] = useState(false);
  const [message, setMessage] = useState<{ tone: "error" | "info"; text: string } | null>(null);
  const [busy, setBusy] = useState<"save" | "approve" | null>(null);

  const dirty = FIELD_NAMES.some((name) => draft[name].trim() !== initial[name]);
  const payload = useMemo(() => toPayload(draft), [draft]);
  const missingRequired = REQUIRED_FIELDS.filter((name) => payload[name] === null);
  const canEdit = editable && !ownDocument;

  // 入力が止まってから保存先のプレビューを取得する（承認者のみ呼べる API）。
  useEffect(() => {
    if (!canEdit) {
      return;
    }
    let active = true;
    const timer = window.setTimeout(() => {
      api
        .POST("/api/v1/documents/{document_id}/destination-preview", {
          params: { path: { document_id: document.document_id } },
          body: payload,
        })
        .then(({ data }) => {
          if (active) {
            setPreview(data ?? null);
            setPreviewError(!data);
          }
        })
        .catch(() => {
          if (active) {
            setPreviewError(true);
          }
        });
    }, PREVIEW_DEBOUNCE_MS);
    return () => {
      active = false;
      window.clearTimeout(timer);
    };
  }, [canEdit, document.document_id, payload]);

  async function saveDraft() {
    setBusy("save");
    setMessage(null);
    try {
      const { data, error } = await api.PATCH("/api/v1/documents/{document_id}/metadata", {
        params: { path: { document_id: document.document_id } },
        body: payload,
      });
      if (data) {
        onSaved(data);
        setMessage({ tone: "info", text: "下書きを保存しました。" });
      } else {
        setMessage({ tone: "error", text: apiErrorMessage(error, "下書きを保存できませんでした。") });
      }
    } catch {
      setMessage({ tone: "error", text: NETWORK_ERROR_MESSAGE });
    } finally {
      setBusy(null);
    }
  }

  async function approve(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (missingRequired.length > 0 || !document.metadata) {
      return;
    }
    setBusy("approve");
    setMessage(null);
    try {
      const { data, error } = await api.POST("/api/v1/documents/{document_id}/approve", {
        params: { path: { document_id: document.document_id } },
        body: { ...payload, confidence_score: document.metadata.confidence_score, needs_review: false },
      });
      if (data) {
        onApproved(data);
      } else {
        setMessage({ tone: "error", text: apiErrorMessage(error, "承認できませんでした。") });
      }
    } catch {
      setMessage({ tone: "error", text: NETWORK_ERROR_MESSAGE });
    } finally {
      setBusy(null);
    }
  }

  const checks = document.field_checks ?? null;
  const confidence = document.metadata?.confidence_score ?? null;
  const approveDisabledReason = ownDocument
    ? "自分で登録した文書は承認できません（職務分離）。別の承認者に依頼してください。"
    : missingRequired.length > 0
      ? `承認するには ${missingRequired.map((name) => FIELD_LABELS[name]).join("・")} を入力してください。`
      : null;

  return (
    <form id={formId} onSubmit={approve} className="flex flex-col gap-4" noValidate>
      <div className="flex flex-wrap items-center gap-3 rounded-lg border border-primary/20 bg-on-primary p-3 text-sm">
        <span>
          AI の確信度：
          <strong className="tabular-nums">{confidence === null ? "―" : confidence.toFixed(2)}</strong>
        </span>
        {checks ? (
          <span>
            要確認の項目：
            <strong>
              {FIELD_NAMES.filter((name) => checks[name]?.suspicious).length} / {FIELD_NAMES.length}
            </strong>
          </span>
        ) : null}
        {dirty ? <span className="ml-auto text-review-text">● 未保存の変更があります</span> : null}
      </div>

      {message ? <Alert tone={message.tone}>{message.text}</Alert> : null}

      <fieldset disabled={!canEdit || busy !== null} className="flex flex-col gap-4">
        <legend className="sr-only">抽出した項目</legend>
        {FIELD_NAMES.map((name) => {
          const check = checks?.[name];
          // 自動判定は AI が読み取った値についてのもの。人が書き換えた項目は強調をやめ「修正済み」と示す。
          const edited = draft[name].trim() !== initial[name];
          // 承認済みなど確認が終わった文書では、AI の値への警告は出さない。
          const notes = edited || !editable ? [] : checkMessages(check);
          const suspicious = notes.length > 0;
          const inputId = `${formId}-${name}`;
          const noteId = `${inputId}-note`;
          const inputClass = `w-full rounded-md border px-3 py-2 text-base text-text disabled:bg-bg ${
            suspicious ? "border-review border-2 bg-review-bg/40" : "border-primary/40 bg-on-primary"
          }`;
          return (
            <div key={name} className="flex flex-col gap-1">
              <label htmlFor={inputId} className="flex items-center gap-2 text-sm font-semibold">
                {FIELD_LABELS[name]}
                {REQUIRED_FIELDS.includes(name) ? <span className="text-xs font-normal text-text/75">（承認に必須）</span> : null}
                {suspicious ? (
                  <span className="rounded-full border border-review bg-review-bg px-2 py-0.5 text-xs font-semibold text-review-on-bg">
                    ! 要確認
                  </span>
                ) : null}
                {edited ? <span className="text-xs font-normal text-text/75">（修正済み・未保存）</span> : null}
              </label>
              {name === "document_type" ? (
                <select
                  id={inputId}
                  value={draft.document_type}
                  aria-describedby={suspicious ? noteId : undefined}
                  onChange={(event) => setDraft({ ...draft, document_type: event.target.value })}
                  className={inputClass}
                >
                  <option value="">（未選択）</option>
                  {DOCUMENT_TYPES.map((type) => (
                    <option key={type} value={type}>
                      {type}
                    </option>
                  ))}
                  {draft.document_type && !(DOCUMENT_TYPES as readonly string[]).includes(draft.document_type) ? (
                    <option value={draft.document_type}>{draft.document_type}（AI の出力）</option>
                  ) : null}
                </select>
              ) : (
                <input
                  id={inputId}
                  type={name === "issue_date" ? "date" : "text"}
                  value={draft[name]}
                  aria-describedby={suspicious ? noteId : undefined}
                  onChange={(event) => setDraft({ ...draft, [name]: event.target.value })}
                  className={inputClass}
                />
              )}
              {suspicious ? (
                <ul id={noteId} className="text-xs text-review-text">
                  {notes.map((note) => (
                    <li key={note}>! {note}</li>
                  ))}
                </ul>
              ) : null}
            </div>
          );
        })}
      </fieldset>

      {canEdit ? (
        <section aria-label="承認後の保存先" className="rounded-lg border border-primary/20 bg-on-primary p-3 text-sm">
          <h3 className="font-semibold text-primary">承認後の標準ファイル名と保存先</h3>
          {preview ? (
            <dl className="mt-2 grid grid-cols-[auto_1fr] gap-x-3 gap-y-1">
              <dt className="text-text/75">ファイル名</dt>
              <dd className="font-mono break-all">{preview.standardized_filename}</dd>
              <dt className="text-text/75">保存先</dt>
              <dd className="font-mono break-all">{preview.destination_path}</dd>
            </dl>
          ) : (
            <p className="mt-2 text-text/75">{previewError ? "保存先を取得できませんでした。" : "計算しています…"}</p>
          )}
          {preview?.name_conflict ? (
            <p className="mt-2 text-xs text-text/80">同じ名前のファイルがすでにあるため、承認時は末尾に番号（_1 など）を付けて保存します。</p>
          ) : null}
        </section>
      ) : null}

      {editable ? (
        <div className="flex flex-col gap-2">
          {approveDisabledReason ? <Alert tone={ownDocument ? "error" : "info"}>{approveDisabledReason}</Alert> : null}
          <div className="flex flex-wrap gap-3">
            <Button type="submit" variant="approve" disabled={approveDisabledReason !== null || busy !== null}>
              {busy === "approve" ? "承認しています…" : "承認して移動"}
            </Button>
            <Button variant="outline" disabled={!canEdit || !dirty || busy !== null} onClick={() => void saveDraft()}>
              {busy === "save" ? "保存しています…" : "下書き保存"}
            </Button>
            {nextHref ? (
              <Link href={nextHref} className="inline-flex items-center rounded-md border border-primary px-4 py-2 text-sm font-semibold text-primary hover:bg-primary/5">
                次の文書へ →
              </Link>
            ) : null}
          </div>
        </div>
      ) : null}
    </form>
  );
}
