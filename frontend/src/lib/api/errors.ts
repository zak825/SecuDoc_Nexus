/** 通信できなかったときに表示する定型文。 */
export const NETWORK_ERROR_MESSAGE = "サーバーに接続できませんでした。時間をおいて再度お試しください。";

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null;
}

/**
 * API のエラー応答（{"detail": 文字列 | 入力エラーの配列}）から、利用者に見せるメッセージを取り出す。
 * バックエンドは例外の詳細や内部パスを返さないので、detail の文字列をそのまま表示してよい。
 */
export function apiErrorMessage(error: unknown, fallback: string): string {
  if (!isRecord(error)) {
    return fallback;
  }
  const detail = error.detail;
  if (typeof detail === "string" && detail.length > 0) {
    return detail;
  }
  if (Array.isArray(detail)) {
    const messages = detail
      .map((item) => (isRecord(item) && typeof item.msg === "string" ? item.msg : null))
      .filter((message): message is string => message !== null);
    if (messages.length > 0) {
      return messages.join(" / ");
    }
  }
  return fallback;
}
