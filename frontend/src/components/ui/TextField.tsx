import { useId, type InputHTMLAttributes } from "react";

interface TextFieldProps extends Omit<InputHTMLAttributes<HTMLInputElement>, "id"> {
  label: string;
  /** 入力欄の下に出す補足（例：12文字以上）。 */
  hint?: string;
}

/** ラベルと補足文を関連付けた入力欄。 */
export function TextField({ label, hint, className = "", ...props }: TextFieldProps) {
  const id = useId();
  const hintId = `${id}-hint`;
  return (
    <div className="flex flex-col gap-1">
      <label htmlFor={id} className="text-sm font-semibold">
        {label}
      </label>
      <input
        id={id}
        aria-describedby={hint ? hintId : undefined}
        className={`rounded-md border border-primary/40 bg-on-primary px-3 py-2 text-base text-text placeholder:text-text/50 focus:border-primary ${className}`}
        {...props}
      />
      {hint ? (
        <p id={hintId} className="text-xs text-text/75">
          {hint}
        </p>
      ) : null}
    </div>
  );
}
