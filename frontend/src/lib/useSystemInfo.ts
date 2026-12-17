"use client";

import { useEffect, useState } from "react";

import { api, type SystemInfo } from "@/lib/api/client";

/** /system/info を1回だけ取得する。取得できなければ null のまま（補助情報のため画面は止めない）。 */
export function useSystemInfo(): SystemInfo | null {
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
        // 取得できなくても他の操作は続けられる。
      });
    return () => {
      active = false;
    };
  }, []);

  return info;
}
