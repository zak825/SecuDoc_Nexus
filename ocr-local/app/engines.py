"""OCR エンジンの実装（YomiToku・Tesseract）。どちらも必要になってから import する。"""

import logging
from pathlib import Path
from typing import Any, Optional, Protocol

import numpy as np
from PIL import Image

logger = logging.getLogger(__name__)


class OcrBackend(Protocol):
    """1ページの画像から、読み順に並べたテキストを返す。"""

    name: str

    def recognize(self, image: Image.Image) -> str: ...


# 同じ行とみなす縦位置の幅（ピクセル。200dpi で約 3mm）。
LINE_BUCKET_PX = 25


def _yomitoku_order_key(item: Any) -> tuple[int, float, float]:
    """YomiToku が付けた読み順（order。段組みを左の列から順に読む）で並べるキー。"""
    order = getattr(item, "order", None)
    box = getattr(item, "box", None) or [0, 0, 0, 0]
    return (order if isinstance(order, int) else 10**6, float(box[1]), float(box[0]))


def _top_to_bottom_key(item: Any) -> tuple[int, float]:
    """上から下、同じ行は左から右に並べるキー。

    公文書は1段組みで、文書番号・日付・差出人を右寄せで冒頭に書くことが多い。YomiToku の読み順は
    左の列を読み終えてから右の列に移るため、右寄せの冒頭の行が末尾に回ってしまう（P2-09 で確認）。
    """
    box = getattr(item, "box", None) or [0, 0, 0, 0]
    return (int(float(box[1]) // LINE_BUCKET_PX), float(box[0]))


# DocumentAnalyzer が使うモジュール（configs のキーの場所）。重みは model_dir/<名前>/ に置く。
YOMITOKU_MODULES: dict[str, tuple[str, str]] = {
    "text_detector": ("ocr", "text_detector"),
    "text_recognizer": ("ocr", "text_recognizer"),
    "layout_parser": ("layout_analyzer", "layout_parser"),
    "table_structure_recognizer": ("layout_analyzer", "table_structure_recognizer"),
}
# 各モジュールの設定の上書き（hf_hub_repo をローカルのディレクトリにする）のファイル名。
MODULE_CONFIG_NAME = "module-config.yaml"


def yomitoku_local_configs(model_dir: Optional[str]) -> dict[str, Any]:
    """ローカルに置いた重みを使う DocumentAnalyzer の configs を作る。置いていなければ空（Hub から取得）。

    huggingface_hub 2.x は HF_HUB_OFFLINE=1 のとき、Hub に無い config.json を探して失敗する（P2-09 で確認）。
    そのため実行時は Hub のキャッシュではなく、ビルド時に保存したディレクトリを直接読ませる。
    """
    if not model_dir:
        return {}
    configs: dict[str, Any] = {}
    for module, (group, key) in YOMITOKU_MODULES.items():
        path_cfg = Path(model_dir) / module / MODULE_CONFIG_NAME
        if not path_cfg.is_file():
            raise FileNotFoundError(f"YomiToku のモデルが見つかりません: {path_cfg}（python -m app.prefetch で用意する）")
        configs.setdefault(group, {})[key] = {"path_cfg": str(path_cfg)}
    return configs


class YomitokuBackend:
    """YomiToku の DocumentAnalyzer（レイアウト解析つき）で、段落と表のテキストを読み順に取り出す。

    モデルの重みはイメージのビルド時に model_dir に保存しておき、実行時にはネットワークへ出ない。
    """

    name = "yomitoku"

    def __init__(self, device: str, reading_order: str = "top_to_bottom", model_dir: Optional[str] = None) -> None:
        from yomitoku import DocumentAnalyzer  # 重いので使うときだけ読み込む

        self._analyzer = DocumentAnalyzer(
            configs=yomitoku_local_configs(model_dir), visualize=False, device=device
        )
        self._order_key = _yomitoku_order_key if reading_order == "yomitoku" else _top_to_bottom_key

    def recognize(self, image: Image.Image) -> str:
        # YomiToku は OpenCV と同じ BGR の配列を受け取る。
        array = np.asarray(image.convert("RGB"))[:, :, ::-1].copy()
        results, _, _ = self._analyzer(array)
        blocks: list[Any] = list(getattr(results, "paragraphs", []) or [])
        blocks += list(getattr(results, "tables", []) or [])
        lines: list[str] = []
        for block in sorted(blocks, key=self._order_key):
            cells = getattr(block, "cells", None)
            if cells:
                for cell in sorted(cells, key=lambda c: (getattr(c, "row", 0), getattr(c, "col", 0))):
                    content = (getattr(cell, "contents", "") or "").strip()
                    if content:
                        lines.append(content)
                continue
            content = (getattr(block, "contents", "") or "").strip()
            if content:
                lines.append(content)
        return "\n".join(lines)


class TesseractBackend:
    """Tesseract（jpn）。軽量だが YomiToku より精度は低い。製品化しやすいライセンス（Apache 2.0）。"""

    name = "tesseract"

    def __init__(self, lang: str) -> None:
        import pytesseract  # 使うときだけ読み込む

        self._pytesseract = pytesseract
        self._lang = lang

    def recognize(self, image: Image.Image) -> str:
        text: str = self._pytesseract.image_to_string(image, lang=self._lang, config="--psm 3")
        # 日本語の文字の間に入る余計な空白を詰める。
        return "\n".join(" ".join(line.split()) for line in text.splitlines() if line.strip())


def create_backend(
    engine: str,
    device: str,
    tesseract_lang: str,
    reading_order: str = "top_to_bottom",
    model_dir: Optional[str] = None,
) -> OcrBackend:
    """設定に応じたエンジンを作る。"""
    if engine == "yomitoku":
        return YomitokuBackend(device=device, reading_order=reading_order, model_dir=model_dir)
    if engine == "tesseract":
        return TesseractBackend(lang=tesseract_lang)
    raise ValueError(f"不明な OCR エンジンです: {engine}")
