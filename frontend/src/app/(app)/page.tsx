"use client";

import Link from "next/link";

import { ROLE_DESCRIPTIONS, ROLE_LABELS } from "@/lib/auth/roles";
import { useAuth } from "@/lib/auth/AuthProvider";
import { menuForRole } from "@/lib/navigation";
import { gpuLabel } from "@/lib/systemInfo";
import { useSystemInfo } from "@/lib/useSystemInfo";

/** ログイン後のトップ画面。権限に応じたメニューを並べる。 */
export default function HomePage() {
  const { state } = useAuth();
  const info = useSystemInfo();
  if (state.status !== "authenticated") {
    return null;
  }
  const { user } = state;
  const menu = menuForRole(user.role);

  return (
    <div className="flex flex-col gap-8">
      <section>
        <h1 className="text-2xl font-bold text-primary">ようこそ、{user.display_name} さん</h1>
        <div aria-hidden="true" className="mt-2 h-1 w-16 rounded bg-accent-gold" />
        <p className="mt-4 text-sm">
          <span className="font-semibold">権限：{ROLE_LABELS[user.role]}</span>
          <span className="ml-2 text-text/80">{ROLE_DESCRIPTIONS[user.role]}</span>
        </p>
      </section>

      <section aria-labelledby="menu-heading">
        <h2 id="menu-heading" className="text-lg font-bold text-primary">
          メニュー
        </h2>
        <ul className="mt-4 grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
          {menu.map((item) => (
            <li key={item.href}>
              {item.ready ? (
                <Link
                  href={item.href}
                  className="flex h-full flex-col gap-2 rounded-lg border border-primary/20 bg-on-primary p-5 hover:border-primary"
                >
                  <span className="font-bold text-primary">{item.label}</span>
                  <span className="text-sm text-text/80">{item.description}</span>
                </Link>
              ) : (
                <div
                  aria-disabled="true"
                  className="flex h-full flex-col gap-2 rounded-lg border border-dashed border-primary/25 bg-on-primary/60 p-5"
                >
                  <span className="flex items-center gap-2 font-bold text-primary/70">
                    {item.label}
                    <span className="rounded border border-primary/30 px-1.5 py-0.5 text-xs font-normal text-text/75">
                      準備中
                    </span>
                  </span>
                  <span className="text-sm text-text/70">{item.description}</span>
                </div>
              )}
            </li>
          ))}
        </ul>
      </section>

      {user.role === "ADMIN" && info ? (
        <section aria-labelledby="system-heading" className="rounded-lg border border-primary/20 bg-on-primary p-5">
          <h2 id="system-heading" className="text-lg font-bold text-primary">
            動作環境
          </h2>
          <dl className="mt-3 grid grid-cols-[auto_1fr] gap-x-6 gap-y-1 text-sm sm:grid-cols-[auto_1fr_auto_1fr]">
            <dt className="text-text/75">バージョン</dt>
            <dd>v{info.version}</dd>
            <dt className="text-text/75">OCR エンジン</dt>
            <dd>{info.ocr_engine}</dd>
            <dt className="text-text/75">SLM モデル</dt>
            <dd className="font-mono">{info.ollama_model}</dd>
            <dt className="text-text/75">推論</dt>
            <dd>{gpuLabel(info)}</dd>
            <dt className="text-text/75">抽出方式</dt>
            <dd>{info.slm_fields_mode === "rules" ? "正規表現＋SLM（3項目）" : "SLM（5項目）"}</dd>
            <dt className="text-text/75">確信度の閾値</dt>
            <dd className="tabular-nums">{info.confidence_threshold.toFixed(2)}</dd>
            <dt className="text-text/75">解析待ち</dt>
            <dd className="tabular-nums">{info.queue_pending} 件</dd>
            <dt className="text-text/75">アップロード上限</dt>
            <dd className="tabular-nums">{info.max_upload_mb} MB</dd>
          </dl>
        </section>
      ) : null}
    </div>
  );
}
