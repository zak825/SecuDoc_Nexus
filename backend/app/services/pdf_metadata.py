"""承認した PDF のプロパティ（文書情報）にメタデータを書き込む（pypdf）。"""

import logging
import os
from pathlib import Path

from pypdf import PdfReader, PdfWriter

from app.schemas.document import DocumentMetadata

logger = logging.getLogger(__name__)


def build_pdf_properties(metadata: DocumentMetadata, document_id: str) -> dict[str, str]:
    """PDF の文書情報に書く項目。標準の項目（Title など）と独自の項目（/SecuDoc...）に入れる。"""
    values = {
        "/Title": f"{metadata.document_type or ''} {metadata.document_number or ''}".strip(),
        "/Author": metadata.sender or "",
        "/Subject": metadata.document_type or "",
        "/Keywords": "; ".join(
            part
            for part in (
                f"発行日 {metadata.issue_date}" if metadata.issue_date else "",
                f"文書番号 {metadata.document_number}" if metadata.document_number else "",
                f"宛先 {metadata.recipient}" if metadata.recipient else "",
            )
            if part
        ),
        "/SecuDocDocumentId": document_id,
        "/SecuDocDocumentType": metadata.document_type or "",
        "/SecuDocIssueDate": metadata.issue_date or "",
        "/SecuDocDocumentNumber": metadata.document_number or "",
        "/SecuDocSender": metadata.sender or "",
        "/SecuDocRecipient": metadata.recipient or "",
    }
    return {key: value for key, value in values.items() if value}


def write_pdf_metadata(path: Path, metadata: DocumentMetadata, document_id: str) -> None:
    """PDF にメタデータを書き込む（同期処理。to_thread から呼ぶ）。

    一時ファイルに書いて読み直せることを確かめてから置き換えるため、失敗しても元の PDF は壊れない。
    """
    temporary = path.with_name(f".{path.name}.metadata.tmp")
    try:
        reader = PdfReader(str(path))
        writer = PdfWriter(clone_from=reader)
        writer.add_metadata(build_pdf_properties(metadata, document_id))
        with temporary.open("wb") as stream:
            writer.write(stream)
        if len(PdfReader(str(temporary)).pages) != len(reader.pages):
            raise ValueError("書き込み後のページ数が一致しません。")
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)
