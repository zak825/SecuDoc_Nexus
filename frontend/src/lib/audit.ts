import type { AuditAction, AuditLogEntry } from "@/lib/api/client";
import { FIELD_LABELS, STATUS_LABELS, isStatus } from "@/lib/documents";

/** 操作の表示名。 */
export const ACTION_LABELS: Record<AuditAction, string> = {
  LOGIN: "ログイン",
  LOGIN_FAILED: "ログイン失敗",
  UPLOAD: "文書の登録",
  EXTRACTED: "AI の抽出",
  METADATA_UPDATED: "下書き保存（修正）",
  APPROVED: "承認",
  RETRY: "再処理",
  FILE_VIEWED: "ファイル閲覧",
  EXPORTED: "出力",
  USER_CREATED: "利用者の作成",
  USER_UPDATED: "利用者の変更",
  TOKEN_CREATED: "API トークン発行",
  TOKEN_REVOKED: "API トークン失効",
};

export const ACTIONS = Object.keys(ACTION_LABELS) as AuditAction[];

const EXPORT_FORMATS: Record<string, string> = {
  ledger_csv: "文書台帳 CSV",
  approved_zip: "承認済み ZIP",
  approved_api: "承認済み API",
};

const USER_FIELDS: Record<string, string> = {
  display_name: "表示名",
  role: "権限",
  is_active: "有効",
};

type Detail = Record<string, unknown>;

function isRecord(value: unknown): value is Detail {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function text(value: unknown): string {
  if (value === null || value === undefined || value === "") {
    return "（空）";
  }
  if (typeof value === "boolean") {
    return value ? "はい" : "いいえ";
  }
  return String(value);
}

/** {項目: {before, after}} の差分を「差出人：A → B」の形にする。 */
function describeChanges(changes: unknown, labels: Record<string, string>): string[] {
  if (!isRecord(changes)) {
    return [];
  }
  return Object.entries(changes).map(([key, change]) => {
    const label = labels[key] ?? key;
    if (isRecord(change)) {
      return `${label}：${text(change.before)} → ${text(change.after)}`;
    }
    return `${label}：${text(change)}`;
  });
}

/** 監査ログの詳細を、人が読める短い文の一覧にする。 */
export function summarizeDetail(entry: AuditLogEntry): string[] {
  const detail = entry.detail;
  if (!isRecord(detail)) {
    return [];
  }
  const lines: string[] = [];
  switch (entry.action) {
    case "APPROVED": {
      lines.push(detail.is_manually_corrected === true ? "人手修正あり" : "AI の抽出結果のまま承認");
      lines.push(...describeChanges(detail.corrections, FIELD_LABELS));
      if (typeof detail.destination_path === "string") {
        lines.push(`移動先：${detail.destination_path.split("/").slice(-3).join("/")}`);
      }
      break;
    }
    case "METADATA_UPDATED":
      lines.push(...describeChanges(detail.changes, FIELD_LABELS));
      break;
    case "EXTRACTED": {
      const status = typeof detail.status === "string" && isStatus(detail.status) ? STATUS_LABELS[detail.status] : null;
      if (status) {
        lines.push(`結果：${status}`);
      }
      if (Array.isArray(detail.suspicious_fields) && detail.suspicious_fields.length > 0) {
        const names = detail.suspicious_fields.map((name) =>
          typeof name === "string" && name in FIELD_LABELS ? FIELD_LABELS[name as keyof typeof FIELD_LABELS] : String(name),
        );
        lines.push(`要確認の項目：${names.join("・")}`);
      }
      break;
    }
    case "UPLOAD":
      if (typeof detail.filename === "string") {
        lines.push(`ファイル：${detail.filename}`);
      }
      break;
    case "EXPORTED": {
      const format = typeof detail.format === "string" ? EXPORT_FORMATS[detail.format] ?? detail.format : "出力";
      lines.push(`${format}${typeof detail.count === "number" ? `（${detail.count} 件）` : ""}`);
      break;
    }
    case "USER_CREATED":
      lines.push(`ユーザー名：${text(detail.username)}（${text(detail.role)}）`);
      break;
    case "USER_UPDATED":
      if (detail.password_reset === true) {
        lines.push("パスワードを初期化");
      }
      if (detail.password_changed === true) {
        lines.push("本人がパスワードを変更");
      }
      lines.push(...describeChanges(detail.changes, USER_FIELDS));
      break;
    case "LOGIN_FAILED":
      lines.push(`ユーザー名：${text(detail.username)}${detail.locked === true ? "（ロック中）" : ""}`);
      break;
    case "TOKEN_CREATED":
    case "TOKEN_REVOKED":
      lines.push(`名前：${text(detail.name)}`);
      break;
    default:
      break;
  }
  if (detail.via === "api_token") {
    lines.push(`API トークン経由（${text(detail.api_token_name)}）`);
  }
  return lines;
}
