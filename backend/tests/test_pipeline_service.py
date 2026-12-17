"""DocumentPipelineService の隔離保存・標準リネーム・承認時移動のテスト。"""

import asyncio
from pathlib import Path
from typing import Optional

import pytest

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
from tests.fakes import GOOD_RAW, FakeOcr, FakeSlm, process
from tests.fakes import PDF_BYTES as FILE_BYTES

@pytest.fixture(autouse=True)
def _use_storage(storage: Path) -> Path:
    """全テストで保存ルートを一時ディレクトリに差し替える（storage は conftest.py）。"""
    return storage


def make_pipeline(raw: dict, ocr: Optional[FakeOcr] = None) -> DocumentPipelineService:
    """偽 OCR・偽 SLM・実検証サービスでパイプラインを組み立てる。"""
    return DocumentPipelineService(
        ocr_engine=ocr or FakeOcr(),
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
    assert name == "2026-04-01_○○市_通知書_市総第12号.pdf"


def test_standardized_filename_fills_unknown_for_missing_values() -> None:
    metadata = approved_metadata(sender=None, document_number=None)
    assert build_standardized_filename(metadata, "a.pdf") == "2026-04-01_不明_通知書_不明.pdf"


def test_quarantine_path_uses_single_directory_and_id_prefix(storage: Path) -> None:
    document_id = "12345678-aaaa-bbbb-cccc-dddddddddddd"
    path = build_quarantine_path("../secret.pdf", document_id)
    assert path == storage / "QUARANTINE" / "12345678_secret.pdf"

    path = build_quarantine_path('a<b>:c.pdf', document_id)
    assert path == storage / "QUARANTINE" / "12345678_a_b__c.pdf"


def test_approved_path_sanitizes_document_type(storage: Path) -> None:
    path = build_approved_path(approved_metadata(document_type="../../外部"), "a.pdf")
    assert path.parent == storage / "APPROVED" / "_.._外部"
    assert path.is_relative_to(storage)


def test_ensure_within_storage_rejects_outside_path(storage: Path) -> None:
    with pytest.raises(UnsafePathError):
        pipeline_service.ensure_within_storage(storage / ".." / "outside.pdf")


# --- 保存 → 解析（analyze_document） ---


def test_high_confidence_is_awaiting_approval_and_quarantined(storage: Path) -> None:
    response = asyncio.run(process(make_pipeline(GOOD_RAW), FILE_BYTES, "scan.pdf", "application/pdf"))

    assert response.status == DocumentStatus.AWAITING_APPROVAL
    saved = Path(response.destination_path)
    assert saved.parent == storage / "QUARANTINE"
    assert saved.name == f"{response.document_id[:8]}_scan.pdf"
    assert saved.read_bytes() == FILE_BYTES
    # 承認前に APPROVED 配下へ置かれていないこと。
    assert not (storage / "APPROVED").exists()


def test_low_confidence_is_needs_review(storage: Path) -> None:
    # 発行日は OCR テキストから正規表現で補えるため、SLM が補えない文書種別の欠損で確かめる。
    raw = {**GOOD_RAW, "document_type": None}
    response = asyncio.run(process(make_pipeline(raw), FILE_BYTES, "scan.pdf", "application/pdf"))

    assert response.status == DocumentStatus.NEEDS_REVIEW
    assert Path(response.destination_path).parent == storage / "QUARANTINE"
    assert not (storage / "APPROVED").exists()


def test_empty_slm_result_is_needs_review_with_message(storage: Path) -> None:
    response = asyncio.run(process(make_pipeline({}), FILE_BYTES, "scan.pdf", "application/pdf"))

    assert response.status == DocumentStatus.NEEDS_REVIEW
    assert response.error_message is not None
    saved = Path(response.destination_path)
    assert saved.is_file()
    assert saved.parent == storage / "QUARANTINE"
    assert not (storage / "APPROVED").exists()


def test_slm_retry_exhausted_is_needs_review_in_quarantine(storage: Path) -> None:
    """SLM が2回とも JSON 不正でも例外にならず、NEEDS_REVIEW で隔離されること。"""
    import httpx

    from app.services.slm_service import SLMService

    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(200, json={"response": "これはJSONではありません"})

    async def run() -> object:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            pipeline = DocumentPipelineService(
                ocr_engine=FakeOcr(),
                slm_service=SLMService(client=client),
                validation_service=ValidationService(confidence_threshold=0.85),
            )
            return await process(pipeline, FILE_BYTES, "scan.pdf", "application/pdf")

    response = asyncio.run(run())

    assert len(calls) == 2
    assert response.status == DocumentStatus.NEEDS_REVIEW
    assert Path(response.destination_path).parent == storage / "QUARANTINE"
    assert not (storage / "APPROVED").exists()


def test_failed_message_does_not_leak_exception_details(storage: Path) -> None:
    pipeline = make_pipeline(GOOD_RAW, ocr=FakeOcr(error=RuntimeError("C:/secret/path down")))
    response = asyncio.run(process(pipeline, FILE_BYTES, "scan.pdf", "application/pdf"))

    assert response.error_message == pipeline_service.OCR_FAILED_MESSAGE
    assert "RuntimeError" not in response.error_message
    assert "secret" not in response.error_message


def test_ocr_failure_is_failed_and_file_stays_in_quarantine(storage: Path) -> None:
    """OCR に失敗しても例外にせず FAILED を返し、ファイルは再処理のため隔離領域に残る。"""
    pipeline = make_pipeline(GOOD_RAW, ocr=FakeOcr(error=RuntimeError("down")))
    response = asyncio.run(process(pipeline, FILE_BYTES, "scan.pdf", "application/pdf"))

    assert response.status == DocumentStatus.FAILED
    assert response.metadata is None
    assert Path(response.destination_path).parent == storage / "QUARANTINE"
    assert Path(response.destination_path).is_file()
    assert not (storage / "APPROVED").exists()


def test_analyze_does_not_touch_files(storage: Path) -> None:
    result = asyncio.run(
        make_pipeline(GOOD_RAW).analyze_document(FILE_BYTES, "application/pdf", "12345678-x")
    )
    assert result.status == DocumentStatus.AWAITING_APPROVAL
    assert list(storage.iterdir()) == []


class SlowSlm(FakeSlm):
    """応答までに時間がかかる偽 SLM（所要時間の計測を確かめる）。"""

    async def extract_metadata(self, ocr_text: str) -> dict:
        await asyncio.sleep(0.05)
        return await super().extract_metadata(ocr_text)


def test_analyze_reports_ocr_and_slm_time_separately() -> None:
    """OCR と SLM の所要時間を分けて返し、合計はその和以上になる（P2-01）。"""
    pipeline = DocumentPipelineService(
        ocr_engine=FakeOcr(),
        slm_service=SlowSlm(GOOD_RAW),
        validation_service=ValidationService(confidence_threshold=0.85),
    )
    result = asyncio.run(pipeline.analyze_document(FILE_BYTES, "application/pdf", "12345678-t"))

    assert result.timings is not None
    assert result.timings.slm_sec >= 0.04
    assert result.timings.ocr_sec >= 0.0
    assert result.timings.total_sec >= result.timings.ocr_sec + result.timings.slm_sec


def test_ocr_failure_reports_ocr_time_only() -> None:
    result = asyncio.run(
        make_pipeline(GOOD_RAW, ocr=FakeOcr(error=RuntimeError("boom"))).analyze_document(
            FILE_BYTES, "application/pdf", "12345678-u"
        )
    )
    assert result.status == DocumentStatus.FAILED
    assert result.timings is not None
    assert result.timings.slm_sec == 0.0
    assert result.timings.total_sec == result.timings.ocr_sec


def test_traversal_in_upload_filename_stays_in_storage(storage: Path) -> None:
    response = asyncio.run(
        process(make_pipeline(GOOD_RAW), FILE_BYTES, "../../evil.pdf", "application/pdf")
    )
    assert Path(response.destination_path).is_relative_to(storage)


# --- approve_and_move_document ---


def _process(storage: Path) -> tuple[DocumentPipelineService, str, Path]:
    pipeline = make_pipeline(GOOD_RAW)
    response = asyncio.run(process(pipeline, FILE_BYTES, "scan.pdf", "application/pdf"))
    return pipeline, response.document_id, Path(response.destination_path)


def test_approve_moves_file_to_approved_with_standard_name(
    storage: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 移動そのものの確認のため、PDF プロパティの書き込み（P2-07）は止めてバイト列を比べる。
    monkeypatch.setattr(pipeline_service.settings, "WRITE_PDF_METADATA", False)
    pipeline, document_id, source = _process(storage)

    new_path = asyncio.run(
        pipeline.approve_and_move_document(
            document_id, "scan.pdf", source.as_posix(), approved_metadata()
        )
    )

    expected = storage / "APPROVED" / "通知書" / "2026-04-01_○○市_通知書_市総第12号.pdf"
    assert Path(new_path) == expected
    assert expected.read_bytes() == FILE_BYTES
    assert not source.exists()


def test_approve_does_not_overwrite_existing_file(storage: Path) -> None:
    existing = storage / "APPROVED" / "通知書" / "2026-04-01_○○市_通知書_市総第12号.pdf"
    existing.parent.mkdir(parents=True)
    existing.write_bytes(b"old")
    pipeline, document_id, source = _process(storage)

    new_path = asyncio.run(
        pipeline.approve_and_move_document(
            document_id, "scan.pdf", source.as_posix(), approved_metadata()
        )
    )

    assert Path(new_path).name == "2026-04-01_○○市_通知書_市総第12号_1.pdf"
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


# --- P2-02：評価セット全体での振り分け ---

from eval.dataset import DOCUMENTS  # noqa: E402
from tests.fakes import FakeOcr as _TextOcr  # noqa: E402


@pytest.mark.parametrize("spec", DOCUMENTS, ids=lambda spec: spec.filename)
def test_correct_three_fields_give_all_five_and_awaiting_approval(spec) -> None:  # type: ignore[no-untyped-def]
    """rules モードで SLM が3項目を正しく答えれば、5項目すべて正解・疑いなしで承認待ちになる。"""
    answer = {"document_type": spec.document_type, "sender": spec.sender, "recipient": spec.recipient}
    pipeline = DocumentPipelineService(
        ocr_engine=_TextOcr(text=spec.plain_text()),
        slm_service=FakeSlm(answer),
        validation_service=ValidationService(confidence_threshold=0.85),
    )
    result = asyncio.run(pipeline.analyze_document(FILE_BYTES, "application/pdf", "12345678-e"))

    assert result.metadata is not None
    assert result.metadata.model_dump(include=set(spec.expected())) == spec.expected()
    # 文書番号の無い申請書も、番号は任意項目のため確信度 0.9 で承認待ちになる（欠損は field_checks に出る）。
    assert result.status == DocumentStatus.AWAITING_APPROVAL
    assert result.field_checks is not None
    assert [name for name, check in result.field_checks.items() if check.suspicious] == (
        [] if spec.document_number else ["document_number"]
    )
    assert result.slm_attempts == 1


def test_p1_09_style_errors_are_fixed_or_sent_to_review() -> None:
    """P1-09 で起きた誤り：敬称・人名は後処理で直り、部署名の欠落は要確認に回る。"""
    invoice = next(spec for spec in DOCUMENTS if spec.doc_id == "02")
    answer = {
        "document_type": "請求書",
        "sender": "株式会社ミナトデータサービス 様",
        "recipient": "みなと市",
    }
    pipeline = DocumentPipelineService(
        ocr_engine=_TextOcr(text=invoice.plain_text()),
        slm_service=FakeSlm(answer),
        validation_service=ValidationService(confidence_threshold=0.85),
    )
    result = asyncio.run(pipeline.analyze_document(FILE_BYTES, "application/pdf", "12345678-f"))

    assert result.metadata is not None
    assert result.metadata.sender == "株式会社ミナトデータサービス"
    assert result.status == DocumentStatus.NEEDS_REVIEW
    assert result.field_checks is not None
    assert result.field_checks["recipient"].truncated is True



# --- P2-07：承認した PDF のプロパティへのメタデータ書き込み ---

from pypdf import PdfReader  # noqa: E402

from app.services import pdf_metadata  # noqa: E402


def test_approve_writes_metadata_to_pdf_properties(storage: Path) -> None:
    pipeline, document_id, source = _process(storage)

    new_path = asyncio.run(
        pipeline.approve_and_move_document(document_id, "scan.pdf", source.as_posix(), approved_metadata())
    )

    reader = PdfReader(new_path)
    info = reader.metadata
    assert info is not None
    assert info["/Subject"] == "通知書"
    assert info["/Author"] == "○○市"
    assert info["/SecuDocDocumentId"] == document_id
    assert info["/SecuDocIssueDate"] == "2026-04-01"
    assert "文書番号 市総第12号" in info["/Keywords"]
    assert len(reader.pages) == 1
    # 一時ファイルは残さない。
    assert [path.name for path in Path(new_path).parent.iterdir()] == [Path(new_path).name]


def test_metadata_failure_does_not_block_approval(
    storage: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*_: object) -> None:
        raise ValueError("壊れた PDF")

    monkeypatch.setattr(pipeline_service, "write_pdf_metadata", broken)
    pipeline, document_id, source = _process(storage)

    new_path = asyncio.run(
        pipeline.approve_and_move_document(document_id, "scan.pdf", source.as_posix(), approved_metadata())
    )

    assert Path(new_path).read_bytes() == FILE_BYTES
    assert not source.exists()


def test_write_pdf_metadata_keeps_original_when_pdf_is_broken(tmp_path: Path) -> None:
    folder = tmp_path / "pdf"
    folder.mkdir()
    broken = folder / "broken.pdf"
    content = b"%PDF-1.7 not really a pdf"
    broken.write_bytes(content)

    with pytest.raises(Exception):
        pdf_metadata.write_pdf_metadata(broken, approved_metadata(), "doc-1")

    assert broken.read_bytes() == content
    assert sorted(path.name for path in folder.iterdir()) == ["broken.pdf"]
