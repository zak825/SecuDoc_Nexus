import type { ButtonHTMLAttributes } from "react";

type Variant = "primary" | "approve" | "outline" | "inverse";

const VARIANT_CLASSES: Record<Variant, string> = {
  // 塗りつぶしの主要ボタン（1画面に1つまで）。
  primary:
    "bg-primary text-on-primary hover:bg-primary/90 disabled:bg-primary/50 border border-primary",
  // 「承認して移動」など承認の主要ボタン（--color-approved-strong に白文字）。
  approve:
    "bg-approved-strong text-on-primary hover:bg-approved-strong/90 disabled:bg-approved-strong/50 border border-approved-strong",
  // 副次操作（キャンセル・戻るなど）は紺の枠線と文字。
  outline:
    "bg-on-primary text-primary border border-primary hover:bg-primary/5 disabled:text-primary/50 disabled:border-primary/40",
  // 紺の背景（ヘッダー）の上に置くボタン。
  inverse:
    "bg-transparent text-on-primary border border-on-primary/70 hover:bg-on-primary/10 disabled:text-on-primary/50",
};

interface ButtonProps extends ButtonHTMLAttributes<HTMLButtonElement> {
  variant?: Variant;
}

/** パレットの使い分けルールに沿ったボタン。 */
export function Button({ variant = "primary", className = "", type = "button", ...props }: ButtonProps) {
  return (
    <button
      type={type}
      className={`inline-flex items-center justify-center gap-2 rounded-md px-4 py-2 text-sm font-semibold transition-colors disabled:cursor-not-allowed ${VARIANT_CLASSES[variant]} ${className}`}
      {...props}
    />
  );
}
