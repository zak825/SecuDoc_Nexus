"""documents API（upload / get / approve / list）と DB 結合のテスト。"""

from pathlib import Path
from typing import Callable

import pytest
from fastapi.testclient import TestClient

from app.core.config import settings
from app.main import app
from app.services.pipeline_service import DocumentPipelineService, get_pipeline_service
from app.models.user import UserRole
from app.services.validation_service import ValidationService
from tests.conftest import UserFactory, login
from tests.fakes import GOOD_RAW, PDF_BYTES, FakeOcr, FakeSlm, make_pdf

REGISTRAR = "registrar"
APPROVER = "approver"

PNG_BYTES = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64


class PipelineHolder:
    """テストごとに差し替える SLM 応答を保持し、パイプラインを組み立てる。"""

    def __init__(self) -> None:
        self.raw: dict = dict(GOOD_RAW)
        self.ocr: FakeOcr = FakeOcr()

    def build(self) -> DocumentPipelineService:
        """現在の設定でパイプラインを作る。"""
        return DocumentPipelineService(
            ocr_engine=self.ocr,
            slm_service=FakeSlm(self.raw),
            validation_service=ValidationService(confidence_threshold=0.85),
        )


@pytest.fixture()
def holder() -> PipelineHolder:
    """SLM 応答の差し替え口。"""
    return PipelineHolder()


@pytest.fixture()
def client(
    storage: Path,
    app_client: TestClient,
    holder: PipelineHolder,
    make_user: UserFactory,
    run_queue: Callable[[], None],
) -> TestClient:
    """パイプラインを差し替え、登録担当と承認者を用意した TestClient（登録担当でログイン済み）。"""
    make_user(REGISTRAR, UserRole.REGISTRAR)
    make_user(APPROVER, UserRole.APPROVER)
    app.dependency_overrides[get_pipeline_service] = holder.build
    login(app_client, REGISTRAR)
    app_client.run_queue = run_queue  # type: ignore[attr-defined]
    return app_client


def upload(client: TestClient, name: str = "scan.pdf", data: bytes = PDF_BYTES,
           content_type: str = "application/pdf") -> dict:
    """登録担当としてアップロードし、キューで解析まで済ませた文書の JSON を返す。

    受け付けられなかった場合はアップロード API の応答をそのまま返す。
    """
    login(client, REGISTRAR)
    response = client.post("/api/v1/documents/upload", files={"file": (name, data, content_type)})
    if response.status_code != 202:
        return {"status_code": response.status_code, "json": response.json()}
    assert response.json()["status"] == "PENDING"
    client.run_queue()  # type: ignore[attr-defined]
    fetched = client.get(f"/api/v1/documents/{response.json()['document_id']}")
    return {"status_code": response.status_code, "json": fetched.json()}


# --- upload ---


def test_upload_high_confidence_is_awaiting_approval(client: TestClient, storage: Path) -> None:
    result = upload(client)

    assert result["status_code"] == 202
    body = result["json"]
    assert body["status"] == "AWAITING_APPROVAL"
    assert body["metadata"]["document_type"] == "通知書"
    assert body["uploaded_by"] is not None
    assert body["is_manually_corrected"] is False
    assert Path(body["destination_path"]).parent == storage / "QUARANTINE"
    assert not (storage / "APPROVED").exists()


def test_upload_low_confidence_is_needs_review(client: TestClient, holder: PipelineHolder) -> None:
    holder.raw = {**GOOD_RAW, "document_type": None}
    assert upload(client)["json"]["status"] == "NEEDS_REVIEW"


def test_document_response_includes_field_checks(client: TestClient, holder: PipelineHolder) -> None:
    """API は項目ごとの自動判定を返す。OCR に無い差出人は疑いありになる（P2-02）。"""
    holder.raw = {**GOOD_RAW, "sender": "架空商事"}
    body = upload(client)["json"]

    checks = body["field_checks"]
    assert set(checks) == {"document_type", "issue_date", "document_number", "sender", "recipient"}
    assert checks["sender"]["in_ocr"] is False
    assert checks["sender"]["suspicious"] is True
    assert checks["recipient"]["suspicious"] is False
    assert body["status"] == "NEEDS_REVIEW"


def test_field_checks_are_null_before_analysis_and_on_ocr_failure(
    client: TestClient, holder: PipelineHolder
) -> None:
    login(client, REGISTRAR)
    response = client.post(
        "/api/v1/documents/upload", files={"file": ("scan.pdf", PDF_BYTES, "application/pdf")}
    )
    assert response.json()["field_checks"] is None

    holder.ocr = FakeOcr(error=RuntimeError("down"))
    assert upload(client)["json"]["field_checks"] is None


def test_upload_ocr_failure_is_recorded_as_failed(client: TestClient, holder: PipelineHolder) -> None:
    holder.ocr = FakeOcr(error=RuntimeError("down"))
    result = upload(client)

    assert result["status_code"] == 202
    assert result["json"]["status"] == "FAILED"
    assert result["json"]["metadata"] is None
    # FAILED でもファイルは隔離領域に残る（再処理のため）。
    assert Path(result["json"]["destination_path"]).is_file()


def test_upload_accepts_png_with_generic_content_type(client: TestClient) -> None:
    result = upload(client, name="scan.png", data=PNG_BYTES, content_type="application/octet-stream")
    assert result["status_code"] == 202


@pytest.mark.parametrize(
    ("name", "data", "content_type"),
    [
        ("scan.exe", PDF_BYTES, "application/pdf"),        # 拡張子が対象外
        ("scan.pdf", PDF_BYTES, "image/png"),              # 拡張子と MIME が不一致
        ("scan.pdf", PNG_BYTES, "application/pdf"),        # 中身が PDF ではない
        ("scan.png", b"MZ\x90\x00" + b"\x00" * 32, "image/png"),  # 偽装した実行ファイル
        ("scan.pdf", b"", "application/pdf"),              # 空ファイル
    ],
)
def test_upload_rejects_invalid_files(client: TestClient, name: str, data: bytes, content_type: str) -> None:
    assert upload(client, name=name, data=data, content_type=content_type)["status_code"] == 400


def test_upload_rejects_oversized_file(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "MAX_UPLOAD_MB", 1)
    oversized = PDF_BYTES + b"\0" * (1024 * 1024)
    result = upload(client, data=oversized)
    assert result["status_code"] == 413
    assert result["json"]["detail"] == "ファイルサイズが上限（1 MB）を超えています。"


def test_upload_accepts_file_at_size_limit(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "MAX_UPLOAD_MB", 1)
    padded = PDF_BYTES + b"\n" * (1024 * 1024 - len(PDF_BYTES))
    assert len(padded) == 1024 * 1024
    assert upload(client, data=padded)["status_code"] == 202


@pytest.mark.parametrize(
    ("data", "message"),
    [
        (b"%PDF-1.7\n" + b"x" * 1024, "壊れている"),
        (PDF_BYTES[: len(PDF_BYTES) // 2], "壊れている"),
        (make_pdf(password="secret"), "暗号化"),
        (make_pdf(pages=0), "ページのない"),
    ],
)
def test_upload_rejects_unusable_pdf(client: TestClient, data: bytes, message: str) -> None:
    result = upload(client, data=data)
    assert result["status_code"] == 400
    assert message in result["json"]["detail"]


# --- get / list ---


def test_get_unknown_document_returns_404(client: TestClient) -> None:
    assert client.get("/api/v1/documents/does-not-exist").status_code == 404


def test_list_filters_by_status(client: TestClient, holder: PipelineHolder) -> None:
    upload(client)
    holder.raw = {**GOOD_RAW, "document_type": None}
    upload(client)

    all_docs = client.get("/api/v1/documents").json()
    review = client.get("/api/v1/documents", params={"status": "NEEDS_REVIEW"}).json()

    assert len(all_docs) == 2
    assert [doc["status"] for doc in review] == ["NEEDS_REVIEW"]


# --- approve ---


def approve(client: TestClient, document_id: str, **overrides: object) -> dict:
    """承認者として承認 API を呼び、ステータスコードと JSON を返す。"""
    login(client, APPROVER)
    payload = {**GOOD_RAW, "confidence_score": 0.9, "needs_review": False, **overrides}
    response = client.post(f"/api/v1/documents/{document_id}/approve", json=payload)
    return {"status_code": response.status_code, "json": response.json()}


def test_approve_without_changes_moves_file_and_keeps_ai_score(client: TestClient, storage: Path) -> None:
    uploaded = upload(client)["json"]
    ai_score = uploaded["metadata"]["confidence_score"]

    result = approve(client, uploaded["document_id"], confidence_score=1.0)

    assert result["status_code"] == 200
    body = result["json"]
    assert body["status"] == "APPROVED"
    assert body["is_manually_corrected"] is False
    assert body["approved_at"] is not None
    assert body["metadata"]["confidence_score"] == ai_score
    assert body["metadata"]["needs_review"] is False
    expected = storage / "APPROVED" / "通知書" / "2026-04-01_○○市_通知書_市総第12号.pdf"
    assert Path(body["destination_path"]) == expected
    assert expected.is_file()
    assert not Path(uploaded["destination_path"]).exists()


def test_approve_with_correction_sets_manual_flag(client: TestClient, holder: PipelineHolder) -> None:
    holder.raw = {**GOOD_RAW, "document_type": None}
    uploaded = upload(client)["json"]
    assert uploaded["status"] == "NEEDS_REVIEW"

    result = approve(client, uploaded["document_id"], document_type="通知書")

    assert result["status_code"] == 200
    assert result["json"]["is_manually_corrected"] is True
    assert result["json"]["metadata"]["document_type"] == "通知書"


def test_approve_twice_returns_409(client: TestClient) -> None:
    document_id = upload(client)["json"]["document_id"]
    assert approve(client, document_id)["status_code"] == 200
    assert approve(client, document_id)["status_code"] == 409


def test_approve_failed_document_returns_409(client: TestClient, holder: PipelineHolder) -> None:
    holder.ocr = FakeOcr(error=RuntimeError("down"))
    document_id = upload(client)["json"]["document_id"]
    assert approve(client, document_id)["status_code"] == 409


def test_approve_without_issue_date_returns_422_and_keeps_file(client: TestClient) -> None:
    uploaded = upload(client)["json"]
    result = approve(client, uploaded["document_id"], issue_date=None)

    assert result["status_code"] == 422
    assert Path(uploaded["destination_path"]).is_file()
    fetched = client.get(f"/api/v1/documents/{uploaded['document_id']}").json()
    assert fetched["status"] == "AWAITING_APPROVAL"


def test_approve_unknown_document_returns_404(client: TestClient) -> None:
    assert approve(client, "does-not-exist")["status_code"] == 404


def test_approve_when_file_missing_returns_409(client: TestClient) -> None:
    uploaded = upload(client)["json"]
    Path(uploaded["destination_path"]).unlink()
    assert approve(client, uploaded["document_id"])["status_code"] == 409


def test_upload_passes_validated_content_type_to_ocr(client: TestClient, holder: PipelineHolder) -> None:
    upload(client, name="scan.png", data=PNG_BYTES, content_type="application/octet-stream")
    assert holder.ocr.content_types == ["image/png"]
