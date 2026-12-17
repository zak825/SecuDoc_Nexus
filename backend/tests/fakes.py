"""テストで共有する偽 OCR・偽 SLM と固定データ。"""

import io
import uuid
from dataclasses import dataclass
from typing import Optional

from pypdf import PdfWriter

from app.schemas.document import DocumentMetadata, DocumentStatus
from app.services.ocr_service import OcrEngine
from app.services.pipeline_service import DocumentPipelineService, save_to_quarantine
from app.services.slm_service import SlmExtraction

OCR_TEXT = "市総第12号\n令和8年4月1日\n△△株式会社 代表取締役 様\n○○市長\n通知書"
GOOD_RAW = {
    "document_type": "通知書",
    "issue_date": "2026-04-01",
    "document_number": "市総第12号",
    # 差出人・宛先は P2-02 の定義（組織名と部署名まで。役職・人名・敬称は含めない）に合わせた値。
    "sender": "○○市",
    "recipient": "△△株式会社",
}


def make_pdf(pages: int = 1, password: Optional[str] = None) -> bytes:
    """pypdf で白紙ページの PDF を作る。password を渡すと暗号化する。"""
    writer = PdfWriter()
    for _ in range(pages):
        writer.add_blank_page(width=595, height=842)
    if password is not None:
        writer.encrypt(password)
    buffer = io.BytesIO()
    writer.write(buffer)
    return buffer.getvalue()


PDF_BYTES = make_pdf()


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

    async def extract(self, ocr_text: str) -> SlmExtraction:
        """extract_metadata の結果を、問い合わせ1回分の抽出結果として返す。"""
        return SlmExtraction(fields=await self.extract_metadata(ocr_text), attempts=1)


@dataclass
class Processed:
    """process() の結果（アップロード時の保存 → 解析 をまとめたもの）。"""

    document_id: str
    destination_path: str
    status: DocumentStatus
    metadata: Optional[DocumentMetadata]
    error_message: Optional[str]


async def process(
    pipeline: DocumentPipelineService,
    file_bytes: bytes,
    filename: str,
    content_type: str,
) -> Processed:
    """アップロード API と同じく、隔離領域に保存してから解析する。"""
    document_id = str(uuid.uuid4())
    path = await save_to_quarantine(file_bytes, filename, document_id)
    result = await pipeline.analyze_document(file_bytes, content_type, document_id)
    return Processed(document_id, path, result.status, result.metadata, result.error_message)
