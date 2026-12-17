import createClient, { type Middleware } from "openapi-fetch";

import type { components, paths } from "./schema";

/** バックエンドが発行する CSRF トークンの Cookie 名とヘッダー名（backend/app/core/security.py と同じ）。 */
const CSRF_COOKIE = "csrf_token";
const CSRF_HEADER = "X-CSRF-Token";
const SAFE_METHODS = new Set(["GET", "HEAD", "OPTIONS"]);

export type User = components["schemas"]["UserResponse"];
export type UserRole = components["schemas"]["UserRole"];
export type SystemInfo = components["schemas"]["SystemInfoResponse"];

/** ブラウザの Cookie から値を読む（HttpOnly でない CSRF トークン用）。サーバー側では null。 */
export function readCookie(name: string): string | null {
  if (typeof document === "undefined") {
    return null;
  }
  for (const part of document.cookie.split(";")) {
    const [key, ...rest] = part.trim().split("=");
    if (key === name) {
      return decodeURIComponent(rest.join("="));
    }
  }
  return null;
}

/** GET 以外のリクエストに、ダブルサブミット方式の CSRF ヘッダーを付ける。 */
const csrfMiddleware: Middleware = {
  onRequest({ request }) {
    if (!SAFE_METHODS.has(request.method.toUpperCase())) {
      const token = readCookie(CSRF_COOKIE);
      if (token) {
        request.headers.set(CSRF_HEADER, token);
      }
    }
    return request;
  },
};

/**
 * 同一オリジンの /api だけを呼ぶ API クライアント（型は FastAPI の OpenAPI から生成）。
 * 認証は HttpOnly Cookie で行うため、クライアントコンポーネントからだけ使う。
 */
export const api = createClient<paths>({ baseUrl: "", credentials: "same-origin" });
api.use(csrfMiddleware);
