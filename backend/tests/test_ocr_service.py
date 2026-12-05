"""OCR アダプタ（OcrEngine / AzureDocumentIntelligenceEngine / create_ocr_engine）のテスト。

Azure への実通信は行わず、SDK クライアントを偽物に差し替える。
"""

import asyncio
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from app.core.config import settings
from app.schemas.document import DocumentStatus
from app.services.ocr_service import (
    AzureDocumentIntelligenceEngine,
    OCRConfigurationError,
    OcrEngine,
    create_ocr_engine,
)
from app.services.pipeline_service import OCR_FAILED_MESSAGE, DocumentPipelineService
from app.services.validation_service import ValidationService
from tests.fakes import GOOD_RAW, PDF_BYTES, FakeSlm


def make_result(pages: list[list[str]], content: str = "") -> SimpleNamespace:
    """Document Intelligence の解析結果に似た構造を作る。"""
    return SimpleNamespace(
        pages=[SimpleNamespace(lines=[SimpleNamespace(content=line) for line in lines]) for lines in pages],
        content=content,
    )


class FakeAzureClient:
    """begin_analyze_document の呼び出しを記録し、固定結果を返す偽クライアント。"""

    def __init__(self, result: Any) -> None:
        self._result = result
        self.calls: list[tuple[str, bytes]] = []

    def begin_analyze_document(self, model_id: str, document: bytes) -> SimpleNamespace:
        """解析を開始したふりをして、result() で固定結果を返すポーラーを返す。"""
        self.calls.append((model_id, document))
        return SimpleNamespace(result=lambda: self._result)


# --- create_ocr_engine ---


def test_factory_returns_azure_engine_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "OCR_ENGINE", "azure")
    engine = create_ocr_engine()
    assert isinstance(engine, AzureDocumentIntelligenceEngine)
    assert isinstance(engine, OcrEngine)


def test_factory_ignores_case_and_spaces() -> None:
    assert isinstance(create_ocr_engine("  AZURE "), AzureDocumentIntelligenceEngine)


def test_factory_reports_local_as_phase2() -> None:
    with pytest.raises(OCRConfigurationError, match="Phase 2"):
        create_ocr_engine("local")


def test_factory_rejects_unknown_engine() -> None:
    with pytest.raises(OCRConfigurationError, match="不明な OCR_ENGINE"):
        create_ocr_engine("tesseract")


# --- AzureDocumentIntelligenceEngine ---


def test_azure_engine_formats_pages_and_lines() -> None:
    client = FakeAzureClient(make_result([["市総第12号", "  ", "通知書"], ["○○市長"]]))
    engine = AzureDocumentIntelligenceEngine(client=client)

    text = asyncio.run(engine.extract_text(PDF_BYTES, "application/pdf"))

    assert text == "市総第12号\n通知書\n\n○○市長"
    assert client.calls == [("prebuilt-read", PDF_BYTES)]


def test_azure_engine_falls_back_to_content() -> None:
    engine = AzureDocumentIntelligenceEngine(client=FakeAzureClient(make_result([], content=" 本文 ")))
    assert asyncio.run(engine.extract_text(PDF_BYTES, "image/png")) == "本文"


def test_azure_engine_requires_configuration(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "AZURE_DOC_INTELLIGENCE_ENDPOINT", "")
    monkeypatch.setattr(settings, "AZURE_DOC_INTELLIGENCE_KEY", "")
    engine = AzureDocumentIntelligenceEngine()

    with pytest.raises(OCRConfigurationError):
        asyncio.run(engine.extract_text(PDF_BYTES, "application/pdf"))


@pytest.mark.parametrize(
    ("data", "content_type"),
    [(b"", "application/pdf"), (PDF_BYTES, "text/plain")],
)
def test_azure_engine_rejects_invalid_input(data: bytes, content_type: str) -> None:
    client = FakeAzureClient(make_result([["x"]]))
    engine = AzureDocumentIntelligenceEngine(client=client)

    with pytest.raises(ValueError):
        asyncio.run(engine.extract_text(data, content_type))
    assert client.calls == []


# --- パイプラインとの結合 ---


@pytest.fixture()
def storage(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """保存ルートを一時ディレクトリに差し替える。"""
    root = tmp_path / "storage"
    root.mkdir()
    monkeypatch.setattr(settings, "STORAGE_BASE_DIR", str(root))
    return root


def test_pipeline_uses_engine_selected_by_setting(
    storage: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = FakeAzureClient(make_result([["市総第12号", "令和8年4月1日", "○○市長", "△△株式会社 代表取締役", "通知書"]]))
    monkeypatch.setattr(settings, "OCR_ENGINE", "azure")
    monkeypatch.setattr(
        "app.services.ocr_service.AzureDocumentIntelligenceEngine._get_client",
        lambda self: client,
    )
    pipeline = DocumentPipelineService(
        slm_service=FakeSlm(GOOD_RAW),
        validation_service=ValidationService(confidence_threshold=0.85),
    )

    response = asyncio.run(pipeline.process_document(PDF_BYTES, "scan.pdf", "application/pdf"))

    assert response.status == DocumentStatus.AWAITING_APPROVAL
    assert len(client.calls) == 1


def test_pipeline_records_failed_when_engine_misconfigured(
    storage: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "OCR_ENGINE", "local")
    pipeline = DocumentPipelineService(slm_service=FakeSlm(GOOD_RAW))

    response = asyncio.run(pipeline.process_document(PDF_BYTES, "scan.pdf", "application/pdf"))

    assert response.status == DocumentStatus.FAILED
    assert response.destination_path is None
    assert response.error_message == OCR_FAILED_MESSAGE
