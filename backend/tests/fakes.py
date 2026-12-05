"""テストで共有する偽 OCR・偽 SLM と固定データ。"""

from typing import Optional

from app.services.ocr_service import OcrEngine

OCR_TEXT = "市総第12号\n令和8年4月1日\n△△株式会社 代表取締役 様\n○○市長\n通知書"
GOOD_RAW = {
    "document_type": "通知書",
    "issue_date": "2026-04-01",
    "document_number": "市総第12号",
    "sender": "○○市長",
    "recipient": "△△株式会社 代表取締役",
}
PDF_BYTES = b"%PDF-1.7\n" + b"x" * 1024


class FakeOcr(OcrEngine):
    """固定テキストを返す、または例外を送出する偽 OCR。受け取った content_type を記録する。"""

    name = "fake"

    def __init__(self, text: str = OCR_TEXT, error: Optional[Exception] = None) -> None:
        self._text = text
        self._error = error
        self.content_types: list[str] = []

    async def extract_text(self, file_bytes: bytes, content_type: str) -> str:
        """固定テキストを返す。error が指定されていれば送出する。"""
        self.content_types.append(content_type)
        if self._error is not None:
            raise self._error
        return self._text


class FakeSlm:
    """固定のメタデータ辞書を返す偽 SLM。"""

    def __init__(self, result: dict) -> None:
        self._result = result

    async def extract_metadata(self, ocr_text: str) -> dict:
        """固定のメタデータ辞書を返す。"""
        return dict(self._result)
