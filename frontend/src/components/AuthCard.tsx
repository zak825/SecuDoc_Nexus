import type { ReactNode } from "react";

/** ログイン・パスワード変更画面の共通の枠（システム名とコンセプトを添える）。 */
export function AuthCard({ title, children }: { title: string; children: ReactNode }) {
  return (
    <main className="flex min-h-dvh items-center justify-center px-4 py-12">
      <div className="w-full max-w-md">
        <div className="mb-6 text-center">
          <p className="text-2xl font-bold tracking-wide text-primary">SecuDoc Nexus</p>
          <div aria-hidden="true" className="mx-auto mt-2 h-1 w-12 rounded bg-accent-gold" />
          <p className="mt-3 text-sm text-text/80">外に出さない。最後は人が決める。</p>
        </div>
        <section className="rounded-lg border border-primary/20 bg-on-primary p-6">
          <h1 className="mb-4 text-lg font-bold text-primary">{title}</h1>
          {children}
        </section>
      </div>
    </main>
  );
}
