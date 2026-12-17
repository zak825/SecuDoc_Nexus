"use client";

import { useState } from "react";

import { Button } from "@/components/ui/Button";

// 表示倍率（プレビュー枠の幅に対する割合。1 が幅に合わせた表示）。
const ZOOM_STEPS = [0.5, 0.75, 1, 1.25, 1.5, 2, 3] as const;
const FIT_INDEX = 2;

function kindOf(filename: string): "pdf" | "image" | "tiff" {
  const lower = filename.toLowerCase();
  if (lower.endsWith(".pdf")) {
    return "pdf";
  }
  if (lower.endsWith(".tif") || lower.endsWith(".tiff")) {
    return "tiff";
  }
  return "image";
}

/**
 * 左側のプレビュー。PDF はブラウザ標準のビューア（iframe）、画像は拡大縮小できる表示にする。
 * TIFF は多くのブラウザが表示できないため、別タブで開くリンクを出す。
 */
export function DocumentPreview({ documentId, filename }: { documentId: string; filename: string }) {
  const src = `/api/v1/documents/${encodeURIComponent(documentId)}/file`;
  const kind = kindOf(filename);
  const [zoomIndex, setZoomIndex] = useState(FIT_INDEX);
  const zoom = ZOOM_STEPS[zoomIndex] ?? 1;

  if (kind === "pdf") {
    return (
      <iframe
        src={src}
        title={`${filename} のプレビュー`}
        className="h-full min-h-[70dvh] w-full rounded-lg border border-primary/20 bg-on-primary"
      />
    );
  }

  if (kind === "tiff") {
    return (
      <div className="flex h-full min-h-[40dvh] flex-col items-center justify-center gap-3 rounded-lg border border-primary/20 bg-on-primary p-6 text-center text-sm">
        <p>TIFF 形式はこのブラウザで表示できない場合があります。</p>
        <a href={src} target="_blank" rel="noopener" className="font-semibold text-primary underline underline-offset-4">
          別のタブで開く
        </a>
      </div>
    );
  }

  return (
    <div className="flex h-full min-h-[70dvh] flex-col rounded-lg border border-primary/20 bg-on-primary">
      <div className="flex items-center gap-2 border-b border-primary/15 px-3 py-2 text-sm">
        <span className="sr-only">表示倍率</span>
        <Button
          variant="outline"
          className="px-2 py-1"
          aria-label="縮小"
          disabled={zoomIndex <= 0}
          onClick={() => setZoomIndex(Math.max(0, zoomIndex - 1))}
        >
          −
        </Button>
        <span className="w-16 text-center tabular-nums" aria-live="polite">
          {`${Math.round(zoom * 100)}%`}
        </span>
        <Button
          variant="outline"
          className="px-2 py-1"
          aria-label="拡大"
          disabled={zoomIndex >= ZOOM_STEPS.length - 1}
          onClick={() => setZoomIndex(Math.min(ZOOM_STEPS.length - 1, zoomIndex + 1))}
        >
          ＋
        </Button>
        <Button variant="outline" className="px-2 py-1" onClick={() => setZoomIndex(FIT_INDEX)}>
          幅に合わせる
        </Button>
        <a href={src} target="_blank" rel="noopener" className="ml-auto text-primary underline underline-offset-4">
          別のタブで開く
        </a>
      </div>
      <div className="flex-1 overflow-auto p-2">
        {/* eslint-disable-next-line @next/next/no-img-element -- 認証付き API の画像を倍率指定でそのまま表示するため */}
        <img
          src={src}
          alt={`${filename} の画像`}
          style={{ width: `${zoom * 100}%`, maxWidth: "none" }}
          className="h-auto"
        />
      </div>
    </div>
  );
}
