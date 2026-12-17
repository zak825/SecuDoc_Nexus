"use client";

import { useId, useState } from "react";

import { Alert } from "@/components/ui/Alert";
import { useAuth } from "@/lib/auth/AuthProvider";
import { DOCUMENT_TYPES } from "@/lib/documents";

/** 絞り込み条件をクエリ文字列にする。 */
function buildQuery(dateFrom: string, dateTo: string, documentType: string): string {
  const params = new URLSearchParams();
  if (dateFrom) {
    params.set("date_from", dateFrom);
  }
  if (dateTo) {
    params.set("date_to", dateTo);
  }
  if (documentType) {
    params.set("document_type", documentType);
  }
  const query = params.toString();
  return query ? `?${query}` : "";
}

/** 承認済み文書の出力（文書台帳 CSV・ZIP）。承認者と管理者が使う。 */
export default function ExportsPage() {
  const { state } = useAuth();
  const id = useId();
  const [dateFrom, setDateFrom] = useState("");
  const [dateTo, setDateTo] = useState("");
  const [documentType, setDocumentType] = useState("");

  if (state.status !== "authenticated") {
    return null;
  }
  if (state.user.role === "REGISTRAR") {
    return <Alert tone="error">この画面は承認者と管理者だけが使えます。</Alert>;
  }

  const invalidRange = dateFrom !== "" && dateTo !== "" && dateFrom > dateTo;
  const query = buildQuery(dateFrom, dateTo, documentType);
  const linkClass =
    "inline-flex items-center justify-center rounded-md border px-4 py-2 text-sm font-semibold aria-disabled:pointer-events-none aria-disabled:opacity-50";

  return (
    <div className="flex max-w-3xl flex-col gap-6">
      <div>
        <h1 className="text-2xl font-bold text-primary">出力</h1>
        <div aria-hidden="true" className="mt-2 h-1 w-16 rounded bg-accent-gold" />
        <p className="mt-4 text-sm text-text/80">
          人が承認した文書だけを出力します。出力した操作は監査ログに記録されます。
        </p>
      </div>

      <section className="flex flex-col gap-4 rounded-lg border border-primary/20 bg-on-primary p-5">
        <h2 className="font-bold text-primary">絞り込み（発行日・文書種別）</h2>
        <div className="grid gap-4 sm:grid-cols-3">
          <div className="flex flex-col gap-1">
            <label htmlFor={`${id}-from`} className="text-sm font-semibold">発行日（から）</label>
            <input id={`${id}-from`} type="date" value={dateFrom} onChange={(event) => setDateFrom(event.target.value)} className="rounded-md border border-primary/40 bg-on-primary px-3 py-2" />
          </div>
          <div className="flex flex-col gap-1">
            <label htmlFor={`${id}-to`} className="text-sm font-semibold">発行日（まで）</label>
            <input id={`${id}-to`} type="date" value={dateTo} onChange={(event) => setDateTo(event.target.value)} className="rounded-md border border-primary/40 bg-on-primary px-3 py-2" />
          </div>
          <div className="flex flex-col gap-1">
            <label htmlFor={`${id}-type`} className="text-sm font-semibold">文書種別</label>
            <select id={`${id}-type`} value={documentType} onChange={(event) => setDocumentType(event.target.value)} className="rounded-md border border-primary/40 bg-on-primary px-3 py-2">
              <option value="">すべて</option>
              {DOCUMENT_TYPES.map((type) => (
                <option key={type} value={type}>
                  {type}
                </option>
              ))}
            </select>
          </div>
        </div>
        {invalidRange ? <Alert tone="error">「から」の日付は「まで」より前にしてください。</Alert> : null}
      </section>

      <section className="grid gap-4 sm:grid-cols-2">
        <div className="flex flex-col gap-3 rounded-lg border border-primary/20 bg-on-primary p-5">
          <h2 className="font-bold text-primary">文書台帳（CSV）</h2>
          <p className="text-sm text-text/80">Excel でそのまま開ける CSV（BOM 付き UTF-8）。数式として解釈される値は無害化しています。</p>
          <a
            href={`/api/v1/exports/ledger.csv${query}`}
            aria-disabled={invalidRange}
            className={`${linkClass} mt-auto border-primary bg-primary text-on-primary hover:bg-primary/90`}
          >
            台帳 CSV をダウンロード
          </a>
        </div>
        <div className="flex flex-col gap-3 rounded-lg border border-primary/20 bg-on-primary p-5">
          <h2 className="font-bold text-primary">承認済み文書（ZIP）</h2>
          <p className="text-sm text-text/80">「文書種別/標準ファイル名」の構成でまとめます。件数が多いと時間がかかります。</p>
          <a
            href={`/api/v1/exports/approved.zip${query}`}
            aria-disabled={invalidRange}
            className={`${linkClass} mt-auto border-primary bg-on-primary text-primary hover:bg-primary/5`}
          >
            ZIP をダウンロード
          </a>
        </div>
      </section>
    </div>
  );
}
