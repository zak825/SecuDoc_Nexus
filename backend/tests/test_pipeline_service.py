"""DocumentPipelineService の隔離保存・標準リネーム・承認時移動のテスト。"""

import asyncio
from pathlib import Path
from typing import Optional

import pytest

from app.core.config import settings
from app.schemas.document import DocumentMetadata, DocumentStatus
from app.services import pipeline_service
from app.services.pipeline_service import (
    ApprovalValidationError,
    DocumentPipelineService,
    FileMoveError,
    UnsafePathError,
    build_approved_path,
    build_quarantine_path,
    build_standardized_filename,
    sanitize_path_segment,
)
from app.services.validation_service import ValidationService

OCR_TEXT = "市総第12号\n令和8年4月1日\n△△株式会社 代表取締役 様\n○○市長\n通知書"
GOOD_RAW = {
    "document_type": "通知書",
    "issue_date": "2026-04-01",
    "document_number": "市総第12号",
    "sender": "○○市長",
    "recipient": "△△株式会社 代表取締役",
}
FILE_BYTES = b"%PDF-1.7\n" + b"x" * 1024


class FakeOcr:
    """固定テキストを返す、または例外を送出する偽 OCR。"""

    def __init__(self, text: str = OCR_TEXT, error: Optional[Exception] = None) -> None:
        self._text = text
        self._error = error

    async def analyze_document(self, file_bytes: bytes) -> str:
        """固定テキストを返す。error が指定されていれば送出する。"""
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


@pytest.fixture(autouse=True)
def storage(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """保存ルートを一時ディレクトリに差し替える。"""
    root = tmp_path / "storage"
    root.mkdir()
    monkeypatch.setattr(settings, "STORAGE_BASE_DIR", str(root))
    return root.resolve()


def make_pipeline(raw: dict, ocr: Optional[FakeOcr] = None) -> DocumentPipelineService:
    """偽 OCR・偽 SLM・実検証サービスでパイプラインを組み立てる。"""
    return DocumentPipelineService(
        ocr_service=ocr or FakeOcr(),
        slm_service=FakeSlm(raw),
        validation_service=ValidationService(confidence_threshold=0.85),
    )


def approved_metadata(**overrides: Optional[str]) -> DocumentMetadata:
    """承認用メタデータを作る。"""
    values = {**GOOD_RAW, **overrides}
    return DocumentMetadata(**values, confidence_score=0.9, needs_review=False)


# --- 保存先・ファイル名の組み立て ---


def test_sanitize_path_segment_removes_traversal_and_unsafe_chars() -> None:
    assert sanitize_path_segment("../../etc", "x") == "_.._etc"
    assert sanitize_path_segment("..", "fallback") == "fallback"
    assert sanitize_path_segment('a/b\\c:d*e?f"g<h>i|j', "x") == "a_b_c_d_e_f_g_h_i_j"
    assert sanitize_path_segment(None, "fallback") == "fallback"


def test_standardized_filename_follows_rule() -> None:
    name = build_standardized_filename(approved_metadata(), "スキャン.PDF")
    assert name == "2026-04-01_○○市長_通知書_市総第12号.pdf"


def test_standardized_filename_fills_unknown_for_missing_values() -> None:
    metadata = approved_metadata(sender=None, document_number=None)
    assert build_standardized_filename(metadata, "a.pdf") == "2026-04-01_不明_通知書_不明.pdf"


def test_quarantine_path_uses_status_directory_and_id_prefix(storage: Path) -> None:
    document_id = "12345678-aaaa-bbbb-cccc-dddddddddddd"
    path = build_quarantine_path(DocumentStatus.AWAITING_APPROVAL, "../secret.pdf", document_id)
    assert path == storage / "AWAITING_APPROVAL" / "12345678_secret.pdf"

    path = build_quarantine_path(DocumentStatus.NEEDS_REVIEW, "a.pdf", document_id)
    assert path == storage / "NEEDS_REVIEW" / "12345678_a.pdf"


def test_quarantine_path_rejects_non_quarantine_status() -> None:
    with pytest.raises(ValueError):
        build_quarantine_path(DocumentStatus.APPROVED, "a.pdf", "12345678")


def test_approved_path_sanitizes_document_type(storage: Path) -> None:
    path = build_approved_path(approved_metadata(document_type="../../外部"), "a.pdf")
    assert path.parent == storage / "APPROVED" / "_.._外部"
    assert path.is_relative_to(storage)


def test_ensure_within_storage_rejects_outside_path(storage: Path) -> None:
    with pytest.raises(UnsafePathError):
        pipeline_service.ensure_within_storage(storage / ".." / "outside.pdf")


# --- process_document ---


def test_high_confidence_is_awaiting_approval_and_quarantined(storage: Path) -> None:
    response = asyncio.run(make_pipeline(GOOD_RAW).process_document(FILE_BYTES, "scan.pdf"))

    assert response.status == DocumentStatus.AWAITING_APPROVAL
    saved = Path(response.destination_path)
    assert saved.parent == storage / "AWAITING_APPROVAL"
    assert saved.name == f"{response.document_id[:8]}_scan.pdf"
    assert saved.read_bytes() == FILE_BYTES
    # 承認前に APPROVED 配下へ置かれていないこと。
    assert not (storage / "APPROVED").exists()


def test_low_confidence_is_needs_review(storage: Path) -> None:
    raw = {**GOOD_RAW, "issue_date": None}
    response = asyncio.run(make_pipeline(raw).process_document(FILE_BYTES, "scan.pdf"))

    assert response.status == DocumentStatus.NEEDS_REVIEW
    assert Path(response.destination_path).parent == storage / "NEEDS_REVIEW"


def test_empty_slm_result_is_needs_review_with_message(storage: Path) -> None:
    response = asyncio.run(make_pipeline({}).process_document(FILE_BYTES, "scan.pdf"))

    assert response.status == DocumentStatus.NEEDS_REVIEW
    assert response.error_message is not None
    assert Path(response.destination_path).is_file()


def test_ocr_failure_returns_failed_without_saving(storage: Path) -> None:
    pipeline = make_pipeline(GOOD_RAW, ocr=FakeOcr(error=RuntimeError("down")))
    response = asyncio.run(pipeline.process_document(FILE_BYTES, "scan.pdf"))

    assert response.status == DocumentStatus.FAILED
    assert response.destination_path is None
    assert list(storage.iterdir()) == []


def test_traversal_in_upload_filename_stays_in_storage(storage: Path) -> None:
    response = asyncio.run(
        make_pipeline(GOOD_RAW).process_document(FILE_BYTES, "../../evil.pdf")
    )
    assert Path(response.destination_path).is_relative_to(storage)


# --- approve_and_move_document ---


def _process(storage: Path) -> tuple[DocumentPipelineService, str, Path]:
    pipeline = make_pipeline(GOOD_RAW)
    response = asyncio.run(pipeline.process_document(FILE_BYTES, "scan.pdf"))
    return pipeline, response.document_id, Path(response.destination_path)


def test_approve_moves_file_to_approved_with_standard_name(storage: Path) -> None:
    pipeline, document_id, source = _process(storage)

    new_path = asyncio.run(
        pipeline.approve_and_move_document(
            document_id, "scan.pdf", source.as_posix(), approved_metadata()
        )
    )

    expected = storage / "APPROVED" / "通知書" / "2026-04-01_○○市長_通知書_市総第12号.pdf"
    assert Path(new_path) == expected
    assert expected.read_bytes() == FILE_BYTES
    assert not source.exists()


def test_approve_does_not_overwrite_existing_file(storage: Path) -> None:
    existing = storage / "APPROVED" / "通知書" / "2026-04-01_○○市長_通知書_市総第12号.pdf"
    existing.parent.mkdir(parents=True)
    existing.write_bytes(b"old")
    pipeline, document_id, source = _process(storage)

    new_path = asyncio.run(
        pipeline.approve_and_move_document(
            document_id, "scan.pdf", source.as_posix(), approved_metadata()
        )
    )

    assert Path(new_path).name == "2026-04-01_○○市長_通知書_市総第12号_1.pdf"
    assert existing.read_bytes() == b"old"


def test_approve_requires_type_and_date(storage: Path) -> None:
    pipeline, document_id, source = _process(storage)
    metadata = DocumentMetadata(**{**GOOD_RAW, "issue_date": None}, confidence_score=0.5, needs_review=True)

    with pytest.raises(ApprovalValidationError):
        asyncio.run(
            pipeline.approve_and_move_document(document_id, "scan.pdf", source.as_posix(), metadata)
        )
    assert source.is_file()


def test_approve_missing_source_raises_file_not_found(storage: Path) -> None:
    pipeline = make_pipeline(GOOD_RAW)
    missing = storage / "AWAITING_APPROVAL" / "nothing.pdf"
    with pytest.raises(FileNotFoundError):
        asyncio.run(
            pipeline.approve_and_move_document("id", "a.pdf", missing.as_posix(), approved_metadata())
        )


def test_approve_rejects_source_outside_storage(storage: Path, tmp_path: Path) -> None:
    outside = tmp_path / "outside.pdf"
    outside.write_bytes(FILE_BYTES)
    pipeline = make_pipeline(GOOD_RAW)

    with pytest.raises(UnsafePathError):
        asyncio.run(
            pipeline.approve_and_move_document("id", "a.pdf", outside.as_posix(), approved_metadata())
        )
    assert outside.is_file()


def test_move_keeps_source_when_size_mismatch(
    storage: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = storage / "src.pdf"
    source.write_bytes(FILE_BYTES)
    destination = storage / "APPROVED" / "dst.pdf"

    def broken_copy(src: Path, dst: Path) -> None:
        Path(dst).write_bytes(b"short")

    monkeypatch.setattr(pipeline_service.shutil, "copy2", broken_copy)

    with pytest.raises(FileMoveError):
        pipeline_service._move_file_safely(source, destination)
    assert source.read_bytes() == FILE_BYTES
    assert not destination.exists()
