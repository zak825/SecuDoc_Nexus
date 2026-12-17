# ローカル OCR サービス（ocr-local）

オンプレ構成で使う OCR。YomiToku（既定）または Tesseract を包んだ小さな FastAPI で、Docker Compose では
インターネットに出られない `internal` ネットワークに置き、バックエンド（`OCR_ENGINE=local`）だけが呼ぶ。

| エンドポイント | 内容 |
|---|---|
| `POST /ocr`（multipart の `file`） | PDF・PNG・JPEG・TIFF を受け取り、`{"text", "pages", "engine", "elapsed_sec"}` を返す |
| `GET /health` | モデルを読み込み終えたら `{"status": "ok"}` |

- PDF は pypdfium2 で画像にする（poppler は不要）。解像度は `OCR_LOCAL_PDF_DPI`（既定 200）、最大ページ数は `OCR_LOCAL_MAX_PAGES`（既定 20）。
- メモリを使い切らないよう、OCR は1件ずつ処理する。文書の内容はログに出さない。
- モデルの重みはイメージのビルド時に `/opt/models/yomitoku` に保存し、`HF_HUB_OFFLINE=1` で動くことをビルド中に確かめる。実行時はネットワークに出ない。
- YomiToku の読み順は段組みを左の列から読むため、右寄せで冒頭に書く文書番号・日付が末尾に回る。公文書向けに上から下へ並べ直す（`OCR_LOCAL_READING_ORDER=top_to_bottom`、既定）。

## エンジンの選び方とライセンス

| ビルド対象 | エンジン | ライセンス | 向いている場面 |
|---|---|---|---|
| `yomitoku`（既定） | YomiToku 0.16 | **CC BY-NC-SA 4.0（非商用）** | ポートフォリオ・展示デモ。日本語の公文書で精度が高い |
| `tesseract` | Tesseract（jpn） | Apache 2.0 | 製品化を考える場合・メモリが少ない環境 |

YomiToku は非商用ライセンスのため、商用で提供する場合は開発元との契約か Tesseract 構成が必要。

```bash
docker build --target yomitoku  -t secudoc/ocr-local:yomitoku  .
docker build --target tesseract -t secudoc/ocr-local:tesseract .
# GPU（CUDA 版 PyTorch）でビルドする場合
docker build --target yomitoku --build-arg TORCH_INDEX_URL=https://download.pytorch.org/whl/cu124 -t secudoc/ocr-local:yomitoku-gpu .
```

## 性能の実測（P2-09 で記録する値）

```bash
docker compose --profile local-ocr up -d ocr-local
docker stats $(docker compose ps -q ocr-local)   # 別ターミナルでメモリ使用量を見る
docker compose logs -f ocr-local        # 「ページ n を読み取りました: ... sec=.. max_rss_mb=..」が1ページごとの時間と最大メモリ
cd backend && OCR_ENGINE=local OCR_LOCAL_URL=http://<ocr-local の URL> python -m eval.run --label local-ocr   # 評価セットで ocr_sec を測る
```

Ollama と同時に動かして 16GB に収まらない場合は、ローカル OCR 構成の推奨メモリを 32GB として動作要件に書く。

## 開発

```bash
python -m venv .venv && .venv/bin/pip install -r requirements-dev.txt   # Windows は .venv\Scripts\pip
.venv/bin/python -m pytest        # 実際のモデルは使わず、偽のエンジンで確かめる
```
