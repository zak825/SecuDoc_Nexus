# SecuDoc_Nexus 実装ロードマップ

- 作成日：2026-12-05（GitHub main の状態をもとに作成）／最終更新：2026-12-17（P1-00〜P1-08 の完了記録と、P2-01〜P2-12 の実装結果を反映。P2-02・P2-09・P2-12 の Azure VM での検証と、P2-13 は未実施）
- 使い方：Claude Code には「P1-03 をやって」のようにタスクIDで指示する。着手時に該当タスクを読み、完了したら `[ ]` を `[x]` にして完了日と実績時間を書き込む。
- 見積の前提：平時 1日2.5h、冬休み 1日7.5h（12/31〜1/2 は休み）。

| フェーズ | 期間 | 使える時間 | 計画工数 | 予備 |
|---|---|---|---|---|
| Phase 1：バックエンド完成 | 12/6〜12/20 | 約37h | 40h | −3h（あふれた分は冬休み初日へ） |
| Phase 2：UI・配布パッケージ | 12/21〜1/10 | 約135h | 112h | 約23h |
| Phase 3：仕上げ | 1/11〜1/31 | 約50h | 47h | 約3h |
| Phase 4：発表直前〜当日 | 2月 | ― | ― | ― |

---

## 共通で守ること（全タスクの完了条件）

- 新しいコードには pytest のテストを付け、`pytest` がすべて通ること。フロントエンドは `npm run lint` と `npm run build` が通ること。
- 外部への通信を増やさない。Ollama・OCR・DB 以外への HTTP 通信をアプリに追加しない。
- API のエラー応答に例外メッセージ・内部パス・スタックトレースを含めない（詳細はログへ、利用者には定型文とエラーコード）。
- 1タスク＝1コミット。スキーマ変更は Alembic のマイグレーションとセットにする（P1-04 以降）。

## API 一覧（最終形。各タスクはこの名前に合わせる）

| メソッド | パス | 権限 | 追加タスク |
|---|---|---|---|
| POST | `/api/v1/auth/login` ・ `/logout` ・ `/change-password` | ― / ログイン済 | P1-05 |
| GET | `/api/v1/auth/me` | ログイン済 | P1-05 |
| GET・POST | `/api/v1/users`、PATCH `/users/{id}`、POST `/users/{id}/reset-password` | 管理者 | P1-05 |
| POST | `/api/v1/documents/upload`（202・PENDING を返す） | 登録担当 | P1-08 |
| GET | `/api/v1/documents`、`/documents/{id}` | ログイン済 | 既存→P1-06 |
| GET | `/api/v1/documents/{id}/file` | ログイン済 | P2-03 |
| PATCH | `/api/v1/documents/{id}/metadata`（下書き保存） | 承認者 | P2-03 |
| POST | `/api/v1/documents/{id}/destination-preview` | 承認者 | P2-03 |
| POST | `/api/v1/documents/{id}/approve` | 承認者 | 既存→P1-06 |
| POST | `/api/v1/documents/approve-bulk` | 承認者 | P2-03 |
| POST | `/api/v1/documents/{id}/retry`（FAILED の再処理） | 登録担当 | P1-08 |
| GET | `/api/v1/exports/ledger.csv`、`/exports/approved.zip` | 承認者・管理者 | P2-07 |
| GET | `/api/v1/approved`、`/approved/{id}`、`/approved/{id}/file`（APIトークン可） | 承認者・APIトークン | P2-07 |
| GET | `/api/v1/audit-logs` | 管理者 | P1-06 / P2-08 |
| GET | `/api/v1/system/info`（OCRエンジン・モデル・GPU有無・バージョン） | ログイン済 | P2-03 / P2-11 |
| GET | `/health` | 認証なし | P2-03 |

## ステータス遷移（正）

```text
upload → PENDING ─┬→ AWAITING_APPROVAL ─(承認 / 一括承認)→ APPROVED
                  ├→ NEEDS_REVIEW ──────(修正して承認)───→ APPROVED
                  └→ FAILED ─(retry)→ PENDING
```

- 承認前のファイルは `storage/QUARANTINE/` に置く。正式フォルダ `storage/APPROVED/<文書種別>/` に入るのは APPROVED だけ。
- 一括承認の対象は AWAITING_APPROVAL のみ。NEEDS_REVIEW は1件ずつ画面で確認して承認する。

---

## Phase 1：バックエンド完成（12/6〜12/20）

### [x] P1-00 持ち越し確認と環境準備（1h・手作業あり）
- **完了：2026-12-05（実績 0.2h）。push 済み・color-palette 配置済み・requirements 分割済みを確認したのみ。P1-01〜P1-03 の実装済み項目もこのとき確認した。**
- ローカルに main へ push していない変更があれば先に push する。以下の P1-01〜P1-03 で「実装済み」と判明した項目は、確認だけして完了にする。
- 【手作業】プロジェクト資料の `design/color-palette.md` を `docs/design/color-palette.md` にコピーする。
- `requirements.txt` を本番用と開発用（`requirements-dev.txt`：pytest, pytest-asyncio, respx など）に分ける。

### [x] P1-01 承認前の文書を正式フォルダに入れない（最優先・3h）
- **完了：2026-12-05（実績 0.5h）。AWAITING_APPROVAL の追加・HITL の分岐は実装済みだった。保存先を storage/QUARANTINE/ に統一し、error_message を定型文に変更。見積より短いのは大半が実装済みだったため。**
- 現状の問題：確信度が高い文書が処理の時点で `APPROVED/` に書き込まれ、ステータスは `PENDING` のまま。`DocumentStatus` に `AWAITING_APPROVAL` がない。HITL の原則と FR-04 に反する。
- `schemas/document.py`：`DocumentStatus` に `AWAITING_APPROVAL` を追加して5種にする。
- `pipeline_service.py`：
  - `process_document` は確信度にかかわらず `storage/QUARANTINE/{document_id[:8]}_{safe_filename}` に保存する。ステータスは、確信度が閾値以上かつ必須項目がそろっていれば `AWAITING_APPROVAL`、そうでなければ `NEEDS_REVIEW` とする。
  - `build_destination_path` は承認時だけに使う関数とし、引数から `needs_review` の分岐をなくす。
  - 生成した最終パスを `resolve()` で確認し、`STORAGE_BASE_DIR` 配下でなければ例外とする。
- `error_message` に例外の文字列を入れない（定型文にし、詳細はログへ出す）。
- 完了条件：高確信度・低確信度・SLM失敗の3パターンで、ファイルが QUARANTINE にあり、APPROVED が空であることをテストで確認する。

### [x] P1-02 テスト基盤と既存サービスのテスト（4h）
- **完了：2026-12-05（実績 0.7h）。slm・pipeline・API のテストは実装済みだった。conftest.py（保存先・インメモリ SQLite）と validation_service のテストを追加し、小文字の和暦略号（r6.4.1 など）が変換できない不具合を修正。テスト 101 件通過。**
- `backend/tests/` を作成する。`conftest.py` には、tmp_path を保存先にした設定、インメモリ SQLite、`TestClient`、Ollama と OCR のモックを用意する。
- テスト対象：
  - `slm_service`：リトライが2回で止まること、入力のトリミング（P2-02 で冒頭＋末尾方式に変更する。文字数は設定値）、壊れた JSON の切り出し。
  - `validation_service`：和暦（令和元年・R6・平成31年など）、確信度の境界値 0.85。
  - `pipeline_service`：コピー→検証→削除。サイズ不一致のとき元ファイルが残ること。パストラバーサル（`../` を含む sender など）。
- 完了条件：`pytest` が通り、上の各項目に少なくとも1件ずつテストがあること。

### [x] P1-03 OCR アダプタ化（持ち越し・3h）
- **完了：2026-12-05（実績 0.5h）。OcrEngine・Azure 実装・OCR_ENGINE での切り替えは実装済みだった。FakeOcrEngine と APP_ENV を追加し、ファクトリ名を get_ocr_engine に統一、OLLAMA_MODEL の既定値を修正。SDK の移行は実機の Azure で確認できないため見送り（P1-09 の実機確認後に再検討）。**
- `ocr_service.py` に抽象クラス `OcrEngine.extract_text(file_bytes: bytes, content_type: str) -> str` を定義する。
- 既存の処理を `AzureDocumentIntelligenceEngine` として切り出す。可能なら SDK を `azure-ai-formrecognizer` から後継の `azure-ai-documentintelligence` に移行する（1時間で終わらなければ見送り）。
- `FakeOcrEngine` を作る。固定テキストを返し、開発とテスト専用。`APP_ENV=production` では選べないようにする。
- `OCR_ENGINE`（`azure` / `local` / `fake`）で切り替える `get_ocr_engine()` を作る。`local` は Phase 2 まで `NotImplementedError` ではなく「未対応」という設定エラーを返す。
- `OLLAMA_MODEL` の既定値を `llama3:8b-instruct-q4_K_M` に直す。`.env.example` も更新する。
- 【P1-09 の実測を受けて追加】Ollama 呼び出しで `options.num_ctx` を必ず指定する（`OLLAMA_NUM_CTX`、既定4096）。指定しないと既定の文脈長を超えた入力が警告なしに切り捨てられる。あわせて `keep_alive` を設定値（`OLLAMA_KEEP_ALIVE`）で渡せるようにし、アイドル後の初回にモデル読み込み（実測約10秒）が発生しないようにする。`num_thread` は指定しない（実測で効果なし）。
  - **追加分の完了：2026-12-16（実績 0.5h）。OLLAMA_NUM_CTX（既定4096、512〜131072）と OLLAMA_KEEP_ALIVE（既定30m）を追加し、リトライ時も含め毎回 Ollama に渡す。keep_alive は起動時に形式を検証し、整数だけの値（-1 など）は秒数として数値で送る（Ollama は文字列の "-1" を受け付けないため）。**

### [x] P1-04 Alembic 導入（2h）
- **完了：2026-12-05（実績 1h）。初期マイグレーション 0001、起動時の upgrade head、SQLite の WAL・外部キー・busy_timeout を設定。Alembic 導入前の DB は不足列を補って 0001 を付けて引き継ぐ。モデルとマイグレーションの差分をテストで検知する。**
- `backend/alembic/` を作り、現行の `documents` テーブルを初期マイグレーションにする。`init_db()` の `create_all` は廃止し、起動時に `alembic upgrade head` を実行する。
- SQLite では WAL モードを有効にする（ワーカーと API の同時書き込み対策）。

### [x] P1-05 認証とユーザー管理（10h）
- **完了：2026-12-05（実績 2.5h）。users テーブル（0002）、Argon2・JWT の HttpOnly Cookie、ダブルサブミット CSRF（/auth/login だけ対象外）、5回失敗で15分ロック、初回パスワード変更の強制、require_roles、利用者管理 API、create-admin CLI を実装。パスワードは12文字以上。同一オリジン運用のため CORS の全許可を外した。管理者が自分を無効化・降格する操作は 400 にした。見積より短いのは既存の設計が流用できたため。**
- `users` テーブル：id, username（一意）, display_name, password_hash, role（`REGISTRAR` / `APPROVER` / `ADMIN`）, is_active, must_change_password, failed_login_count, locked_until, created_at, updated_at。
- パスワードは argon2-cffi でハッシュ化する。JWT は PyJWT（HS256）で作り、`JWT_SECRET` は環境変数から読む。有効期限は8時間とし、リフレッシュトークンは作らない。
- Cookie は HttpOnly・SameSite=Strict・Secure にする。Secure は `COOKIE_SECURE` で切り替え、開発時だけ false にする。
- CSRF 対策：ダブルサブミット方式（`csrf_token` Cookie と `X-CSRF-Token` ヘッダーの一致を確認）。GET 以外のすべての API に適用する。
- ログインに5回失敗したら15分ロックする。`must_change_password` が true の間は、`/auth/change-password` と `/auth/me` 以外を 403 にする。
- 初期管理者は CLI で作る：`python -m app.cli create-admin --username admin`（パスワードは対話入力）。セルフサインアップは作らない。
- 権限チェック用の依存関数 `require_roles(...)` を作る。
- 完了条件：ログイン成功と失敗、ロック、CSRF 欠落時の 403、権限外の 403、初回パスワード変更の強制をテストで確認する。

### [x] P1-06 職務分離と監査ログ（5h）
- **完了：2026-12-05（実績 2h）。0003 で audit_logs・ai_extracted・登録者/承認者の外部キーを追加。職務分離（403）、条件付き UPDATE による承認の確保とファイル移動失敗時の取り消し、ai_extracted との比較による修正判定（差分を監査ログへ）、LOGIN/LOGIN_FAILED/UPLOAD/EXTRACTED/APPROVED/USER_CREATED/USER_UPDATED の記録、GET /audit-logs（利用者での絞り込みも追加）を実装。監査ログは ORM でも更新・削除を拒否する。文書 API に権限（一覧・詳細はログイン済み、アップロードは登録担当、承認は承認者）を適用。**
- `documents` に uploaded_by, approved_by（users.id）, approved_at, ai_extracted（AI抽出時点のメタデータの JSON スナップショット）を追加する。
- `audit_logs` テーブル：id, actor_id, action（`LOGIN` / `LOGIN_FAILED` / `UPLOAD` / `EXTRACTED` / `METADATA_UPDATED` / `APPROVED` / `RETRY` / `FILE_VIEWED` / `EXPORTED` / `USER_CREATED` / `USER_UPDATED`）, document_id, detail（変更前後の差分 JSON）, created_at。追記専用とし、更新・削除の API は作らない。
- 承認：
  - `uploaded_by == 承認者` なら 403 にする（職務分離）。
  - 対象のステータスが AWAITING_APPROVAL か NEEDS_REVIEW でなければ 409 にする。二重承認を防ぐため、ステータスは条件付き UPDATE で切り替える。
  - `is_manually_corrected` は `ai_extracted` と承認時の値を比べて判定する。今は常に true になっている。
- `GET /api/v1/audit-logs`（管理者、期間・操作・文書IDで絞り込み）。

### [x] P1-07 アップロード検証の強化（2h）
- **完了：2026-12-05（実績 0.5h）。マジックバイトの判定と 413 は実装済みだった。設定を MAX_UPLOAD_MB に改名し（ユーザー判断）、pypdf で破損・暗号化・0ページの PDF を 400 にした。テスト用 PDF を本物の PDF に差し替え。**
- マジックバイトで実際の形式を判定し（PDF・PNG・JPEG・TIFF）、拡張子と食い違えば 400 にする。
- `MAX_UPLOAD_MB`（既定20）を超えたら 413 にする。
- PDF は pypdf で開けるか、暗号化されていないかを確認する。破損していれば 400 とし、FR-01 の事前エラー判定を満たす。

### [x] P1-08 非同期キュー（6h）
- **完了：2026-12-05（実績 2h）。パイプラインを save_to_quarantine（アップロード時）と analyze_document（ワーカー）に分割。asyncio.Queue＋OLLAMA_MAX_CONCURRENCY 個のワーカー、起動時の PENDING 積み直し、PROCESS_TIMEOUT_SEC の時間切れで FAILED、結果は PENDING の文書にだけ条件付き UPDATE で反映し EXTRACTED を監査記録。POST /upload は 202、POST /{id}/retry（登録担当）を追加。OCR 失敗の文書もファイルは QUARANTINE に残る（retry 用）。lifespan 経由の実ワーカーでも結合テスト済み。**
- `POST /upload` はファイルを QUARANTINE に保存し、`PENDING` のレコードを作って 202 を即座に返す。
- アプリの lifespan で `asyncio.Queue` とワーカーを起動する。同時実行数は `OLLAMA_MAX_CONCURRENCY`（既定1）で決める。Redis や Celery は使わない。
- 起動時に `PENDING` のまま残っているレコードをキューに積み直す（クラッシュからの復旧）。
- 1件あたりの処理時間の上限は `PROCESS_TIMEOUT_SEC`（既定300）とし、超えたら `FAILED` にする。CPU 構成では1件1〜数分かかる実測があるため、既定値を下げない。
- `POST /{id}/retry` で FAILED の文書を PENDING に戻して再投入する。
- 完了条件：アップロード直後は PENDING、ワーカーの処理後は AWAITING_APPROVAL か NEEDS_REVIEW になることを、モックを使ったテストで確認する。

### [x] P1-09 【手作業】Azure VM 構築と実機での疎通確認（4h）— 完了：2026-12-16（実績時間は未記入）
- 元の STEP 4〜6 を行う：VM 作成、Docker と Ollama の導入、モデル取得、`nslookup` で Private Endpoint が `10.0.2.x` に解決されることの確認。
- 実際の Document Intelligence と Ollama で、ダミー文書3件を Swagger UI から流す。1件あたりの処理時間を記録する（プレゼンで使う数値になる）。
- 【今週中に確認】GPU クォータ申請の結果。Azure for Students では GPU クォータが通らないこともある。通っていなければ P2-13 の代替案に切り替える。

**結果（2026-12-16）：STEP 4〜6、Swagger UI でのダミー文書3件の投入、GPU クォータの確認まで完了。**

- GPU クォータ：Standard NCASv3_T4 Family（Japan East、4 vCPU）を申請したが却下（Azure for Students は GPU クォータの引き上げ対象外）。P2-13 を WSL2 での検証に切り替えた。
- 構築内容（当初計画からの変更点を含む）
  - `vm-doc-backend`：Ubuntu **24.04** LTS（22.04 が選択肢になかったため）、`Standard_D4as_v4`（4 vCPU / 16GB。v5 が選択肢になかったため）、Standard SSD 64GB、自動シャットダウン 23:00（JST）。
  - パブリックIPを付与し、NSG で SSH（22）だけを自分の IP に限定して開放。新しい VNet はサブネットが既定でプライベート（暗黙の外向き通信なし）で、NAT Gateway は予算に合わないため。アプリのポートは公開せず、Swagger UI は SSH ポート転送（`ssh -L 8000:127.0.0.1:8000`）で開く。
  - Ollama は Docker コンテナで稼働し、`127.0.0.1:11434` のみに公開（P2-10 の Compose 構成と同じ形）。モデル：`llama3:8b-instruct-q4_K_M`、比較用に `qwen2.5:7b-instruct-q4_K_M` も取得済み。
  - SSH 鍵は手元 PC の `~/.ssh/` に置き、本人のみ読み取り可の権限にした（`~/.ssh/config` に `secudoc-vm` として登録）。
- 閉域の確認結果（展示の根拠として使う）
  - VM 内：`nslookup di-doc-classifier-dev.cognitiveservices.azure.com` → `10.0.2.x`。Document Intelligence API（`documentModels`）→ **200**。
  - 手元 PC（インターネット側）：同じ URL・正しいキー → **403**（パブリックアクセス拒否）。
- CPU 推論の実測（架空の通知文 約390文字、`format: json`、`num_ctx: 4096`）

| モデル | 入力トークン | 入力の読み込み | 出力 | 合計（初回） |
|---|---|---|---|---|
| llama3:8b-instruct-q4_K_M | 291 | 11.4 tok/s | 3.6 tok/s（63トークン） | 42.9 秒 |
| qwen2.5:7b-instruct-q4_K_M | 321 | 12.0 tok/s | 4.0 tok/s（70トークン） | 54.6 秒（うちモデル読み込み 10.2 秒） |

  - 同一プロンプトの2回目はキャッシュで入力の読み込みがほぼ0秒になる（17〜19秒）。実際の文書は毎回異なるため、初回の値を実力値とする。
  - `num_thread: 4` を指定しても変化なし（4 vCPU＝物理2コアのため）。既定のまま進める。
  - 日本語は約0.75トークン/文字。OCR テキストを4,000文字入れると入力の読み込みだけで4分超になるため、P2-02 で入力と出力を削る。
- 実機でのパイプライン確認（架空のスキャン風 PDF 3件：通知書・請求書・契約書）
  - P1-01 の動作を実機で確認：3件とも `storage/QUARANTINE/` に保存され、`storage/APPROVED/` は空、ステータスは `AWAITING_APPROVAL`。
  - 処理時間（OCR＋SLM）：通知書 106秒（初回の読み込みを含む可能性あり）、請求書 38秒、契約書 60秒。平均 約68秒。
  - 文書種別・発行日・文書番号は3件とも正解（和暦の変換、文書末尾にある契約書の締結日を含む）。
  - 差出人・宛先は、P2-02 の定義に照らすと6項目中1項目のみ正解（敬称付き、人名入り、宛先の部署名の欠落）。
  - 確信度が3件とも 1.0 で、誤り（請求書の宛先で部署名が欠落）を反映できていない。P2-02 で改善する。

> Phase 1 では簡易 UI を作らず、Swagger UI で動作を確認する（当初の計画からの変更）。Streamlit で簡易 UI を作ってから Phase 2 で Next.js に作り直すと二度手間になるためで、UI は Phase 2 で Next.js 一本に絞る。

---

## Phase 2：UI・出力・配布パッケージ（12/21〜1/10）

目安の順序：第1週（12/21〜27）に P2-01〜P2-06、第2週（12/28〜30・1/3）に P2-10 と P2-07、第3週（1/4〜10）に P2-08・P2-09・P2-11〜P2-13。

### [x] P2-01 ダミー文書セットと精度評価スクリプト（6h）
- **完了：2026-12-17（実績 約1.5h）。架空の公文書25件（申請書5・通知書7・契約書5・請求書6・その他2、和暦・西暦・令和元年・平成、PDF9・PNG7・JPEG9、うち13件スキャン風）を `eval/dataset.py` で定義し、`python -m eval.generate_documents` で生成。P1-09 のダミー文書と expected.json は手元に見つからなかったため、記録にある当事者（みなと市総務部総務課など）で同名の3件を作り直した（原本があれば差し替え可）。`python -m eval.run` は項目別正答率・振り分け・`ocr_sec`/`slm_sec`/`total_sec` を BOM 付き CSV に出す。OCR を通さず全文テキストを SLM に渡す `--ocr text` と、モデル比較用の `--model` を追加。パイプラインは段階ごとの時間をログと解析結果（`StageTimings`）に出す。実機（Azure VM）での計測は未実施。**
- 自作の架空の公文書を20〜30件作る（4種別、和暦と西暦、スキャン風の画像を含む）。実在の公文書や個人情報は使わない。
- 最初の3件は、P1-09 で使ったダミー文書（`dummy_01_notice.pdf`・`dummy_02_invoice.pdf`・`dummy_03_contract.pdf`）と `expected.json` をそのまま使う。正解は P2-02 の「差出人・宛先の定義」に従う。
- `eval/expected.json` に正解を書き、`python -m eval.run` で項目別の正答率・振り分け結果・1件あたりの処理時間を CSV に出す。
- パイプラインで OCR と SLM の所要時間を分けてログに出し、評価結果の CSV にも `ocr_sec`・`slm_sec`・`total_sec` の列として出す。
- この数値はプレゼンに使う（例：「5項目の抽出精度 ○%、要確認への振り分け ○%」）。

### [ ] P2-02 抽出精度と速度の改善（8h）
- **実装完了・実機計測待ち（2026-12-17、実績 約2h）。** structured outputs（`OLLAMA_OUTPUT_FORMAT=schema`、文書種別は enum）と JSON モードの切り替え、冒頭600＋末尾300文字のトリミング、固定の指示文を先頭・文書テキストを末尾にしたプロンプト、正規表現による発行日・文書番号の抽出（`SLM_FIELDS_MODE=rules` で SLM は3項目だけ）、敬称・役職・人名を除く後処理、`field_checks`（a・b・c と文書種別の妥当性）と確信度への反映（疑い1項目につき −0.2）、Alembic 0004（`documents.field_checks`）を実装。評価セットの全文テキストでは、正規表現が25件すべての発行日・文書番号を正しく取り、P1-09 の誤り（部署名の欠落）は「切れた疑い」として要確認に回ることをテストで確認した。
- 残り（Azure VM で実施）：`eval/README.md` の手順でリトライ率（schema と json）、`OCR_HEAD_CHARS`/`OCR_TAIL_CHARS` の妥当性、llama3 と qwen2.5 の比較、`error_docs_below_threshold` を計測し、結果とモデル選定の根拠を docs に残す。ローカル PC に Ollama が無いため未計測。
- 仕様の読み替え（要確認）：判定 (c)「正規表現の値と SLM の値の一致」は、SLM が3項目だけを出す既定の rules モードでは比べる値が無いため判定しない（null）。5項目を出させる `SLM_FIELDS_MODE=full` のときだけ判定する。
- プロンプトの例は、評価の正解が漏れないよう ROADMAP の例（みなと市など）ではなく別の架空の組織名にした。
- Ollama の structured outputs（`format` に JSON Schema を渡す方式）を試し、リトライ率を比べる。`document_type` は enum（申請書/通知書/契約書/請求書/その他）で縛る。
- 【差出人・宛先の定義（2026-12-16 決定）】
  - 差出人と宛先は「組織名と部署名まで」とし、役職・人名・敬称は含めない。宛先が「各自治会長」のように役職そのものの場合だけ、例外として役職を残す。
  - 契約書は甲を差出人、乙を宛先とする。
  - 敬称（様・御中・殿 など）の除去は、モデルの出力に頼らずコードの後処理で行う。プロンプトには定義と例を明記する。
  - 例：通知書（差出人 みなと市総務部総務課／宛先 各自治会長）、請求書（株式会社ミナトデータサービス／みなと市総務部情報政策課）、契約書（みなと市／株式会社ミナトデータサービス）。
- 【P1-09 の実測を受けて追加】CPU 構成での速度対策：
  - OCR テキストは冒頭 `OCR_HEAD_CHARS`（既定600）と末尾 `OCR_TAIL_CHARS`（既定300）だけを SLM に渡す。公文書は文書番号・日付・宛先・差出人・件名が冒頭にまとまっているが、契約書は締結日と当事者が末尾にあるため、冒頭だけでは足りない（P1-09 で確認）。評価セットで精度が落ちないことを確認してから既定値を決める。
  - プロンプトは「固定の指示文を先頭、文書テキストを末尾」の順にし、Ollama のプレフィックスキャッシュを効かせる。
  - 文書番号（「第◯号」など）と発行日（和暦・西暦）は正規表現で抽出し、SLM には文書種別・差出人・宛先の3項目だけを出させる（出力時間を約半分に）。
- 【確信度の改善（P1-09 で全件 1.0 になった問題への対応）】
  - `validation_service` で項目ごとの判定 `field_checks` を作り、API で返す。判定内容は次の3つ：(a) 値が OCR テキストに含まれるか、(b) 値を含む OCR の行から敬称を除いた文字列が値より長くないか（途中で切れた疑い）、(c) 正規表現の抽出値と SLM の値が一致するか。
  - `confidence_score` は `field_checks` の結果を反映して算出し、疑いのある項目があれば閾値未満になるように重み付けする。
  - `field_checks` は2画面 UI で疑わしい項目を強調表示するのにも使う。
  - 完了条件：評価セットで、誤りのある項目を含む文書のうち確信度が閾値未満になった割合を測り、結果を記録する。
- モデルを比べる：`llama3:8b-instruct-q4_K_M` と `qwen2.5:7b-instruct-q4_K_M`（Apache 2.0）。初回の実測では速度・トークン数・精度ともほぼ同等だったため、評価セットの結果で決める。同程度ならライセンス面で Qwen を選ぶ。根拠をドキュメントに残す。

### [x] P2-03 文書 API の拡張（6h）
- **完了：2026-12-17（実績 約1h）。`/file`（保存ルート配下の検証、inline＋RFC 5987 の filename*、nosniff・no-store・同一オリジンの iframe だけ許可、FILE_VIEWED を記録。承認済みは標準ファイル名で表示）、`PATCH /metadata`（承認待ち・要確認だけ、条件付き UPDATE、職務分離、変更前後を METADATA_UPDATED に記録、AI のスナップショットと確信度は変えない）、`/destination-preview`（保存ルートからの相対パス・同名の有無・承認に足りない項目）、`/approve-bulk`（承認待ちだけ、最大100件、1件ずつ職務分離などを判定して成功と失敗〈理由コード付き〉を返す。単独承認と同じ処理を共通化）、`/health`（認証なし・DB の疎通、失敗は 503）、`/system/info`（バージョン・OCR・モデル・抽出方式・閾値・待ち件数。GPU は P2-11 まで null、接続先 URL は返さない）。**
- `GET /{id}/file`：DB のパスを保存ルート配下か検証してから返す。`Content-Disposition: inline`（RFC 5987 の filename*）と `X-Content-Type-Options: nosniff` を付ける。閲覧は監査ログに残す。
- `PATCH /{id}/metadata`（下書き保存）、`POST /{id}/destination-preview`（標準ファイル名と保存先パスを返す。命名ロジックはバックエンドだけに置く）。
- `POST /approve-bulk`：対象は AWAITING_APPROVAL のみ。職務分離は1件ずつ判定し、結果を成功と失敗の一覧で返す。
- `GET /health`、`GET /system/info`。

### [x] P2-04 Next.js 基盤とログイン画面（10h）
- **完了：2026-12-17（実績 約1.5h）。Next.js 16.5・React 19.3・Tailwind CSS 4.3（`@theme` でパレットのトークンだけを定義し、既定の色は無効化）・TypeScript 5.9 strict・ESLint 10（`any` 禁止）。型は `python -m app.cli export-openapi` → `npm run gen:api`（openapi-typescript）で生成し、openapi-fetch で呼ぶ（GET 以外は CSRF ヘッダーを自動付与）。開発時だけ `next.config.ts` の rewrites で `/api` を FastAPI に転送。画面：ログイン（`next` は同一オリジンの相対パスだけ許可）、初回パスワード変更（変更まで他画面に進めない）、共通ヘッダー（利用者名・権限・パスワード変更・ログアウト）、権限別メニュー（未実装の画面は「準備中」として表示し、P2-05・P2-08 で有効にする）、フッターに `/system/info`。Web フォントは使わず、Next.js の利用統計は無効化。lint・typecheck・build が通り、実際のバックエンドと結合してログイン→トップ、初回ログイン→パスワード変更画面への誘導をヘッドレス Chrome で確認した。TypeScript は eslint-config-next と openapi-typescript の対応範囲のため 7 系ではなく 5.9 系。**
- `frontend/` に Next.js（App Router・TypeScript strict・`output: "standalone"`）と Tailwind CSS を導入する。色は `docs/design/color-palette.md` のトークンだけを theme に定義し、それ以外の色は使わない。
- API は、ブラウザから同一オリジンの `/api` を呼ぶ構成に限る（開発時は `next.config` の rewrites で FastAPI に転送）。サーバー側の fetch や Server Actions から認証付き API を呼ばない。
- API の型は `openapi-typescript` で FastAPI の OpenAPI から生成する。
- 画面：ログイン、初回パスワード変更、共通ヘッダー（ユーザー名・権限・ログアウト）、権限に応じたメニュー。

### [x] P2-05 文書一覧・アップロード画面（8h）
- **完了：2026-12-17（実績 約1h）。`/documents`：登録担当はドラッグ＆ドロップ（複数可、拡張子・サイズを事前確認し1件ずつ API を呼ぶ、受付・不可を件数と理由で表示）、ステータス別件数つきの絞り込みタブ（`GET /documents/status-counts` を追加）、バッジ（淡背景＋濃い文字＋アイコン）・確信度・登録者・登録日時、PENDING があるあいだ5秒ごとに更新、FAILED の再処理。承認者は承認待ちで自分の登録でない文書だけをチェックでき、一括承認の結果を成功・失敗の件数と理由で表示。API の応答に登録者・承認者の表示名と登録・更新日時（UTC と分かる形）を追加し、`/system/info` にアップロード上限を追加。**
- ドラッグ＆ドロップで複数アップロードする（1ファイルずつ API を呼ぶ）。
- 一覧：ステータスバッジ（淡い背景＋濃い文字、アイコンかラベルを必ず付ける）、確信度、登録者、日時、ステータスでの絞り込みを表示する。PENDING があるあいだは5秒ごとにポーリングする。
- AWAITING_APPROVAL をチェックボックスで選び、一括承認する（承認者のみ）。結果は成功と失敗の件数で表示する。

### [x] P2-06 2画面対比 UI（14h）
- **完了：2026-12-17（実績 約1.5h）。`/documents/[id]`：左に原本プレビュー（PDF は `/file` を iframe でブラウザ標準のビューア、画像は 50〜300% の拡大縮小と幅合わせ、TIFF は別タブで開くリンク）、右に5項目のフォーム（文書種別は選択式、発行日は日付入力）・確信度・要確認の項目数。`field_checks` で疑わしい項目を枠と「要確認」ラベルで強調し、理由（OCR に無い・途中で切れた疑い・書式と不一致など）を添える。人が書き換えた項目は強調をやめ「修正済み」と表示。入力が止まって 400ms 後に destination-preview を呼び、標準ファイル名・保存先・同名ファイルの有無を表示。操作は「承認して移動」（`--color-approved-strong`）・下書き保存（変更があるときだけ）・次の文書へ。文書種別か発行日が空なら承認できず、自分で登録した文書は職務分離の理由を表示して承認を無効化。登録担当・管理者は読み取り専用、解析中は自動更新、FAILED は再処理できる。完了時に ROADMAP の更新が漏れていたため 2026-12-17 に追記。**
- 左側：プレビュー。PDF はブラウザ標準のビューア（`/file` を iframe で表示）、画像は拡大縮小できる表示にする。pdf.js は必要になってから入れる。
- 右側：5項目のフォーム、確信度、`field_checks` で疑わしい項目の強調、標準ファイル名と保存先のプレビュー（入力のたびに destination-preview を呼ぶ。debounce あり）。
- 操作：下書き保存、「承認して移動」（主要ボタンは1つ、`--color-approved-strong`）、次の文書へ移動。NEEDS_REVIEW で必須項目が空なら承認できない。
- 職務分離に当たる場合（自分で登録した文書）は承認ボタンを無効にし、理由を表示する。

### [x] P2-07 出力機能（10h）
- **完了：2026-12-17（実績 約1.5h）。`GET /exports/ledger.csv`（承認済みのみ、BOM 付き UTF-8・CRLF、先頭が `= + - @`・タブ・CR のセルに `'` を付けて無害化、発行日の期間と種別で絞り込み、保存先は保存ルートからの相対パス）、`GET /exports/approved.zip`（`<文書種別>/<標準ファイル名>`、UTF-8 フラグ付き、1 MB ずつのストリーミング、欠落ファイルは「欠落ファイル一覧.txt」に記載）。承認時に PDF の文書情報へ種別・発行日・番号・差出人・宛先を書き込む（`WRITE_PDF_METADATA`、一時ファイル経由で置き換え、失敗しても承認は完了）。`api_tokens`（Alembic 0005、SHA-256 のハッシュだけを保存、`sdn_` で始まる平文は発行時に1回だけ返す）と管理者用の発行・一覧・失効 API。`/approved`・`/approved/{id}`・`/approved/{id}/file` は Bearer トークンかログイン中の承認者で読める。出力・API の読み出し・ファイル取得はすべて監査ログ（EXPORTED・FILE_VIEWED、トークン経由は via=api_token とトークン ID）に残す。画面は `/exports`（承認者・管理者）にダウンロードを追加。期間の絞り込みは承認日ではなく発行日で行う。**
- 文書台帳 CSV：BOM 付き UTF-8 で出力し、先頭が `= + - @`（タブ・CR を含む）のセルは先頭に `'` を付けて無害化する。期間と種別で絞り込める。
- ZIP：`<文書種別>/<標準ファイル名>` の構成でストリーミング出力する。UTF-8 のファイル名フラグを付ける。
- 承認時に、APPROVED に置いた PDF のプロパティへメタデータを書き込む（pypdf。画像は対象外）。
- `/approved` 系 API と API トークン：管理者が発行する読み取り専用トークン（DB にはハッシュだけを保存）を Bearer で受け付け、外部システムとの連携用にする。
- 出力したことは監査ログに残す。

### [x] P2-08 管理画面（6h）
- **完了：2026-12-17（実績 約1h）。`/admin/users`（一覧・作成・表示名と権限の変更・無効化・パスワード初期化。自分自身の降格と無効化は画面でも不可、ロック中・初回変更待ちを表示）、`/admin/audit-logs`（期間・操作・利用者・文書IDで絞り込み、50件ずつ、操作者の表示名と文書のファイル名を表示し、修正の前後・移動先・出力件数・トークン経由などを文章で表示。文書詳細の「この文書の操作履歴」から文書IDつきで開ける）、`/admin/api-tokens`（発行時に平文を1回だけ警告つきで表示しコピーできる、一覧・最終利用日時・失効）。監査ログ API の応答に `actor_name`・`document_filename` を追加し、日時を UTC と分かる形にした。**
- ユーザー管理：一覧、作成、権限の変更、無効化、パスワードの初期化。
- 監査ログの閲覧：期間・操作・ユーザー・文書で絞り込めるようにし、文書詳細から履歴へ移動できるようにする。展示でSIerに見せる場面なので、見やすさを優先する。
- API トークンの発行と失効。

### [ ] P2-09 ローカル OCR エンジン（12h）
- **実装完了・Azure VM での実測待ち（2026-12-17、実績 約2h）。** `ocr-local/`（FastAPI：`POST /ocr`・`GET /health`、PDF は pypdfium2 4.30 で画像化、TIFF は複数ページ対応、1件ずつ処理、ページごとの時間と最大メモリをログに出す）と、バックエンドの `LocalOcrEngine`（`OCR_ENGINE=local`、httpx で `OCR_LOCAL_URL` を呼ぶ）を実装。Dockerfile はビルド対象で YomiToku（既定・CPU 版 PyTorch）と Tesseract（jpn）を選ぶ。
- 実物の YomiToku 0.16.3 で確認したこと：(1) 請求書 dummy_02 を正しく読めた。(2) YomiToku の読み順は段組みを左の列から読むため、右寄せで冒頭にある題名・請求番号・請求日・差出人が末尾に回る。冒頭＋末尾のトリミング（P2-02）で落ちる恐れがあるため、上から下へ並べ直す処理を既定にした（`OCR_LOCAL_READING_ORDER`）。(3) huggingface_hub 2.x は `HF_HUB_OFFLINE=1` のときキャッシュ済みでも失敗するため、重みをビルド時に `/opt/models/yomitoku` へ保存して直接読ませ、オフラインで動くことをビルド中に確かめる。
- 参考値（手元の Windows PC・CPU、200dpi・1654×2339）：1ページ 12.4 秒。初回のモデル読み込みは重みの取得込みで約7分（イメージではビルド時に済ませる）。メモリ使用量と、Ollama と同時に 16GB に収まるかは Azure VM で `ocr-local/README.md` の手順で測る。
- ライセンス：YomiToku は CC BY-NC-SA 4.0（非商用）。展示・ポートフォリオでは YomiToku、製品化する場合は Tesseract 構成（Apache 2.0）を使う。
- `ocr-local/` に YomiToku を包んだ小さな FastAPI サービスを作り、別コンテナにする。`LocalOcrEngine` はそこを httpx で呼ぶ。
- PDF の画像化には pypdfium2 を使う（poppler 不要）。モデルの重みはイメージのビルド時に取得し、実行時にはネットワークへ出ない。
- 実測：CPU で1ページあたりの時間とメモリ使用量を測る。Ollama と同時に動かして 16GB に収まらなければ、ローカル OCR 構成の推奨メモリを 32GB として動作要件に書く。
- 代替案：重すぎる場合は Tesseract（jpn、Apache 2.0）を軽量構成として用意する。ライセンス面でも製品化しやすい。

### [x] P2-10 Docker 化と Compose（16h）
- **完了：2026-12-17（実績 約2.5h）。`deploy/compose.yml`（proxy＝Caddy 2.11・frontend・backend・ollama 0.40.22・db＝PostgreSQL 16.16・ocr-local〈profile `local-ocr`〉、イメージは版を固定）。ネットワークは公開用 `edge`（proxy だけ）と `internal: true`（それ以外すべて）に分け、公開ポートは proxy の 443 だけ。Azure 構成だけ `compose.azure.yml` で backend に外向きの経路を足す。アプリのビルド設定は `compose.build.yml` に分け、オフライン導入ではソースなしで動かせる。backend・frontend はマルチステージビルドで root 以外のユーザー、全サービスに healthcheck。Caddy は `tls internal`・TLS 1.2/1.3・HSTS・Server ヘッダー削除。`install.sh`（`.env` の生成〈JWT_SECRET・POSTGRES_PASSWORD は乱数、chmod 600〉、構成の決定、イメージのビルドと取得、Ollama のモデルを一時コンテナで取得、`python -m app.cli migrate`、ヘルスチェック待ち、初期管理者の作成とルート証明書の案内）。PostgreSQL は psycopg 3、アプリのログ（所要時間など）が `docker compose logs` に出るよう `LOG_LEVEL` を追加。**
- 手元の Docker Desktop で確認したこと：全イメージのビルド（ocr-local の YomiToku はビルド中にオフラインで動作確認）、PostgreSQL 16 で 0001〜0005 のマイグレーションと再実行、全サービスが healthy、HTTPS（TLS 1.1 は拒否・1.3 は可）、backend・frontend・ocr-local からインターネットに出られないこと、HTTPS 経由で登録→ocr-local（YomiToku）で OCR→正規表現で発行日と文書番号を抽出→要確認への振り分け、までの一連の流れ。ocr-local の最大メモリは 3.5GB（200dpi）。Ollama のイメージは回線の都合で取得できず、Ollama だけスタブに置き換えて確認した（Azure VM で実物を確認する）。イメージの大きさ：backend 350MB・frontend 301MB・ocr-local（YomiToku）3.9GB。
- `deploy/compose.yml` のサービス：proxy（Caddy、`tls internal` による TLS 1.2/1.3）、frontend、backend（ワーカーを含む）、ollama、db（PostgreSQL 16）、ocr-local（profile `local-ocr`）。
- 公開ポートは proxy の 443 だけにする。ollama・db・ocr-local は `internal: true` のネットワークに置き、インターネットへ出られない構成にする。これが Zero Outbound の実証になる。
- backend と frontend はマルチステージビルドで作り、root 以外のユーザーで実行する。各サービスに healthcheck を付ける。
- `deploy/install.sh`：`.env` の生成（JWT_SECRET などはランダム生成）、マイグレーション、初期管理者の作成案内。
- 開発とテストは SQLite のまま、Compose では PostgreSQL を使う。両方でマイグレーションが通ることを確認する。
- 以降のタスクでは、Compose で起動できる状態を保つ。

### [x] P2-11 GPU 自動検出（4h）
- **完了：2026-12-17（実績 約1h）。実機の GPU での確認は P2-13 で行う。** `deploy/compose.gpu.yml`（ollama と ocr-local に NVIDIA デバイスを割り当て、ocr-local は `OCR_LOCAL_DEVICE=cuda`、backend に `GPU_ENABLED=true`）。`install.sh --gpu auto|on|off`（既定 auto）：ホストの `nvidia-smi`（WSL2 の `/usr/lib/wsl/lib/nvidia-smi` を含む）に加え、`docker run --gpus all … nvidia-smi -L` がコンテナ内で動くかで判定し（NVIDIA Container Toolkit が無いと使えないため）、GPU があれば compose.gpu.yml を重ね、ocr-local を CUDA 版 PyTorch（cu124）でビルドする。判定はアプリのビルド前に行う。`/system/info` は Ollama の `/api/ps` の `size_vram` で GPU 使用中・CPU 推論・不明（モデル未読み込み）を返し（`gpu_in_use`、2秒で打ち切り）、導入時の構成を `gpu_configured` で返す。画面はフッターと管理者のトップ画面（動作環境）に表示。
- `deploy/compose.gpu.yml`（ollama と ocr-local に NVIDIA デバイスを割り当てる）を作る。`install.sh` で `nvidia-smi` と Docker の nvidia ランタイムの有無を確認し、あれば自動的に重ねて起動する。
- `/system/info` で GPU 利用の有無（Ollama の `/api/ps` の `size_vram`）を返し、管理画面と画面のフッターに表示する。

### [ ] P2-12 オフライン導入パッケージ（8h）
- **実装完了・Azure VM での検証待ち（2026-12-17、実績 約1h）。** `deploy/build-offline-package.sh [--gpu] [--ocr-target …] [--output …]`：アプリのイメージをビルドし、公開イメージと合わせて `docker save`、Ollama のモデルを一時コンテナで取得してボリュームを tar 化、導入に使うファイル（compose.build.yml は除く）・`offline.env`（版・OCR・GPU ビルドか・モデル）・`SHA256SUMS` をまとめて1つの tar にする（OCR の重みは ocr-local のイメージに含まれる）。`install.sh --offline`：チェックサムの確認（不一致なら何もせず止める）→`docker load`→GPU の検出→モデルをボリュームに展開→`--pull never` で起動。偽の docker コマンドを使ったテストで、パッケージの作成→展開→オフライン導入までの流れと、改ざんしたパッケージを拒否することを確認した。`.env` やパッケージの値は CRLF でも読めるようにした。
- 残り（Azure VM で実施）：実物のパッケージを作り、NSG で外向き通信をすべて拒否した VM にクリーンインストールして全機能が動くことを確かめる。手元の PC は Ollama のイメージ（3.3GB）の取得が回線の都合で失敗するため、実物のパッケージは作っていない。
- `deploy/build-offline-package.sh`：`docker save` でイメージを保存し、Ollama のモデルディレクトリ・OCR の重み・`install.sh`・SHA256 チェックサムをまとめて1つの tar にする。
- `install.sh --offline` では `docker load` で読み込んでから起動する。
- 検証：Azure VM の NSG でインターネットへの外向き通信をすべて拒否した状態でクリーンにインストールし、全機能が動くことを確認する。

### [ ] P2-13 【手作業】GPU 検証（WSL2・上限4h）
- 2026-12-16 方針変更：Azure の GPU クォータが却下されたため、Azure GPU VM での検証はやめる。GPU を搭載した自宅の Windows デスクトップ上の WSL2 で検証し、Windows 環境はそのまま維持する。
- 構成：Windows 側の NVIDIA ドライバー＋WSL2（Ubuntu）＋Docker Desktop（WSL2 バックエンド）。WSL2 の中に GPU ドライバーは入れない。
- 確認項目：
  - WSL2 内で `nvidia-smi` が動くこと。
  - P2-10 の Compose と同じイメージで、`install.sh` が GPU を検出して `compose.gpu.yml` を重ねて起動すること（P2-11 の検証）。
  - `/system/info` が GPU 利用ありを返すこと。
  - 精度評価スクリプト（P2-01）で処理時間を測り、CPU 構成（Azure VM）と比べること。
- 作業時間の上限は4時間。超えたら打ち切り、CPU 構成の実測値と「GPU ありの場合の想定」を資料で示す。その場合、P2-11 は「GPU 対応は未検証」と明記する。
- WSL2 は検証環境であり、正式な対応環境（Ubuntu 22.04/24.04＋Docker）は変えない。資料には「GPU 搭載 Windows PC の WSL2 で実測」と環境を明記する。

---

## Phase 3：仕上げ（1/11〜1/31）

### [ ] P3-01 クリーン環境での結合テスト（10h）
- オフラインパッケージから導入し、登録→抽出→確認・修正→承認→CSV・ZIP 出力→監査ログ確認の流れを、3つの権限で一通り試す。
- セキュリティ確認チェックリストを作る：パストラバーサル、CSV インジェクション、CSRF、権限の迂回、職務分離の迂回、未ログインでのファイル取得。結果を `docs/security-check.md` に残す。

### [ ] P3-02 導入手順書・動作要件・運用手順（6h）
- `docs/install/`：最小構成と推奨構成、オンライン導入とオフライン導入、Azure 参照構成（VNet と Private Endpoint）、バックアップ（pg_dump と storage）、アップデート、トラブルシュート。
- 動作要件の CPU 構成の処理時間は、P2-01 の評価セットの実測値で書く（NFR-05 の「1件あたり数十秒」は、実測に合わせて「約1分・非同期処理」などに修正する可能性が高い）。

### [ ] P3-03 API 仕様の整備（3h）
- OpenAPI の説明・例・タグを整え、`docs/api/openapi.json` に書き出す。API トークンを使った連携サンプル（curl・Python）を付ける。

### [ ] P3-04 README とアーキテクチャ図（4h）
- 構成図（閉域の境界・コンテナ・データの流れ）、画面キャプチャ、技術選定の理由、精度評価の結果を載せる。

### [ ] P3-05 プレゼン資料（12h）
- P1-09 の閉域確認（VNet 内は 10.0.2.x・200、外部は 403）の画面を「外に出さない」の根拠として使う。
- 処理時間は CPU 構成（Azure VM）と GPU 構成（WSL2）の実測値を並べて示す（P2-13 が打ち切りの場合は GPU を想定値として明記）。
### [ ] P3-06 デモ動画（8h）
- 2本作る：Azure 参照構成（Document Intelligence＋Private Endpoint）と、オンプレ構成（ローカル OCR・外向き通信を遮断した状態）。
- P2-13 が成功した場合は、GPU 構成（WSL2）で処理が速く終わる場面を短く入れる。

### [ ] P3-07 デモシナリオとリハーサル（4h）

---

## Phase 4：発表直前〜当日（2月）

- [ ] P4-01 1週間前：CPU VM で本番デモ環境を作り、ダミー文書を投入してリハーサルする。CPU では1件約1分かかるため、デモ用の文書は事前に処理しておき、当日はアップロードから「処理中」表示までと、処理済み文書の確認・承認を見せる構成にする。
- [ ] P4-02 会場のネットワークが使えない場合に備える：ノートPCでローカル OCR 構成をすべて動かし（外部通信なしで完結）、動画も用意する。
- [ ] P4-03 当日の後片付け：Azure VM の停止と、Azure のコストの確認。

---

## 遅れた場合に削る順番

1. P2-07 の API トークン（`/approved` はログインした承認者だけが使える形に縮小）
2. P2-07 の PDF プロパティ書き込み
3. P2-13 の GPU 検証（CPU の実測値と想定値で代替。P2-11 は未検証と明記）
4. P2-09 のローカル OCR を Tesseract に置き換える（YomiToku は見送り）
5. P2-08 の監査ログ画面を一覧表示だけにする

削らないもの：P1-01（承認前隔離）、認証と職務分離、2画面対比 UI、Docker Compose での導入。この4つが「外に出さない。最後は人が決める。」を実証する部分になる。
