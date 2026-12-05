# CLAUDE.md — SecuDoc_Nexus（閉域AI 公文書自動仕分けシステム）

このファイルは Claude Code がセッション開始時に必ず読む、本リポジトリの作業ルールです。
ユーザーとのやり取り・コメント・コミットメッセージ・ドキュメントは **日本語** で書くこと（コード中の識別子は英語）。

---

## 1. プロジェクトの前提（変更禁止の決定事項）

- コンセプト：「外に出さない。最後は人が決める。」
- 2027年2月中旬の企業向け作品展示会に出展する就職活動用ポートフォリオ。**主要機能は 2027-01-10 までに完成**させる。
- 作業時間は平時 1日2〜3h、冬休み（2026-12-21〜2027-01-10）1日7〜8h。**この時間で実装しきれない提案はしない**。リスクがあれば遠慮なく指摘し、代替案を出すこと。
- 提供形態：利用者が用意したマシン（オンプレ／クラウドVM）上で動く **Docker Compose 一式（FastAPI・Ollama・UI・DB）**。**1組織＝1導入**。マルチテナントSaaSにはしない（`tenant_id` は作らない）。
- 対応環境：Ubuntu 22.04/24.04 ＋ Docker。NVIDIA GPU は任意（自動検出）。
- **外部のパブリックAI API（Azure OpenAI、OpenAI、Anthropic API 等）をアプリから呼ばない。** 推論はローカルの Ollama（`llama3:8b-instruct-q4_K_M`）のみ。
- OCR はアダプタ構成：Azure VM 導入時は Private Endpoint 経由の Azure AI Document Intelligence、オンプレ時はローカルOCR（候補 YomiToku）。Document Intelligence の切断コンテナは使わない。
- AI に自動確定させない（Human-in-the-Loop）。確信度が高くても `AWAITING_APPROVAL` 止まり。

## 2. 技術スタックとディレクトリ

- Python 3.11+ / FastAPI / Pydantic v2 / pydantic-settings / httpx（非同期）/ SQLAlchemy 2.x / SQLite（将来 PostgreSQL）
- UI：Phase 2 で Next.js（TypeScript）または Streamlit。配色は `docs/design/color-palette.md` に厳密に従う。

```text
backend/
├── .env.example
├── requirements.txt
└── app/
    ├── main.py
    ├── core/config.py                 # pydantic-settings
    ├── schemas/document.py
    ├── api/v1/router.py
    ├── api/v1/endpoints/documents.py  # 現在モック応答
    └── services/
        ├── ocr_service.py             # → OcrEngine アダプタ化予定
        ├── slm_service.py             # Ollama /api/generate・JSON抽出
        ├── validation_service.py      # 確信度計算・振り分け
        └── pipeline_service.py        # OCR→SLM→検証の統括
```

## 3. ドメイン仕様（要点）

- 抽出5項目：`document_type`（申請書/通知書/契約書/請求書/その他）、`issue_date`（YYYY-MM-DD、和暦→西暦）、`document_number`、`sender`、`recipient`
- `confidence_score`（0.0〜1.0）。閾値デフォルト 0.85 以上→`AWAITING_APPROVAL`、未満または必須項目欠損→`NEEDS_REVIEW`
- ステータス：`PENDING` / `AWAITING_APPROVAL` / `NEEDS_REVIEW` / `APPROVED` / `FAILED`
- 保存先：承認前は `storage/NEEDS_REVIEW/` 等の隔離領域（ファイル名 `{document_id[:8]}_{safe_filename}`）、承認後は `storage/APPROVED/<文書種別>/{issue_date}_{sender}_{document_type}_{document_number}{ext}`
- ファイル移動は必ず「コピー（`shutil.copy2`）→ 存在とサイズ検証 → 元ファイル削除」
- SLM 出力が JSON 不正・必須項目欠損なら 1 回だけ自動リトライ（最大2回試行）、それでもダメなら例外を投げず `NEEDS_REVIEW` へ
- OCR テキストはプロンプト投入前に先頭 4,000 文字へトリミング（`MAX_OCR_CHARS = 4000`）
- アップロードは即 `PENDING` を返し、処理はキューで順次実行（Ollama 同時実行 1〜2）
- 認証：自前（Argon2 ＋ JWT を HttpOnly Cookie）。権限は 登録担当／承認者／管理者。登録者と承認者は同一人物不可。セルフサインアップなし
- 監査ログ：登録者・承認者・手動修正の有無と内容・移動先パス・日時
- 出力：文書台帳CSV（BOM付きUTF-8、先頭が `= + - @` のセルは無害化）、ZIP（`<文書種別>/<標準ファイル名>`）、PDFプロパティへのメタデータ書込み（pypdf）、REST API

## 4. コーディング規約

- 省略禁止：`# TODO`、`...`、`pass` だけの仮実装を残さない。完成したコードを書く。
- 型ヒント必須。公開関数には docstring（日本語可）。
- 秘密情報（APIキー・エンドポイント・パスワード）のハードコード禁止。すべて `core/config.py`（pydantic-settings）経由で `.env` から読む。新しい設定項目を足したら `.env.example` にも追記する。
- ユーザー入力由来の文字列をパスに使うときは必ず `sanitize_path_segment` を通し、最終パスが保存ルート配下にあることを `resolve()` で検証する（パストラバーサル対策）。
- アップロードは拡張子と MIME とマジックバイトを検証し、サイズ上限を設ける。
- ブロッキング処理は `asyncio.to_thread`、HTTP は `httpx.AsyncClient`。
- 例外はサービス層で握りつぶさず、ログに残してステータス（`FAILED`／`NEEDS_REVIEW`）に反映する。ログに文書本文や個人情報を丸ごと出さない。
- 既存の良い設計（JSON の防御的切り出しパース、`sanitize_path_segment`、安全なフォールバック）は壊さない。

## 5. 作業の進め方

- 変更前に関係ファイルを読み、方針を短く示してから実装する。大きな変更（3ファイル以上・DB スキーマ変更）は先に計画を見せて確認を取る。
- 1タスクごとに pytest のテストを書いて実行し、通ることを確認してから完了とする（テストは `backend/tests/`）。
- コミットは 1タスク＝1コミット、日本語の Conventional Commits 風（例：`feat(slm): JSON抽出失敗時の自動リトライを追加`）。push はユーザーの指示があるときだけ。
- `.env`、`storage/` 配下の実データ、モデル重みは絶対にコミットしない。
- Azure リソースの作成・削除・GPU VM の起動など課金が発生する操作は、コマンドを提示するだけにして実行しない。

## 6. 現在のタスク（上から順に）

1. [x] `slm_service.py`：JSON 抽出失敗時の自動1回リトライ（パース結果が空、または `document_type` と `issue_date` が両方 `None` のとき） — 完了（2026-12-05、再試行時は補足指示＋温度0.2、`backend/tests/test_slm_service.py`）
2. [x] `slm_service.py`：`MAX_OCR_CHARS = 4000` でトリミング — 実装済みを確認、テスト追加（2026-12-05）
3. [x] `pipeline_service.py`：ファイル実体の保存、標準リネーム規則、`approve_and_move_document`（コピー→検証→削除） — 完了（2026-12-05、承認前は AWAITING_APPROVAL/NEEDS_REVIEW に隔離、`backend/tests/test_pipeline_service.py`）
4. [x] SQLAlchemy の `DocumentRecord`（`sqlite:///./storage/secudoc.db`、ステータス5種・メタデータ・`is_manually_corrected`・`uploaded_by`・`approved_by`）と、`documents.py` の `POST /upload`・`GET /{document_id}`・`POST /{document_id}/approve`・`GET /` を実ロジックへ結合 — 完了（2026-12-05、uploaded_by/approved_by は認証導入まで NULL、`backend/tests/test_documents_api.py`）
5. [x] `ocr_service.py`：`OcrEngine.extract_text(file_bytes, content_type) -> str` を定義し、既存処理を `AzureDocumentIntelligenceEngine` として切り出し。`OCR_ENGINE` 環境変数で切替（`LocalOcrEngine` は Phase 2） — 完了（2026-12-05、`create_ocr_engine` で選択、`backend/tests/test_ocr_service.py`）

以降（Phase 1 残り）：認証・権限、非同期キュー、簡易UI。Phase 2：2画面対比UI、出力機能、Docker Compose 配布・オフラインパッケージ、ローカルOCR、GPU自動検出。

タスクを終えたら、このセクションのチェック状況を更新すること。
