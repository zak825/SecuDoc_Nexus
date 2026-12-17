"use client";

import { useId, useRef, useState, type DragEvent } from "react";

import { Alert } from "@/components/ui/Alert";
import { Button } from "@/components/ui/Button";
import { uploadDocument } from "@/lib/api/upload";
import { ACCEPTED_EXTENSIONS, hasAcceptedExtension } from "@/lib/documents";

type ItemState = "waiting" | "sending" | "accepted" | "rejected";

interface UploadItem {
  key: string;
  name: string;
  state: ItemState;
  message: string | null;
}

const STATE_LABELS: Record<ItemState, string> = {
  waiting: "待機中",
  sending: "送信中…",
  accepted: "受付済み（解析待ち）",
  rejected: "受け付けられませんでした",
};

/** 事前に分かる問題（拡張子・サイズ）を確かめる。最終判定はサーバー（マジックバイト・PDF の検査）が行う。 */
function precheck(file: File, maxUploadMb: number | null): string | null {
  if (!hasAcceptedExtension(file.name)) {
    return `対応していない形式です（${ACCEPTED_EXTENSIONS.join(" ")}）。`;
  }
  if (file.size === 0) {
    return "空のファイルです。";
  }
  if (maxUploadMb !== null && file.size > maxUploadMb * 1024 * 1024) {
    return `ファイルサイズが上限（${maxUploadMb} MB）を超えています。`;
  }
  return null;
}

/**
 * ドラッグ＆ドロップで複数の文書を登録する（登録担当のみ）。API は1ファイルずつ順に呼ぶ。
 * 受け付けた文書は PENDING になり、解析はサーバーのキューで順に行われる。
 */
export function UploadPanel({ maxUploadMb, onUploaded }: { maxUploadMb: number | null; onUploaded: () => void }) {
  const inputId = useId();
  const inputRef = useRef<HTMLInputElement>(null);
  const [dragging, setDragging] = useState(false);
  const [busy, setBusy] = useState(false);
  const [items, setItems] = useState<UploadItem[]>([]);

  function update(key: string, patch: Partial<UploadItem>) {
    setItems((current) => current.map((item) => (item.key === key ? { ...item, ...patch } : item)));
  }

  async function handleFiles(fileList: FileList | null) {
    if (!fileList || fileList.length === 0 || busy) {
      return;
    }
    const files = Array.from(fileList);
    const stamp = Date.now();
    const queued: UploadItem[] = files.map((file, index) => ({
      key: `${stamp}-${index}`,
      name: file.name,
      state: "waiting",
      message: null,
    }));
    setItems((current) => [...queued, ...current].slice(0, 50));
    setBusy(true);
    for (const [index, file] of files.entries()) {
      const key = `${stamp}-${index}`;
      const problem = precheck(file, maxUploadMb);
      if (problem) {
        update(key, { state: "rejected", message: problem });
        continue;
      }
      update(key, { state: "sending" });
      const result = await uploadDocument(file);
      if (result.ok) {
        update(key, { state: "accepted" });
        onUploaded();
      } else {
        update(key, { state: "rejected", message: result.message });
      }
    }
    setBusy(false);
    if (inputRef.current) {
      inputRef.current.value = "";
    }
  }

  function handleDrop(event: DragEvent<HTMLDivElement>) {
    event.preventDefault();
    setDragging(false);
    void handleFiles(event.dataTransfer.files);
  }

  const accepted = items.filter((item) => item.state === "accepted").length;
  const rejected = items.filter((item) => item.state === "rejected").length;

  return (
    <section aria-labelledby={`${inputId}-heading`} className="rounded-lg border border-primary/20 bg-on-primary p-5">
      <h2 id={`${inputId}-heading`} className="text-base font-bold text-primary">
        文書の登録
      </h2>
      <div
        onDragOver={(event) => {
          event.preventDefault();
          setDragging(true);
        }}
        onDragLeave={() => setDragging(false)}
        onDrop={handleDrop}
        className={`mt-3 flex flex-col items-center justify-center gap-3 rounded-lg border-2 border-dashed px-4 py-8 text-center ${
          dragging ? "border-primary bg-primary/5" : "border-primary/30"
        }`}
      >
        <p className="text-sm">
          ここに PDF・画像ファイルをドラッグ＆ドロップ（複数可）
          <br />
          <span className="text-xs text-text/75">
            {ACCEPTED_EXTENSIONS.join(" ")}
            {maxUploadMb !== null ? `、1件 ${maxUploadMb} MB まで` : ""}
          </span>
        </p>
        <input
          ref={inputRef}
          id={inputId}
          type="file"
          multiple
          accept={ACCEPTED_EXTENSIONS.join(",")}
          className="sr-only"
          onChange={(event) => void handleFiles(event.target.files)}
        />
        <Button onClick={() => inputRef.current?.click()} disabled={busy}>
          {busy ? "登録しています…" : "ファイルを選択"}
        </Button>
      </div>

      {items.length > 0 ? (
        <div className="mt-4 flex flex-col gap-2">
          <p role="status" className="text-sm">
            受付 {accepted} 件 ／ 受付不可 {rejected} 件
          </p>
          {rejected > 0 ? <Alert tone="error">受け付けられなかったファイルがあります。理由を確認してください。</Alert> : null}
          <ul className="max-h-48 overflow-y-auto text-sm">
            {items.map((item) => (
              <li key={item.key} className="flex flex-wrap items-baseline gap-x-3 border-b border-primary/10 py-1">
                <span className="font-medium break-all">{item.name}</span>
                <span className={item.state === "rejected" ? "text-failed" : "text-text/75"}>
                  {item.state === "rejected" ? "× " : ""}
                  {STATE_LABELS[item.state]}
                </span>
                {item.message ? <span className="text-failed-on-bg">{item.message}</span> : null}
              </li>
            ))}
          </ul>
        </div>
      ) : null}
    </section>
  );
}
