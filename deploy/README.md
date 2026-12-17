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

## GPU（P2-11）

`install.sh` は既定（`--gpu auto`）で NVIDIA GPU を検出する。ホストの `nvidia-smi` に加え、`docker run --gpus all … nvidia-smi` が
コンテナの中で動くか（NVIDIA Container Toolkit があるか）で判定し、使えれば `compose.gpu.yml` を重ねて Ollama と ocr-local に GPU を割り当てる。
`--gpu off` で使わない、`--gpu on` で必ず使う（使えなければ止まる）。画面のフッターに推論の状態（GPU 使用中・CPU）が出る。

## オフライン導入（P2-12）

インターネットに出られる作業用マシン（リポジトリがある場所）でパッケージを作り、導入先へ運ぶ。

```bash
# 作業用マシン（deploy/ で）
./build-offline-package.sh                      # dist/secudoc-offline-<版>.tar
./build-offline-package.sh --gpu                # ローカル OCR も GPU で動かすパッケージ（-gpu 付きの名前）
./build-offline-package.sh --ocr-target tesseract

# 導入先（インターネット接続なし）
tar -xf secudoc-offline-0.3.0.tar
cd secudoc-offline-0.3.0
./install.sh --offline
```

パッケージの中身：すべてのイメージ（`images.tar`）、Ollama のモデル（`ollama-models.tar`）、導入に使うファイル、構成（`offline.env`）、
`SHA256SUMS`。`install.sh --offline` はチェックサムを確かめてから `docker load` し、モデルをボリュームに展開して `--pull never` で起動する
（足りないイメージをインターネットへ取りに行かない）。ソースコードは含まれない。
解析キューのワーカーは backend と同じプロセスで動くので、backend のレプリカやワーカー数は増やさない。
