"use client";

import { useSystemInfo } from "@/lib/useSystemInfo";

/** 画面下部に動作環境（バージョン・OCR エンジン・モデル・GPU）を表示する。取得できなければ何も出さない。 */
export function SystemFooter() {
  const info = useSystemInfo();

  return (
    <footer className="mt-auto border-t border-primary/15 py-3 text-xs text-text/75">
      <div className="mx-auto flex max-w-6xl flex-wrap gap-x-4 gap-y-1 px-4">
        <span>外に出さない。最後は人が決める。</span>
        {info ? (
          <>
            <span>v{info.version}</span>
            <span>OCR：{info.ocr_engine}</span>
            <span>モデル：{info.ollama_model}</span>
            <span>
              GPU：{info.gpu_in_use === true ? "使用中" : info.gpu_in_use === false ? "未使用（CPU）" : "不明"}
            </span>
          </>
        ) : null}
      </div>
    </footer>
  );
}
