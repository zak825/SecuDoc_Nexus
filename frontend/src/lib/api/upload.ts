import { csrfHeaders, type DocumentItem } from "@/lib/api/client";
import { NETWORK_ERROR_MESSAGE, apiErrorMessage } from "@/lib/api/errors";

export type UploadResult = { ok: true; document: DocumentItem } | { ok: false; message: string };

const UPLOAD_FAILED = "アップロードできませんでした。";

/**
 * 文書を1件アップロードする（multipart/form-data）。受け付けられると PENDING の文書が返る。
 * openapi-fetch は multipart の送信に向かないため fetch で送り、応答は OpenAPI の型で受ける。
 */
export async function uploadDocument(file: File): Promise<UploadResult> {
  const form = new FormData();
  form.append("file", file, file.name);
  try {
    const response = await fetch("/api/v1/documents/upload", {
      method: "POST",
      body: form,
      credentials: "same-origin",
      headers: csrfHeaders(),
    });
    const body: unknown = await response.json().catch(() => null);
    if (response.status === 202 && body !== null) {
      return { ok: true, document: body as DocumentItem };
    }
    return { ok: false, message: apiErrorMessage(body, UPLOAD_FAILED) };
  } catch {
    return { ok: false, message: NETWORK_ERROR_MESSAGE };
  }
}
