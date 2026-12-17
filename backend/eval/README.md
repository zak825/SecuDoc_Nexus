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

## 実行（backend/ で）

```bash
# OCR_ENGINE の OCR と Ollama を使って全件を評価する（.env の設定を使う）
python -m eval.run

# OCR を使わず、文書の全文テキストを SLM に渡す（SLM だけの精度と速度を見る）
python -m eval.run --ocr text

# モデルを比べる（ラベルは出力ファイル名に付く）
python -m eval.run --model qwen2.5:7b-instruct-q4_K_M --label qwen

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

## P2-02 の比較の実行例（Azure VM で）

```bash
# 既定（rules：正規表現＋SLM 3項目、structured outputs、冒頭600＋末尾300文字）
python -m eval.run --label llama3-rules-schema
# structured outputs と JSON モードのリトライ率を比べる
python -m eval.run --output-format json --label llama3-rules-json
# 5項目すべてを SLM に出させる方式と比べる（精度・slm_sec）
python -m eval.run --fields-mode full --label llama3-full-schema
# モデルを比べる（同程度ならライセンス面で Qwen を選ぶ）
python -m eval.run --model qwen2.5:7b-instruct-q4_K_M --label qwen-rules-schema
# トリミングの文字数を変えて精度が落ちないか確かめる
python -m eval.run --head-chars 400 --tail-chars 200 --label llama3-400-200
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
