"""イメージのビルド時にモデルの重みを用意して、イメージに含める（実行時はネットワークに出ない）。

使い方（Dockerfile から）:
    python -m app.prefetch            # 重みを OCR_LOCAL_MODEL_DIR に保存する（ここだけネットワークを使う）
    python -m app.prefetch --verify   # 保存した重みだけで動くことを確かめる（HF_HUB_OFFLINE=1 で実行する）
"""

import argparse
import logging
from pathlib import Path

import yaml
from PIL import Image

from app.config import settings
from app.engines import MODULE_CONFIG_NAME, YOMITOKU_MODULES, create_backend

logger = logging.getLogger(__name__)


def save_yomitoku_models(model_dir: Path, device: str) -> None:
    """YomiToku が使う各モジュールの重みを model_dir/<モジュール>/ に保存し、参照先を書き換える設定を作る。"""
    from huggingface_hub import snapshot_download
    from yomitoku import DocumentAnalyzer

    analyzer = DocumentAnalyzer(visualize=False, device=device)
    modules = {
        "text_detector": analyzer.text_detector,
        "text_recognizer": analyzer.text_recognizer,
        "layout_parser": analyzer.layout.layout_parser,
        "table_structure_recognizer": analyzer.layout.table_structure_recognizer,
    }
    if set(modules) != set(YOMITOKU_MODULES):
        raise RuntimeError("YomiToku のモジュール構成が想定と違います。")
    for name, module in modules.items():
        repo = str(module._cfg.hf_hub_repo)
        target = model_dir / name
        snapshot_download(repo_id=repo, local_dir=target)
        (target / MODULE_CONFIG_NAME).write_text(
            yaml.safe_dump({"hf_hub_repo": str(target)}), encoding="utf-8"
        )
        logger.info("保存しました: %s → %s", repo, target)


def verify() -> None:
    """エンジンを作り、白紙の画像を読ませて動くことを確かめる。"""
    backend = create_backend(
        settings.ENGINE, settings.DEVICE, settings.TESSERACT_LANG, settings.READING_ORDER, settings.MODEL_DIR or None
    )
    backend.recognize(Image.new("RGB", (640, 480), color="white"))
    logger.info("動作を確認しました: engine=%s model_dir=%s", backend.name, settings.MODEL_DIR or "（Hub）")


def main() -> None:
    parser = argparse.ArgumentParser(description="ローカル OCR のモデルを用意する。")
    parser.add_argument("--verify", action="store_true", help="保存済みのモデルで動くことだけを確かめる")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO)

    if not args.verify and settings.ENGINE == "yomitoku":
        if not settings.MODEL_DIR:
            raise SystemExit("OCR_LOCAL_MODEL_DIR を指定してください。")
        save_yomitoku_models(Path(settings.MODEL_DIR), settings.DEVICE)
    verify()


if __name__ == "__main__":
    main()
