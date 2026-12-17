"""PDF・画像をページごとの PIL 画像にする（PDF は pypdfium2 を使い、poppler は不要）。"""

import io
from typing import Iterator

import pypdfium2 as pdfium
from PIL import Image, ImageSequence

SUPPORTED_CONTENT_TYPES = frozenset({"application/pdf", "image/png", "image/jpeg", "image/tiff"})


class UnsupportedDocumentError(ValueError):
    """対応していない形式、または読み込めないファイル。"""


def iter_pages(data: bytes, content_type: str, dpi: int, max_pages: int) -> Iterator[Image.Image]:
    """ページ画像（RGB）を順に返す。max_pages を超えるページは読まない。"""
    if content_type not in SUPPORTED_CONTENT_TYPES:
        raise UnsupportedDocumentError(f"対応していない形式です: {content_type}")
    if content_type == "application/pdf":
        yield from _iter_pdf_pages(data, dpi, max_pages)
    else:
        yield from _iter_image_pages(data, max_pages)


def _iter_pdf_pages(data: bytes, dpi: int, max_pages: int) -> Iterator[Image.Image]:
    try:
        document = pdfium.PdfDocument(data)
    except pdfium.PdfiumError as exc:
        raise UnsupportedDocumentError("PDF を読み込めません。") from exc
    try:
        scale = dpi / 72
        for index in range(min(len(document), max_pages)):
            page = document[index]
            try:
                bitmap = page.render(scale=scale)
                yield bitmap.to_pil().convert("RGB")
            finally:
                page.close()
    finally:
        document.close()


def _iter_image_pages(data: bytes, max_pages: int) -> Iterator[Image.Image]:
    try:
        image = Image.open(io.BytesIO(data))
        image.load()
    except (OSError, Image.DecompressionBombError) as exc:
        raise UnsupportedDocumentError("画像を読み込めません。") from exc
    # TIFF は複数ページのことがある。
    for index, frame in enumerate(ImageSequence.Iterator(image)):
        if index >= max_pages:
            break
        yield frame.convert("RGB")
