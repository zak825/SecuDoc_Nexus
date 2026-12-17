import type { UserRole } from "@/lib/api/client";

export interface MenuItem {
  href: string;
  label: string;
  description: string;
  roles: readonly UserRole[];
  /** 画面がまだ無いものは false（メニューには「準備中」として表示し、リンクにしない）。 */
  ready: boolean;
}

/** 権限ごとのメニュー。画面を追加したら ready を true にする。 */
export const MENU_ITEMS: readonly MenuItem[] = [
  {
    href: "/documents",
    label: "文書一覧",
    description: "登録した文書の処理状況と AI の抽出結果を確認します。登録担当はここから文書を登録します。",
    roles: ["REGISTRAR", "APPROVER", "ADMIN"],
    ready: true,
  },
  {
    href: "/documents?status=AWAITING_APPROVAL",
    label: "承認待ち",
    description: "AI の確信度が高い文書を確認し、承認します（一括承認もここから）。",
    roles: ["APPROVER"],
    ready: true,
  },
  {
    href: "/documents?status=NEEDS_REVIEW",
    label: "要確認",
    description: "確信度が低い、または項目が欠けている文書を1件ずつ確認・修正して承認します。",
    roles: ["APPROVER"],
    ready: true,
  },
  {
    href: "/exports",
    label: "出力",
    description: "承認済み文書の文書台帳（CSV）と、文書種別ごとにまとめた ZIP をダウンロードします。",
    roles: ["APPROVER", "ADMIN"],
    ready: true,
  },
  {
    href: "/admin/users",
    label: "利用者管理",
    description: "利用者の作成・権限の変更・無効化・パスワードの初期化を行います。",
    roles: ["ADMIN"],
    ready: true,
  },
  {
    href: "/admin/audit-logs",
    label: "監査ログ",
    description: "誰が・いつ・何をしたか（登録・承認・修正・閲覧）を確認します。",
    roles: ["ADMIN"],
    ready: true,
  },
  {
    href: "/admin/api-tokens",
    label: "API トークン",
    description: "外部システム連携用の読み取り専用トークンを発行・失効します。",
    roles: ["ADMIN"],
    ready: true,
  },
];

/** 権限に応じたメニューを返す。 */
export function menuForRole(role: UserRole): MenuItem[] {
  return MENU_ITEMS.filter((item) => item.roles.includes(role));
}
