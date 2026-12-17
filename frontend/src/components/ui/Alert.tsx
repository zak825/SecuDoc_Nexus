import type { ReactNode } from "react";

type Tone = "error" | "info";

const TONE_CLASSES: Record<Tone, string> = {
  error: "bg-failed-bg text-failed-on-bg border-failed",
  info: "bg-primary/5 text-text border-primary/30",
};

const TONE_ICONS: Record<Tone, string> = {
  error: "×",
  info: "i",
};

const TONE_LABELS: Record<Tone, string> = {
  error: "エラー",
  info: "お知らせ",
};

/** メッセージ表示。色だけに頼らず、アイコンと読み上げ用のラベルを付ける。 */
export function Alert({ tone, children }: { tone: Tone; children: ReactNode }) {
  return (
    <div
      role={tone === "error" ? "alert" : "status"}
      className={`flex items-start gap-2 rounded-md border px-3 py-2 text-sm ${TONE_CLASSES[tone]}`}
    >
      <span aria-hidden="true" className="mt-px inline-flex h-5 w-5 shrink-0 items-center justify-center rounded-full border border-current text-xs font-bold">
        {TONE_ICONS[tone]}
      </span>
      <span>
        <span className="sr-only">{TONE_LABELS[tone]}：</span>
        {children}
      </span>
    </div>
  );
}
