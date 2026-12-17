"use client";

import { useEffect, useState } from "react";

import { api, type SystemInfo } from "@/lib/api/client";

/** 画面下部に動作環境（バージョン・OCR エンジン・モデル）を表示する。取得できなければ何も出さない。 */
export function SystemFooter() {
  const [info, setInfo] = useState<SystemInfo | null>(null);

  useEffect(() => {
    let active = true;
    api
      .GET("/api/v1/system/info")
      .then(({ data }) => {
        if (active && data) {
          setInfo(data);
        }
      })
      .catch(() => {
        // フッターは補助情報なので、取得に失敗しても画面の操作は妨げない。
      });
    return () => {
      active = false;
    };
  }, []);

  return (
    <footer className="mt-auto border-t border-primary/15 py-3 text-xs text-text/75">
      <div className="mx-auto flex max-w-6xl flex-wrap gap-x-4 gap-y-1 px-4">
        <span>外に出さない。最後は人が決める。</span>
        {info ? (
          <>
            <span>v{info.version}</span>
            <span>OCR：{info.ocr_engine}</span>
            <span>モデル：{info.ollama_model}</span>
          </>
        ) : null}
      </div>
    </footer>
  );
}
