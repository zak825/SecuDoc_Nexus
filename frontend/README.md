# SecuDoc Nexus フロントエンド

Next.js（App Router・TypeScript strict・`output: "standalone"`）＋ Tailwind CSS v4。

- ブラウザは同一オリジンの `/api` だけを呼ぶ。認証は FastAPI が発行する HttpOnly Cookie（JWT）と、ダブルサブミット方式の CSRF トークン（`X-CSRF-Token`）。
- サーバー側の fetch や Server Actions から認証付き API は呼ばない（画面はすべてクライアントコンポーネントから API を呼ぶ）。
- 色は `src/app/globals.css` の `@theme` にある `docs/design/color-palette.md` のトークンだけ。Tailwind の既定の色は無効にしてある（`bg-gray-100` などは使えない）。
- 閉域で動かすため Web フォント（Google Fonts など）は読み込まない。Next.js の利用統計も無効にする（`NEXT_TELEMETRY_DISABLED=1`）。

## 開発

```bash
# バックエンド（別ターミナル、backend/ で）。http で動かすため Cookie の Secure を外す
COOKIE_SECURE=false uvicorn app.main:app --reload

# フロントエンド（frontend/ で）
npm ci
npx next telemetry disable
npm run dev        # http://localhost:3000 。/api は BACKEND_ORIGIN（既定 http://127.0.0.1:8000）へ転送
```

## API の型を作り直す

バックエンドの API を変えたら、OpenAPI を書き出してから型を生成する。

```bash
cd backend && python -m app.cli export-openapi --output ../frontend/openapi.json
cd ../frontend && npm run gen:api   # src/lib/api/schema.d.ts を生成
```

## 確認

```bash
npm run lint
npm run typecheck
npm run build
```
