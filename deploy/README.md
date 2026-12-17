# deploy：Docker Compose 一式

1組織＝1導入の構成（proxy＝Caddy・frontend・backend・ollama・db＝PostgreSQL 16・ocr-local）。
詳しい導入手順・動作要件・バックアップは `docs/install/`（P3-02）にまとめる。

| ファイル | 内容 |
|---|---|
| `compose.yml` | 実行時の構成（イメージ・ネットワーク・ボリューム・ヘルスチェック） |
| `compose.build.yml` | アプリのイメージ（frontend・backend・ocr-local）をソースからビルドする設定 |
| `compose.azure.yml` | Azure の Document Intelligence（Private Endpoint）を使うときだけ backend に外向きの経路を足す |
| `Caddyfile` | HTTPS の入口（`tls internal`・TLS 1.2/1.3）と振り分け |
| `install.sh` | 導入スクリプト（`.env` の生成・イメージとモデルの用意・マイグレーション・起動） |
| `.env.example` | `.env` の見本（`.env` は install.sh が作る。コミットしない） |

## ネットワーク（Zero Outbound）

```text
利用者のブラウザ ──HTTPS 443──▶ proxy ─┬─▶ frontend
                                        └─▶ backend ─┬─▶ db
                                                      ├─▶ ollama
                                                      └─▶ ocr-local
   edge（公開）                internal（internal: true ＝外に出る経路が無い）
```

- 公開ポートは proxy の 443 だけ。frontend・backend・ollama・db・ocr-local は `internal` にだけ属し、インターネットに出られない。
- Ollama のモデルは導入時だけ一時的なコンテナで取得し、同じボリューム（`secudoc_ollama`）に置く。
- Azure 構成（`--ocr azure`）だけ `compose.azure.yml` で backend に外向きの経路を足す。VM の NSG で Private Endpoint 以外を拒否する。

## 使い方

```bash
cd deploy
./install.sh                      # オンライン導入（ローカル OCR＝YomiToku）
./install.sh --ocr-target tesseract
./install.sh --ocr azure          # .env に AZURE_DOC_INTELLIGENCE_ENDPOINT と KEY を書いてから
docker compose exec backend python -m app.cli create-admin --username admin
```

install.sh は `.env` に `COMPOSE_FILE` と `COMPOSE_PROFILES` を書くため、以後は `docker compose ps`・`logs`・`down` などをそのまま使える。
解析キューのワーカーは backend と同じプロセスで動くので、backend のレプリカやワーカー数は増やさない。
