# 精度評価（P2-01）

架空の公文書25件（申請書・通知書・契約書・請求書・その他、和暦と西暦、スキャン風の画像を含む）で、
抽出5項目の正答率、要確認への振り分け、1件あたりの処理時間を測る。実在の公文書や個人情報は使っていない。

| ファイル | 内容 |
|---|---|
| `dataset.py` | 25件の文書の定義と正解。正解の差出人・宛先は ROADMAP P2-02 の「差出人・宛先の定義」に従う |
| `expected.json` | 正解（`dataset.py` から生成。手で編集しない） |
| `documents/` | 生成済みの文書（.pdf/.png/.jpg）と全文テキスト（.txt） |
| `generate_documents.py` | 文書と `expected.json` を作り直す（Pillow と日本語フォントが必要） |
| `run.py` | 評価を実行して CSV を出す |

先頭3件（`dummy_01_notice.pdf`・`dummy_02_invoice.pdf`・`dummy_03_contract.pdf`）は、P1-09 で使ったダミー文書と同じ内容・同じ当事者で作り直したもの。

## 実行（開発環境・backend/ で）

Docker Compose で導入した環境では、次の節「Compose 環境での実行」の手順を使う。

```bash
# OCR_ENGINE の OCR と Ollama を使って全件を評価する（.env の設定を使う）
python -m eval.run

# OCR を使わず、文書の全文テキストを SLM に渡す（SLM だけの精度と速度を見る）
python -m eval.run --ocr text

# モデルを比べる（ラベルは出力ファイル名に付く）
python -m eval.run --model llama3:8b-instruct-q4_K_M --label llama3

# 一部の文書だけ
python -m eval.run --only dummy_01_notice.pdf dummy_03_contract.pdf
```

結果は `eval/results/`（git には入れない）に出る。

- `<日時>_<ラベル>_details.csv`：1件ごとの正解・抽出値・正誤・ステータス・確信度・`ocr_sec`・`slm_sec`・`total_sec`
- `<日時>_<ラベル>_summary.csv`：実行条件と集計

集計のおもな指標：

| 指標 | 意味 |
|---|---|
| `accuracy_<項目>` | 項目ごとの正答率（空白と全角・半角の違いは無視。FAILED は不正解として数える） |
| `accuracy_all_fields` | 5項目すべてが正しかった文書の割合 |
| `review_rate` | 人の確認（NEEDS_REVIEW・FAILED）に回った割合 |
| `error_docs_sent_to_review` | 誤りを含む文書のうち、人の確認に回った割合（高いほど安全） |
| `correct_docs_sent_to_review` | 全項目が正しい文書のうち、人の確認に回った割合（低いほど手間が少ない） |
| `error_docs_below_threshold` | 誤りを含む文書のうち、確信度が閾値未満になった割合（P2-02 の完了条件） |
| `slm_retry_rate` | SLM に2回以上問い合わせた（リトライした）文書の割合 |
| `ocr_sec_*`・`slm_sec_*`・`total_sec_*` | 1件あたりの処理時間（平均・中央値・最大） |

詳細 CSV の `suspicious_fields` は、自動判定（`field_checks`）で疑いがあった項目。

## Compose 環境での実行

`eval/` は backend のイメージに含まれず、Ollama と ocr-local はホストに公開していない。ポートは公開せず、
`eval/` を一時的にマウントした backend のコンテナを Compose のネットワークの中で動かす。
OCR・モデルなどの設定は、稼働中の backend と同じ `deploy/.env` の値になる。

前提：`install.sh` が完了し、`docker compose ps` で ollama と ocr-local が healthy になっていること。

```bash
cd deploy
# 結果の置き場所（コンテナは root 以外の利用者で書き込むため、書き込みを許可する。git には入れない）
mkdir -p eval-results && chmod 777 eval-results

run_eval() {
  docker compose run --rm --no-deps -e TZ=JST-9 \
    -v "$PWD/../backend/eval:/app/eval:ro" -v "$PWD/eval-results:/results" \
    backend python -m eval.run --output-dir /results "$@"
}

# まず1件だけ動かして、CSV が出ることを確かめる
run_eval --only dummy_01_notice.pdf --label smoke
ls eval-results/
# 全件
run_eval --label qwen-rules-schema
```

- `run_eval` は `deploy/` で、定義したシェルの中だけで使える。`$PWD` を使うので、別の場所に移動すると動かない。
- 1件目の `slm_sec` にはモデルの読み込み時間が含まれる。CPU と GPU を比べるときは、先に上の1件の評価でモデルを読み込ませておく。
- 計測中は画面から文書を登録しない（Ollama と ocr-local を取り合い、時間が長く出る）。
- 全件の評価は CPU 構成で1条件に30分前後かかる。SSH が切れても続くよう、`tmux` の中で実行する。
- Windows の Git Bash で実行するときは、コンテナ内のパスが書き換えられないよう、先に `export MSYS_NO_PATHCONV=1` を実行する。

## P2-02 の比較の実行例（Azure VM で）

Compose 環境では、`python -m eval.run` を上の `run_eval` に読み替える。
2026-12-21 の計測結果は `docs/eval-results.md`。当時の既定モデルは llama3 で、計測後に Qwen へ変更した。
同じ条件で計測し直せるよう、下の例ではモデルを明示する。
既定でないモデルは、`.env` の `OLLAMA_MODEL` を変えて `install.sh` を再実行し、先に取得しておく。
取得後は `OLLAMA_MODEL` を元に戻してもう一度 `install.sh` を実行する（戻し忘れると、アプリもそのモデルで動く）。

```bash
LLAMA=llama3:8b-instruct-q4_K_M
# 基準（rules：正規表現＋SLM 3項目、structured outputs、冒頭600＋末尾300文字）
python -m eval.run --model $LLAMA --label llama3-rules-schema
# structured outputs と JSON モードのリトライ率を比べる
python -m eval.run --model $LLAMA --output-format json --label llama3-rules-json
# 5項目すべてを SLM に出させる方式と比べる（精度・slm_sec）
python -m eval.run --model $LLAMA --fields-mode full --label llama3-full-schema
# モデルを比べる（現在の既定）
python -m eval.run --model qwen2.5:7b-instruct-q4_K_M --label qwen-rules-schema
# トリミングの文字数を変えて精度が落ちないか確かめる
python -m eval.run --model $LLAMA --head-chars 400 --tail-chars 200 --label llama3-400-200
```

OCR の費用をかけずに SLM 部分だけを何度も比べるときは `--ocr text` を付ける。

プレゼンや ROADMAP に載せる数値は、実行条件（モデル・OCR・CPU/GPU）と一緒に `docs/` に転記する。

## 文書を作り直す

```bash
pip install -r requirements-dev.txt
python -m eval.generate_documents            # フォントは自動で探す
python -m eval.generate_documents --font-mincho /path/to/NotoSerifCJK-Regular.ttc --font-gothic /path/to/NotoSansCJK-Regular.ttc
```

Ubuntu では `sudo apt install fonts-noto-cjk` で日本語フォントが入る。
`dataset.py` を変えたら作り直し、`pytest tests/test_eval.py` で正解と文書が食い違っていないことを確認する。
