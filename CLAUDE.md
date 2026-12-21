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
- **外部のパブリックAI API（Azure OpenAI、OpenAI、Anthropic API 等）をアプリから呼ばない。** 推論はローカルの Ollama（既定は `qwen2.5:7b-instruct-q4_K_M`）のみ。既定モデルは V-05 の計測で llama3 から変更した（根拠は `docs/eval-results.md`）。
- OCR はアダプタ構成：Azure VM 導入時は Private Endpoint 経由の Azure AI Document Intelligence、オンプレ時はローカルOCR（候補 YomiToku）。Document Intelligence の切断コンテナは使わない。
- AI に自動確定させない（Human-in-the-Loop）。確信度が高くても `AWAITING_APPROVAL` 止まり。

## 2. 技術スタックとディレクトリ

- バックエンド：Python 3.11+ / FastAPI / Pydantic v2 / pydantic-settings / httpx（非同期）/ SQLAlchemy 2.x / Alembic
- DB：開発・テストは SQLite（WAL）、Docker Compose 配布版は PostgreSQL 16
- フロントエンド：Next.js（App Router・TypeScript strict・standalone）＋ Tailwind CSS。配色は `docs/design/color-palette.md` のトークンのみ使用
- 配布：Docker Compose（proxy=Caddy / frontend / backend / ollama / db / ocr-local）

```text
backend/
├── app/
│   ├── main.py
│   ├── cli.py                     # 初期管理者作成など（P1-05）
│   ├── core/                      # config.py, database.py, security.py
│   ├── models/                    # SQLAlchemy モデル
│   ├── schemas/                   # Pydantic スキーマ
│   ├── api/v1/endpoints/          # auth, users, documents, exports, approved, audit_logs, system
│   └── services/                  # ocr_service, slm_service, validation_service, pipeline_service, queue_service
├── alembic/
├── tests/
└── eval/                          # 精度評価（P2-01）
frontend/                          # Next.js（P2-04〜）
ocr-local/                         # YomiToku ラッパーサービス（P2-09）
deploy/                            # compose.yml, compose.gpu.yml, Caddyfile, install.sh, build-offline-package.sh
docs/                              # ROADMAP.md, design/color-palette.md, install/, api/
```

## 3. ドメイン仕様（要点）

- 抽出5項目：`document_type`（申請書/通知書/契約書/請求書/その他）、`issue_date`（YYYY-MM-DD、和暦→西暦）、`document_number`、`sender`、`recipient`
- `confidence_score`（0.0〜1.0）。閾値デフォルト 0.85 以上→`AWAITING_APPROVAL`、未満または必須項目欠損→`NEEDS_REVIEW`
- ステータス：`PENDING` / `AWAITING_APPROVAL` / `NEEDS_REVIEW` / `APPROVED` / `FAILED`
- 保存先：承認前（PENDING・AWAITING_APPROVAL・NEEDS_REVIEW・FAILED）は確信度にかかわらず `storage/QUARANTINE/{document_id[:8]}_{safe_filename}`。`storage/APPROVED/<文書種別>/{issue_date}_{sender}_{document_type}_{document_number}{ext}` に入るのは人が承認した文書だけ
- 一括承認の対象は AWAITING_APPROVAL のみ。NEEDS_REVIEW は1件ずつ確認して承認する
- ファイル移動は必ず「コピー（`shutil.copy2`）→ 存在とサイズ検証 → 元ファイル削除」
- SLM 出力が JSON 不正・必須項目欠損なら 1 回だけ自動リトライ（最大2回試行）、それでもダメなら例外を投げず `NEEDS_REVIEW` へ
- OCR テキストはプロンプト投入前に冒頭 `OCR_HEAD_CHARS`（既定600）＋末尾 `OCR_TAIL_CHARS`（既定300）へトリミング（P2-02 で 4,000 文字の先頭切り詰めから変更）
- 発行日と文書番号は正規表現で抽出し、SLM は文書種別・差出人・宛先の3項目だけを JSON Schema（structured outputs）で出力する（`SLM_FIELDS_MODE=rules`）。差出人・宛先は「組織名と部署名まで」とし、敬称・役職・人名はコードの後処理で除く
- 項目ごとの自動判定 `field_checks`（OCR にあるか・途中で切れた疑い・正規表現との一致）を確信度に反映し、API でも返す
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
- API のエラー応答や `error_message` に例外の文字列・内部パスを入れない（利用者には定型文、詳細はログ）。
- フロントエンドはブラウザから同一オリジンの `/api` だけを呼ぶ。`any` 禁止、API 型は OpenAPI から生成する。
- 既存の良い設計（JSON の防御的切り出しパース、`sanitize_path_segment`、安全なフォールバック）は壊さない。

## 5. 作業の進め方

- 変更前に関係ファイルを読み、方針を短く示してから実装する。大きな変更（3ファイル以上・DB スキーマ変更）は先に計画を見せて確認を取る。
- 1タスクごとに pytest のテストを書いて実行し、通ることを確認してから完了とする（テストは `backend/tests/`）。
- ブランチはフェーズ単位で分ける。新しいフェーズの最初のタスクに着手するときは、最新の `main` から `Phase{フェーズ番号}`（例：`Phase1`、`Phase2`）という名前のブランチを作り、そのフェーズの作業はすべてそのブランチで行う。
  - 作成前に `git status` で未コミットの変更がないこと、`git branch` で同名ブランチがまだないことを確認する。同名ブランチがあれば新しく作らずにそこへ切り替える。
  - 前のフェーズのブランチが `main` にマージされていない場合は、ブランチを作らずにユーザーへ報告し、マージするかどうかの判断を仰ぐ。
  - 作業中は `main` に直接コミットしない。`main` へのマージはユーザーの指示があるときだけ行う。
- コミットは 1タスク＝1コミット、日本語の Conventional Commits 風（例：`feat(slm): JSON抽出失敗時の自動リトライを追加`）。push はユーザーの指示があるときだけ。
- `.env`、`storage/` 配下の実データ、モデル重みは絶対にコミットしない。
- Azure リソースの作成・削除・GPU VM の起動など課金が発生する操作は、コマンドを提示するだけにして実行しない。

## 6. 実装計画とタスクの進め方

詳細な計画は `docs/ROADMAP.md` にある。タスクはIDで指示される（例：「P1-05 をやって」）。

- 着手時：`docs/ROADMAP.md` の該当タスクと「共通で守ること」「API 一覧」「ステータス遷移」を読んでから計画を示す。
- 完了時：ROADMAP の `[ ]` を `[x]` にし、完了日と実績時間を書く。見積から大きくずれたら一言理由を添える。
- 完了時：この節の末尾にある「次に着手するタスク」の行も、次のタスク ID と内容に書き換える（タスクを1つ終えるたびに必ず更新する）。
- ROADMAP の仕様と既存コードが食い違う場合は、勝手にどちらかに合わせず、差分を報告して判断を仰ぐ。
- 【手作業】と書かれたタスクは、手順とコマンドを示すだけにして実行しない。

| フェーズ | 期間 | 内容 | タスク |
|---|---|---|---|
| Phase 1 | 〜12/20 | バックエンド完成（承認前隔離の修正、テスト、OCR アダプタ、Alembic、認証、職務分離・監査ログ、アップロード検証、非同期キュー） | P1-00〜P1-09 |
| Phase 2 | 12/21〜1/10 | 精度評価、Next.js UI（一覧・2画面対比・管理画面）、出力機能、ローカル OCR、Docker Compose、GPU 自動検出、オフラインパッケージ | P2-01〜P2-13 |
| Phase 3 | 1/11〜1/31 | 結合テスト、導入手順書、API 仕様、README、プレゼン・デモ動画 | P3-01〜P3-07 |
| Phase 4 | 2月 | デモ環境準備、会場ネットワーク不通時の備え | P4-01〜P4-03 |

**次に着手するタスク：V-06（【手作業】ローカル OCR の実測。残りは複数ページの PDF と Qwen 使用時のメモリ。検証一覧は ROADMAP の Phase 2 末尾、V-01〜V-05 は完了）。既定モデルは Qwen に変更済みで、VM の deploy/.env への反映が必要。P2-13（GPU 検証・WSL2）は V-09 で行う。Azure VM での作業が P2-09 の実測（ocr-local/README.md）・P2-12 の外向き遮断環境での導入に残っている**