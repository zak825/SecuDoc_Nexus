import type { UserRole } from "@/lib/api/client";

/** 権限の表示名。 */
export const ROLE_LABELS: Record<UserRole, string> = {
  REGISTRAR: "登録担当",
  APPROVER: "承認者",
  ADMIN: "管理者",
};

/** 画面に添える権限の説明。 */
export const ROLE_DESCRIPTIONS: Record<UserRole, string> = {
  REGISTRAR: "文書を登録し、AI の解析結果を確認できます。登録した文書の承認は別の承認者が行います。",
  APPROVER: "AI の抽出結果を確認・修正し、承認して正式フォルダへ移動します。自分で登録した文書は承認できません。",
  ADMIN: "利用者の管理と監査ログの確認を行います。",
};

/** ログイン後の移動先として使ってよいパスか（同一オリジンの相対パスだけ。オープンリダイレクト対策）。 */
export function safeNextPath(value: string | null): string {
  if (!value || !value.startsWith("/") || value.startsWith("//") || value.startsWith("/\\")) {
    return "/";
  }
  if (value.startsWith("/login") || value.startsWith("/change-password")) {
    return "/";
  }
  return value;
}
