"""OCR アダプタ（OcrEngine / AzureDocumentIntelligenceEngine / get_ocr_engine）のテスト。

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
    FAKE_OCR_TEXT,
    AzureDocumentIntelligenceEngine,
    FakeOcrEngine,
    OCRConfigurationError,
    OcrEngine,
    get_ocr_engine,
)
from app.services.pipeline_service import OCR_FAILED_MESSAGE, DocumentPipelineService
from app.services.validation_service import ValidationService
from tests.fakes import GOOD_RAW, PDF_BYTES, FakeSlm, process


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


# --- get_ocr_engine ---


def test_factory_returns_azure_engine_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "OCR_ENGINE", "azure")
    engine = get_ocr_engine()
    assert isinstance(engine, AzureDocumentIntelligenceEngine)
    assert isinstance(engine, OcrEngine)


def test_factory_ignores_case_and_spaces() -> None:
    assert isinstance(get_ocr_engine("  AZURE "), AzureDocumentIntelligenceEngine)


def test_factory_returns_local_engine() -> None:
    assert isinstance(get_ocr_engine("local"), LocalOcrEngine)


def test_factory_rejects_unknown_engine() -> None:
    with pytest.raises(OCRConfigurationError, match="不明"):
        get_ocr_engine("cloud-ocr")


def test_factory_returns_fake_engine_outside_production(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "APP_ENV", "development")
    assert isinstance(get_ocr_engine("fake"), FakeOcrEngine)


def test_factory_rejects_fake_engine_in_production(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "APP_ENV", " Production ")
    with pytest.raises(OCRConfigurationError, match="production"):
        get_ocr_engine("fake")
    # 本番でも Azure は選べる。
    assert isinstance(get_ocr_engine("azure"), AzureDocumentIntelligenceEngine)


def test_fake_engine_returns_fixed_text_and_validates_input() -> None:
    engine = FakeOcrEngine()
    assert asyncio.run(engine.extract_text(PDF_BYTES, "application/pdf")) == FAKE_OCR_TEXT
    with pytest.raises(ValueError):
        asyncio.run(engine.extract_text(b"", "application/pdf"))


def test_fake_engine_text_yields_awaiting_approval(storage: Path) -> None:
    """固定テキストと正しい抽出結果なら、検証を通って AWAITING_APPROVAL になること。"""
    pipeline = DocumentPipelineService(
        ocr_engine=FakeOcrEngine(),
        slm_service=FakeSlm(GOOD_RAW),
        validation_service=ValidationService(confidence_threshold=0.85),
    )
    response = asyncio.run(process(pipeline, PDF_BYTES, "scan.pdf", "application/pdf"))
    assert response.status == DocumentStatus.AWAITING_APPROVAL


def test_factory_rejects_unknown_engine() -> None:
    with pytest.raises(OCRConfigurationError, match="不明な OCR_ENGINE"):
        get_ocr_engine("tesseract")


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

    response = asyncio.run(process(pipeline, PDF_BYTES, "scan.pdf", "application/pdf"))

    assert response.status == DocumentStatus.AWAITING_APPROVAL
    assert len(client.calls) == 1


def test_pipeline_records_failed_when_engine_misconfigured(
    storage: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "OCR_ENGINE", "unknown-engine")
    pipeline = DocumentPipelineService(slm_service=FakeSlm(GOOD_RAW))

    response = asyncio.run(process(pipeline, PDF_BYTES, "scan.pdf", "application/pdf"))

    assert response.status == DocumentStatus.FAILED
    assert Path(response.destination_path).parent == storage / "QUARANTINE"
    assert response.error_message == OCR_FAILED_MESSAGE



# --- LocalOcrEngine（P2-09：ocr-local コンテナを呼ぶ） ---

import httpx  # noqa: E402

from app.services.ocr_service import LocalOcrEngine, LocalOcrServiceError  # noqa: E402


def run_local(handler, file_bytes: bytes = PDF_BYTES, content_type: str = "application/pdf") -> str:  # type: ignore[no-untyped-def]
    async def _run() -> str:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await LocalOcrEngine(client=client).extract_text(file_bytes, content_type)

    return asyncio.run(_run())


def test_local_engine_posts_file_and_returns_text(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "OCR_LOCAL_URL", "http://ocr-local:8080/")
    seen: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["body"] = request.content
        return httpx.Response(200, json={"text": " み総第123号\n令和8年4月1日 ", "pages": 1, "engine": "yomitoku", "elapsed_sec": 1.2})

    text = run_local(handler, content_type="image/png", file_bytes=b"PNG fake")

    assert text == "み総第123号\n令和8年4月1日"
    assert seen["url"] == "http://ocr-local:8080/ocr"
    assert b'filename="document.png"' in seen["body"]  # type: ignore[operator]
    assert b"image/png" in seen["body"]  # type: ignore[operator]


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(500, json={"detail": "OCR に失敗しました。"}),
        httpx.Response(200, text="not json"),
        httpx.Response(200, json={"pages": 1}),
    ],
)
def test_local_engine_raises_on_error_responses(response: httpx.Response) -> None:
    with pytest.raises(LocalOcrServiceError):
        run_local(lambda request: response)


def test_local_engine_raises_on_connection_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    with pytest.raises(httpx.ConnectError):
        run_local(handler)


def test_pipeline_records_failed_when_local_ocr_is_down(storage: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    async def _run():  # type: ignore[no-untyped-def]
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            pipeline = DocumentPipelineService(ocr_engine=LocalOcrEngine(client=client), slm_service=FakeSlm(GOOD_RAW))
            return await process(pipeline, PDF_BYTES, "scan.pdf", "application/pdf")

    response = asyncio.run(_run())

    assert response.status == DocumentStatus.FAILED
    assert response.error_message == OCR_FAILED_MESSAGE
