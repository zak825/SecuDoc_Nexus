import type { DocumentItem, DocumentStatus, User } from "@/lib/api/client";

/** ステータスの表示名。 */
export const STATUS_LABELS: Record<DocumentStatus, string> = {
  PENDING: "処理中",
  AWAITING_APPROVAL: "承認待ち",
  NEEDS_REVIEW: "要確認",
  APPROVED: "承認済み",
  FAILED: "失敗",
};

/** 一覧の絞り込みタブの並び（先頭は「すべて」）。 */
export const STATUS_ORDER: readonly DocumentStatus[] = [
  "PENDING",
  "AWAITING_APPROVAL",
  "NEEDS_REVIEW",
  "APPROVED",
  "FAILED",
];

/** 文書種別（バックエンドの検証と同じ5種）。 */
export const DOCUMENT_TYPES = ["申請書", "通知書", "契約書", "請求書", "その他"] as const;

/** 抽出5項目の表示名。 */
export const FIELD_LABELS = {
  document_type: "文書種別",
  issue_date: "発行日",
  document_number: "文書番号",
  sender: "差出人",
  recipient: "宛先",
} as const;

export type FieldName = keyof typeof FIELD_LABELS;
export const FIELD_NAMES: readonly FieldName[] = [
  "document_type",
  "issue_date",
  "document_number",
  "sender",
  "recipient",
];

/** アップロードできる拡張子（バックエンドの検証と同じ）。 */
export const ACCEPTED_EXTENSIONS = [".pdf", ".png", ".jpg", ".jpeg", ".tif", ".tiff"] as const;

export function isStatus(value: string | null): value is DocumentStatus {
  return value !== null && (STATUS_ORDER as readonly string[]).includes(value);
}

/**
 * API の日時を Date にする。タイムゾーンの書かれていない値は UTC とみなす
 * （古い応答や SQLite 由来の値でも現地時刻とずれないようにする）。
 */
export function parseApiDate(value: string | null | undefined): Date | null {
  if (!value) {
    return null;
  }
  const hasZone = /(?:Z|[+-]\d{2}:?\d{2})$/.test(value);
  const date = new Date(hasZone ? value : `${value}Z`);
  return Number.isNaN(date.getTime()) ? null : date;
}

const DATE_TIME_FORMAT = new Intl.DateTimeFormat("ja-JP", {
  year: "numeric",
  month: "2-digit",
  day: "2-digit",
  hour: "2-digit",
  minute: "2-digit",
});

/** 日時を「2026/12/17 14:30」の形で表示する。 */
export function formatDateTime(value: string | null | undefined): string {
  const date = parseApiDate(value);
  return date ? DATE_TIME_FORMAT.format(date) : "―";
}

/** 確信度を「0.92」の形で表示する。解析前は「―」。 */
export function formatConfidence(document: DocumentItem): string {
  if (!document.metadata) {
    return "―";
  }
  return document.metadata.confidence_score.toFixed(2);
}

/** 承認操作ができる立場か（承認者で、自分が登録した文書ではない）。最終判定は API が行う。 */
export function isOwnDocument(user: User, document: DocumentItem): boolean {
  return document.uploaded_by !== null && document.uploaded_by !== undefined && document.uploaded_by === user.id;
}

/** 一括承認の対象にできるか。 */
export function canBulkApprove(user: User, document: DocumentItem): boolean {
  return user.role === "APPROVER" && document.status === "AWAITING_APPROVAL" && !isOwnDocument(user, document);
}

/** ファイル名の拡張子がアップロードできるものか。 */
export function hasAcceptedExtension(filename: string): boolean {
  const lower = filename.toLowerCase();
  return ACCEPTED_EXTENSIONS.some((extension) => lower.endsWith(extension));
}
