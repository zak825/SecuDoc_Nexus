import type { DocumentStatus } from "@/lib/api/client";
import { STATUS_LABELS } from "@/lib/documents";

/**
 * ステータスバッジ。淡い背景＋濃い文字を標準とし、色だけに頼らずアイコンとラベルを必ず付ける。
 * 承認待ち・処理中はステータス色を持たないため、ブランドの紺（淡い背景）で表す。
 */
const BADGE_STYLES: Record<DocumentStatus, { className: string; icon: string }> = {
  PENDING: { className: "border-primary/25 bg-bg text-text", icon: "…" },
  AWAITING_APPROVAL: { className: "border-primary/30 bg-primary/10 text-primary", icon: "◷" },
  NEEDS_REVIEW: { className: "border-review bg-review-bg text-review-on-bg", icon: "!" },
  APPROVED: { className: "border-approved bg-approved-bg text-approved-on-bg", icon: "✓" },
  FAILED: { className: "border-failed bg-failed-bg text-failed-on-bg", icon: "×" },
};

export function StatusBadge({ status }: { status: DocumentStatus }) {
  const style = BADGE_STYLES[status];
  return (
    <span
      className={`inline-flex items-center gap-1 whitespace-nowrap rounded-full border px-2 py-0.5 text-xs font-semibold ${style.className}`}
    >
      <span aria-hidden="true">{style.icon}</span>
      {STATUS_LABELS[status]}
    </span>
  );
}
