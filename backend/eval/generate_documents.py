"""架空の公文書セットを画像・PDF に描画し、正解（expected.json）と全文テキストを書き出す。

使い方（backend/ で実行）:
    python -m eval.generate_documents [--font-mincho PATH] [--font-gothic PATH] [--output-dir DIR]

- 出力先は既定で `eval/documents/`。文書ごとに本体（.pdf/.png/.jpg）と全文テキスト（.txt）を作る。
- `eval/expected.json` に正解を書き出す。
- スキャン風の加工（傾き・ぼかし・ノイズ）は文書ごとに固定の乱数で行うため、同じフォントなら毎回同じ結果になる。
- 日本語フォントが必要（Ubuntu: fonts-noto-cjk、Windows: 游明朝・MS 明朝など）。Pillow は開発用依存。
"""

import argparse
import json
import logging
import random
from pathlib import Path
from typing import Optional

from PIL import Image, ImageDraw, ImageFilter, ImageFont

from eval.dataset import DOCUMENTS, DocSpec, Line, build_expected

logger = logging.getLogger(__name__)

EVAL_DIR = Path(__file__).resolve().parent
DEFAULT_OUTPUT_DIR = EVAL_DIR / "documents"
EXPECTED_PATH = EVAL_DIR / "expected.json"

# A4 縦・150dpi 相当。
PAGE_WIDTH = 1240
PAGE_HEIGHT = 1754
MARGIN_X = 130
MARGIN_TOP = 140
FONT_SIZES = {"title": 40, "body": 25, "small": 20}
LINE_SPACING = 1.55
JPEG_QUALITY = 80
PDF_RESOLUTION = 150.0

# フォントの候補（先に見つかったものを使う）。
FONT_CANDIDATES: dict[str, tuple[str, ...]] = {
    "mincho": (
        "/usr/share/fonts/opentype/noto/NotoSerifCJK-Regular.ttc",
        "/usr/share/fonts/noto-cjk/NotoSerifCJK-Regular.ttc",
        "/usr/share/fonts/truetype/fonts-japanese-mincho.ttf",
        "C:/Windows/Fonts/BIZ-UDMinchoM.ttc",
        "C:/Windows/Fonts/msmincho.ttc",
        "C:/Windows/Fonts/yumin.ttf",
    ),
    "gothic": (
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/noto-cjk/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/truetype/fonts-japanese-gothic.ttf",
        "C:/Windows/Fonts/BIZ-UDGothicR.ttc",
        "C:/Windows/Fonts/msgothic.ttc",
        "C:/Windows/Fonts/meiryo.ttc",
    ),
}


class FontNotFoundError(RuntimeError):
    """日本語フォントが見つからない。"""


def find_font(style: str, override: Optional[str]) -> Path:
    """指定のフォント、または候補の中で最初に見つかったフォントのパスを返す。"""
    if override:
        path = Path(override)
        if not path.is_file():
            raise FontNotFoundError(f"フォントが見つかりません: {path}")
        return path
    for candidate in FONT_CANDIDATES[style]:
        path = Path(candidate)
        if path.is_file():
            return path
    raise FontNotFoundError(
        f"{style} 用の日本語フォントが見つかりません。--font-{style} で指定してください。"
    )


def wrap_text(text: str, font: ImageFont.FreeTypeFont, max_width: int) -> list[str]:
    """1文字ずつ幅を測り、max_width を超える手前で折り返す（日本語は単語区切りがないため）。"""
    if not text:
        return [""]
    lines: list[str] = []
    current = ""
    for char in text:
        candidate = current + char
        if current and font.getlength(candidate) > max_width:
            lines.append(current)
            current = char
        else:
            current = candidate
    lines.append(current)
    return lines


def render_page(spec: DocSpec, font_path: Path) -> Image.Image:
    """文書を白地の A4 画像（グレースケール）に描画する。"""
    image = Image.new("L", (PAGE_WIDTH, PAGE_HEIGHT), color=255)
    draw = ImageDraw.Draw(image)
    fonts = {size: ImageFont.truetype(str(font_path), px) for size, px in FONT_SIZES.items()}
    max_width = PAGE_WIDTH - MARGIN_X * 2

    y = MARGIN_TOP
    for line in spec.lines:
        font = fonts[line.size]
        line_height = int(FONT_SIZES[line.size] * LINE_SPACING)
        for segment in wrap_text(line.text, font, max_width):
            x = _aligned_x(line, segment, font, max_width)
            draw.text((x, y), segment, font=font, fill=20)
            y += line_height
    if y > PAGE_HEIGHT - 60:
        logger.warning("文書 %s が1ページに収まっていません（y=%d）。", spec.doc_id, y)
    return image


def _aligned_x(line: Line, segment: str, font: ImageFont.FreeTypeFont, max_width: int) -> int:
    """行の寄せ方に応じた描画開始位置を返す。"""
    width = int(font.getlength(segment))
    if line.align == "right":
        return MARGIN_X + max_width - width
    if line.align == "center":
        return MARGIN_X + (max_width - width) // 2
    return MARGIN_X


def apply_scan_effect(image: Image.Image, seed: str) -> Image.Image:
    """スキャン風に加工する（わずかな傾き・ぼかし・紙の地色・ノイズ）。seed ごとに同じ結果になる。"""
    rng = random.Random(seed)
    angle = rng.uniform(-1.2, 1.2)
    rotated = image.rotate(angle, resample=Image.Resampling.BICUBIC, expand=False, fillcolor=255)
    blurred = rotated.filter(ImageFilter.GaussianBlur(radius=0.7))
    paper = Image.new("L", blurred.size, color=rng.randint(232, 244))
    # 白い部分を紙の地色に寄せる（文字の黒はそのまま）。
    darkened = Image.composite(blurred, paper, blurred.point(lambda v: 255 if v < 200 else 0))
    # ノイズも同じ乱数から作り、再生成しても同じ画像になるようにする。
    width, height = blurred.size
    noise = Image.frombytes("L", (width, height), rng.randbytes(width * height))
    return Image.blend(darkened, noise, 0.05)


def save_document(image: Image.Image, path: Path) -> None:
    """拡張子に応じて PDF・PNG・JPEG で保存する。"""
    suffix = path.suffix.lower()
    if suffix == ".pdf":
        image.convert("L").save(path, "PDF", resolution=PDF_RESOLUTION, quality=JPEG_QUALITY)
    elif suffix == ".png":
        image.save(path, "PNG", optimize=True)
    elif suffix in {".jpg", ".jpeg"}:
        image.save(path, "JPEG", quality=JPEG_QUALITY, optimize=True)
    else:
        raise ValueError(f"対応していない拡張子です: {suffix}")


def generate(output_dir: Path, expected_path: Path, font_overrides: dict[str, Optional[str]]) -> int:
    """全文書を描画して保存し、expected.json を書き出す。作成した件数を返す。"""
    output_dir.mkdir(parents=True, exist_ok=True)
    fonts = {style: find_font(style, font_overrides.get(style)) for style in FONT_CANDIDATES}
    for style, path in fonts.items():
        logger.info("フォント（%s）: %s", style, path)

    for spec in DOCUMENTS:
        image = render_page(spec, fonts[spec.font])
        if spec.scan:
            image = apply_scan_effect(image, seed=f"secudoc-eval-{spec.doc_id}")
        target = output_dir / spec.filename
        save_document(image, target)
        target.with_suffix(".txt").write_text(spec.plain_text() + "\n", encoding="utf-8")
        logger.info("作成: %s（%d KB）", target.name, target.stat().st_size // 1024)

    expected_path.write_text(
        json.dumps(build_expected(), ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    logger.info("正解データを書き出しました: %s", expected_path)
    return len(DOCUMENTS)


def main(argv: Optional[list[str]] = None) -> int:
    """コマンドラインから文書セットを作る。"""
    parser = argparse.ArgumentParser(description="精度評価用の架空の公文書セットを作る。")
    parser.add_argument("--font-mincho", help="明朝体のフォントファイル（.ttf/.ttc/.otf）")
    parser.add_argument("--font-gothic", help="ゴシック体のフォントファイル（.ttf/.ttc/.otf）")
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_OUTPUT_DIR)
    parser.add_argument("--expected", type=Path, default=EXPECTED_PATH)
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(message)s")
    try:
        count = generate(
            args.output_dir,
            args.expected,
            {"mincho": args.font_mincho, "gothic": args.font_gothic},
        )
    except FontNotFoundError as exc:
        logger.error("%s", exc)
        return 1
    logger.info("%d 件の文書を作成しました。", count)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
