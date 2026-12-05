"""documents API（upload / get / approve / list）と DB 結合のテスト。"""

from pathlib import Path
from typing import Iterator

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import settings
from app.core.database import add_missing_nullable_columns, get_db, init_db
from app.main import app
from app.services.pipeline_service import DocumentPipelineService, get_pipeline_service
from app.services.validation_service import ValidationService
from tests.fakes import GOOD_RAW, PDF_BYTES, FakeOcr, FakeSlm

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
def storage(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """保存ルートを一時ディレクトリに差し替える。"""
    root = tmp_path / "storage"
    root.mkdir()
    monkeypatch.setattr(settings, "STORAGE_BASE_DIR", str(root))
    return root.resolve()


@pytest.fixture()
def db_engine(tmp_path: Path) -> Iterator[Engine]:
    """一時ファイルの SQLite エンジンを作り、テーブルを用意する。"""
    engine = create_engine(
        f"sqlite:///{(tmp_path / 'test.db').as_posix()}",
        connect_args={"check_same_thread": False},
    )
    init_db(engine)
    yield engine
    engine.dispose()


@pytest.fixture()
def holder() -> PipelineHolder:
    """SLM 応答の差し替え口。"""
    return PipelineHolder()


@pytest.fixture()
def client(storage: Path, db_engine: Engine, holder: PipelineHolder) -> Iterator[TestClient]:
    """DB とパイプラインを差し替えた TestClient（lifespan は実行しない）。"""
    session_factory = sessionmaker(bind=db_engine, autoflush=False, expire_on_commit=False)

    def override_db() -> Iterator[Session]:
        db = session_factory()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_db
    app.dependency_overrides[get_pipeline_service] = holder.build
    yield TestClient(app)
    app.dependency_overrides.clear()


def upload(client: TestClient, name: str = "scan.pdf", data: bytes = PDF_BYTES,
           content_type: str = "application/pdf") -> dict:
    """アップロードしてレスポンス JSON を返す（ステータスは呼び出し側で確認）。"""
    response = client.post("/api/v1/documents/upload", files={"file": (name, data, content_type)})
    return {"status_code": response.status_code, "json": response.json()}


# --- upload ---


def test_upload_high_confidence_is_awaiting_approval(client: TestClient, storage: Path) -> None:
    result = upload(client)

    assert result["status_code"] == 200
    body = result["json"]
    assert body["status"] == "AWAITING_APPROVAL"
    assert body["metadata"]["document_type"] == "通知書"
    assert body["uploaded_by"] is None
    assert body["is_manually_corrected"] is False
    assert Path(body["destination_path"]).parent == storage / "QUARANTINE"
    assert not (storage / "APPROVED").exists()


def test_upload_low_confidence_is_needs_review(client: TestClient, holder: PipelineHolder) -> None:
    holder.raw = {**GOOD_RAW, "document_type": None}
    assert upload(client)["json"]["status"] == "NEEDS_REVIEW"


def test_upload_ocr_failure_is_recorded_as_failed(client: TestClient, holder: PipelineHolder) -> None:
    holder.ocr = FakeOcr(error=RuntimeError("down"))
    result = upload(client)

    assert result["status_code"] == 200
    document_id = result["json"]["document_id"]
    fetched = client.get(f"/api/v1/documents/{document_id}").json()
    assert fetched["status"] == "FAILED"


def test_upload_accepts_png_with_generic_content_type(client: TestClient) -> None:
    result = upload(client, name="scan.png", data=PNG_BYTES, content_type="application/octet-stream")
    assert result["status_code"] == 200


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
    monkeypatch.setattr(settings, "MAX_UPLOAD_BYTES", 100)
    assert upload(client, data=PDF_BYTES)["status_code"] == 413


# --- get / list ---


def test_get_unknown_document_returns_404(client: TestClient) -> None:
    assert client.get("/api/v1/documents/does-not-exist").status_code == 404


def test_list_filters_by_status(client: TestClient, holder: PipelineHolder) -> None:
    upload(client)
    holder.raw = {**GOOD_RAW, "issue_date": None}
    upload(client)

    all_docs = client.get("/api/v1/documents").json()
    review = client.get("/api/v1/documents", params={"status": "NEEDS_REVIEW"}).json()

    assert len(all_docs) == 2
    assert [doc["status"] for doc in review] == ["NEEDS_REVIEW"]


# --- approve ---


def approve(client: TestClient, document_id: str, **overrides: object) -> dict:
    """承認 API を呼び、ステータスコードと JSON を返す。"""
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
    expected = storage / "APPROVED" / "通知書" / "2026-04-01_○○市長_通知書_市総第12号.pdf"
    assert Path(body["destination_path"]) == expected
    assert expected.is_file()
    assert not Path(uploaded["destination_path"]).exists()


def test_approve_with_correction_sets_manual_flag(client: TestClient, holder: PipelineHolder) -> None:
    holder.raw = {**GOOD_RAW, "issue_date": None}
    uploaded = upload(client)["json"]
    assert uploaded["status"] == "NEEDS_REVIEW"

    result = approve(client, uploaded["document_id"], issue_date="2026-04-01")

    assert result["status_code"] == 200
    assert result["json"]["is_manually_corrected"] is True
    assert result["json"]["metadata"]["issue_date"] == "2026-04-01"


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


# --- 既存DBへの列追加 ---


def test_missing_columns_are_added_to_existing_table(tmp_path: Path) -> None:
    engine = create_engine(f"sqlite:///{(tmp_path / 'old.db').as_posix()}")
    with engine.begin() as connection:
        connection.execute(
            text(
                "CREATE TABLE documents (document_id VARCHAR(36) PRIMARY KEY, filename VARCHAR(255) NOT NULL, "
                "status VARCHAR(32) NOT NULL, document_type VARCHAR(64), issue_date VARCHAR(10), "
                "document_number VARCHAR(255), sender VARCHAR(255), recipient VARCHAR(255), "
                "confidence_score FLOAT NOT NULL, needs_review BOOLEAN NOT NULL, destination_path TEXT, "
                "is_manually_corrected BOOLEAN NOT NULL, error_message TEXT, "
                "created_at DATETIME NOT NULL, updated_at DATETIME NOT NULL)"
            )
        )

    init_db(engine)

    columns = {column["name"] for column in inspect(engine).get_columns("documents")}
    assert {"uploaded_by", "approved_by", "approved_at"} <= columns
    # 2回目は何も追加しない。
    assert add_missing_nullable_columns(engine) == []
    engine.dispose()


def test_upload_passes_validated_content_type_to_ocr(client: TestClient, holder: PipelineHolder) -> None:
    upload(client, name="scan.png", data=PNG_BYTES, content_type="application/octet-stream")
    assert holder.ocr.content_types == ["image/png"]
