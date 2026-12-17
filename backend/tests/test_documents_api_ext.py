"""P2-03 で追加した文書 API（/file・/metadata・/destination-preview・/approve-bulk）と /health・/system/info のテスト。"""

from pathlib import Path
from typing import Iterator
from urllib.parse import quote

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.core.database import get_db
from app.main import app
from app.models.audit_log import AuditAction, AuditLog
from app.models.document import DocumentRecord
from app.models.user import User, UserRole
from tests.conftest import UserFactory, login
from tests.fakes import GOOD_RAW, PDF_BYTES
from tests.test_documents_api import (  # noqa: F401  （fixture を共有する）
    APPROVER,
    REGISTRAR,
    PipelineHolder,
    client,
    holder,
    upload,
)

DRAFT = {
    "document_type": "通知書",
    "issue_date": "2026-04-01",
    "document_number": "市総第12号",
    "sender": "○○市",
    "recipient": "△△株式会社",
}


def audit_rows(session_factory: sessionmaker[Session], document_id: str, action: AuditAction) -> list[AuditLog]:
    with session_factory() as db:
        return list(
            db.scalars(
                select(AuditLog).where(
                    AuditLog.document_id == document_id, AuditLog.action == action.value
                )
            ).all()
        )


def uploaded_id(client: TestClient, name: str = "スキャン 1.pdf") -> str:
    """登録担当としてアップロードし、解析済みの文書 ID を返す。"""
    return upload(client, name=name)["json"]["document_id"]


# --- GET /{id}/file ---


def test_file_is_returned_inline_with_safe_headers_and_audited(
    client: TestClient, session_factory: sessionmaker[Session]
) -> None:
    document_id = uploaded_id(client)
    login(client, APPROVER)

    response = client.get(f"/api/v1/documents/{document_id}/file")

    assert response.status_code == 200
    assert response.content == PDF_BYTES
    assert response.headers["content-type"] == "application/pdf"
    disposition = response.headers["content-disposition"]
    assert disposition.startswith("inline; ")
    assert f"filename*=UTF-8''{quote('スキャン 1.pdf', safe='')}" in disposition
    assert 'filename="____ 1.pdf"' in disposition
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["cache-control"] == "no-store"
    assert len(audit_rows(session_factory, document_id, AuditAction.FILE_VIEWED)) == 1


def test_file_requires_login(client: TestClient) -> None:
    document_id = uploaded_id(client)
    client.cookies.clear()
    assert client.get(f"/api/v1/documents/{document_id}/file").status_code == 401


def test_file_outside_storage_is_not_returned(
    client: TestClient, session_factory: sessionmaker[Session], tmp_path: Path
) -> None:
    """DB のパスが保存ルートの外を指していたら返さない（内部パスも応答に出さない）。"""
    secret = tmp_path / "secret.pdf"
    secret.write_bytes(PDF_BYTES)
    document_id = uploaded_id(client)
    with session_factory() as db:
        db.get(DocumentRecord, document_id).destination_path = secret.as_posix()
        db.commit()

    response = client.get(f"/api/v1/documents/{document_id}/file")

    assert response.status_code == 404
    assert str(tmp_path) not in response.text


def test_missing_file_returns_404(client: TestClient) -> None:
    body = upload(client)["json"]
    Path(body["destination_path"]).unlink()
    assert client.get(f"/api/v1/documents/{body['document_id']}/file").status_code == 404
    assert client.get("/api/v1/documents/unknown/file").status_code == 404


def test_approved_file_uses_standardized_name(client: TestClient) -> None:
    document_id = uploaded_id(client)
    login(client, APPROVER)
    payload = {**GOOD_RAW, "confidence_score": 0.9, "needs_review": False}
    assert client.post(f"/api/v1/documents/{document_id}/approve", json=payload).status_code == 200

    response = client.get(f"/api/v1/documents/{document_id}/file")

    assert response.status_code == 200
    expected = quote("2026-04-01_○○市_通知書_市総第12号.pdf", safe="")
    assert expected in response.headers["content-disposition"]


# --- PATCH /{id}/metadata ---


def test_draft_updates_fields_keeps_status_and_records_diff(
    client: TestClient, session_factory: sessionmaker[Session]
) -> None:
    document_id = uploaded_id(client)
    login(client, APPROVER)

    response = client.patch(
        f"/api/v1/documents/{document_id}/metadata",
        json={**DRAFT, "recipient": "△△株式会社総務部", "document_number": "  "},
    )

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "AWAITING_APPROVAL"
    assert body["metadata"]["recipient"] == "△△株式会社総務部"
    assert body["metadata"]["document_number"] is None
    logs = audit_rows(session_factory, document_id, AuditAction.METADATA_UPDATED)
    assert len(logs) == 1
    assert logs[0].detail == {
        "changes": {
            "document_number": {"before": "市総第12号", "after": None},
            "recipient": {"before": "△△株式会社", "after": "△△株式会社総務部"},
        }
    }
    with session_factory() as db:
        record = db.get(DocumentRecord, document_id)
        # AI 抽出値のスナップショットは変えない（承認時の修正判定に使う）。
        assert record.ai_extracted["recipient"] == "△△株式会社"


def test_draft_without_changes_is_not_audited(
    client: TestClient, session_factory: sessionmaker[Session]
) -> None:
    document_id = uploaded_id(client)
    login(client, APPROVER)
    assert client.patch(f"/api/v1/documents/{document_id}/metadata", json=DRAFT).status_code == 200
    assert audit_rows(session_factory, document_id, AuditAction.METADATA_UPDATED) == []


def test_draft_rejects_invalid_date(client: TestClient) -> None:
    document_id = uploaded_id(client)
    login(client, APPROVER)
    response = client.patch(
        f"/api/v1/documents/{document_id}/metadata", json={**DRAFT, "issue_date": "令和8年4月1日"}
    )
    assert response.status_code == 422


def test_draft_is_only_for_approvers_and_open_documents(client: TestClient) -> None:
    document_id = uploaded_id(client)
    # 登録担当は下書き保存できない。
    assert client.patch(f"/api/v1/documents/{document_id}/metadata", json=DRAFT).status_code == 403

    login(client, APPROVER)
    payload = {**GOOD_RAW, "confidence_score": 0.9, "needs_review": False}
    assert client.post(f"/api/v1/documents/{document_id}/approve", json=payload).status_code == 200
    # 承認済みは修正できない。
    assert client.patch(f"/api/v1/documents/{document_id}/metadata", json=DRAFT).status_code == 409


def promote_to_approver(session_factory: sessionmaker[Session], username: str) -> None:
    """登録担当を承認者に変える（自分で登録した文書を承認しようとする状況を作る）。"""
    with session_factory() as db:
        user = db.scalars(select(User).where(User.username == username)).one()
        user.role = UserRole.APPROVER.value
        db.commit()


def test_draft_on_own_document_is_forbidden(
    client: TestClient, session_factory: sessionmaker[Session]
) -> None:
    document_id = uploaded_id(client)
    promote_to_approver(session_factory, REGISTRAR)
    login(client, REGISTRAR)

    response = client.patch(f"/api/v1/documents/{document_id}/metadata", json=DRAFT)

    assert response.status_code == 403


def test_approving_draft_values_counts_as_manual_correction(client: TestClient) -> None:
    document_id = uploaded_id(client)
    login(client, APPROVER)
    edited = {**DRAFT, "recipient": "△△株式会社総務部"}
    client.patch(f"/api/v1/documents/{document_id}/metadata", json=edited)

    response = client.post(
        f"/api/v1/documents/{document_id}/approve",
        json={**edited, "confidence_score": 0.9, "needs_review": False},
    )

    assert response.json()["is_manually_corrected"] is True


# --- POST /{id}/destination-preview ---


def test_preview_returns_standard_name_and_relative_path(client: TestClient, storage: Path) -> None:
    document_id = uploaded_id(client, name="scan.PDF")
    login(client, APPROVER)

    body = client.post(f"/api/v1/documents/{document_id}/destination-preview", json=DRAFT).json()

    assert body == {
        "standardized_filename": "2026-04-01_○○市_通知書_市総第12号.pdf",
        "destination_path": "APPROVED/通知書/2026-04-01_○○市_通知書_市総第12号.pdf",
        "name_conflict": False,
        "can_approve": True,
        "missing_fields": [],
    }
    # プレビューではファイルを動かさない。
    assert not (storage / "APPROVED").exists()


def test_preview_reports_missing_fields_and_conflicts(client: TestClient, storage: Path) -> None:
    document_id = uploaded_id(client)
    login(client, APPROVER)
    missing = client.post(
        f"/api/v1/documents/{document_id}/destination-preview",
        json={**DRAFT, "issue_date": None, "document_type": ""},
    ).json()
    assert missing["can_approve"] is False
    assert missing["missing_fields"] == ["document_type", "issue_date"]
    assert missing["destination_path"] == "APPROVED/未分類/不明_○○市_不明_市総第12号.pdf"

    existing = storage / "APPROVED" / "通知書" / "2026-04-01_○○市_通知書_市総第12号.pdf"
    existing.parent.mkdir(parents=True)
    existing.write_bytes(b"x")
    conflict = client.post(f"/api/v1/documents/{document_id}/destination-preview", json=DRAFT).json()
    assert conflict["name_conflict"] is True


def test_preview_sanitizes_traversal(client: TestClient) -> None:
    document_id = uploaded_id(client)
    login(client, APPROVER)
    body = client.post(
        f"/api/v1/documents/{document_id}/destination-preview",
        json={**DRAFT, "document_type": "../../etc", "sender": "../x"},
    ).json()
    assert body["destination_path"].startswith("APPROVED/")
    assert ".." not in Path(body["destination_path"]).parts


def test_preview_is_for_approvers_only(client: TestClient) -> None:
    document_id = uploaded_id(client)
    response = client.post(f"/api/v1/documents/{document_id}/destination-preview", json=DRAFT)
    assert response.status_code == 403


# --- POST /approve-bulk ---


def test_bulk_approve_only_awaiting_approval_and_reports_each_result(
    client: TestClient, holder: PipelineHolder, storage: Path
) -> None:
    first = uploaded_id(client, "a.pdf")
    second = uploaded_id(client, "b.pdf")
    holder.raw = {**GOOD_RAW, "document_type": None}
    review = uploaded_id(client, "c.pdf")
    login(client, APPROVER)

    response = client.post(
        "/api/v1/documents/approve-bulk",
        json={"document_ids": [first, review, "unknown", second, first]},
    )

    assert response.status_code == 200
    body = response.json()
    assert body["succeeded"] == [first, second]
    assert [(item["document_id"], item["code"]) for item in body["failed"]] == [
        (review, "NOT_AWAITING_APPROVAL"),
        ("unknown", "NOT_FOUND"),
    ]
    assert client.get(f"/api/v1/documents/{first}").json()["status"] == "APPROVED"
    assert client.get(f"/api/v1/documents/{review}").json()["status"] == "NEEDS_REVIEW"
    approved_files = sorted(path.name for path in (storage / "APPROVED" / "通知書").iterdir())
    assert approved_files == [
        "2026-04-01_○○市_通知書_市総第12号.pdf",
        "2026-04-01_○○市_通知書_市総第12号_1.pdf",
    ]


def test_bulk_approve_applies_segregation_of_duties_per_document(
    client: TestClient, session_factory: sessionmaker[Session], make_user: UserFactory
) -> None:
    make_user("registrar2", UserRole.REGISTRAR)
    own = uploaded_id(client)
    login(client, "registrar2")
    others = client.post(
        "/api/v1/documents/upload", files={"file": ("d.pdf", PDF_BYTES, "application/pdf")}
    ).json()["document_id"]
    client.run_queue()  # type: ignore[attr-defined]
    promote_to_approver(session_factory, REGISTRAR)
    login(client, REGISTRAR)

    body = client.post("/api/v1/documents/approve-bulk", json={"document_ids": [own, others]}).json()

    assert body["succeeded"] == [others]
    assert body["failed"][0]["document_id"] == own
    assert body["failed"][0]["code"] == "SEGREGATION_OF_DUTIES"


def test_bulk_approve_uses_draft_values(client: TestClient) -> None:
    document_id = uploaded_id(client)
    login(client, APPROVER)
    client.patch(
        f"/api/v1/documents/{document_id}/metadata",
        json={**DRAFT, "recipient": "△△株式会社総務部"},
    )

    body = client.post("/api/v1/documents/approve-bulk", json={"document_ids": [document_id]}).json()

    assert body["succeeded"] == [document_id]
    approved = client.get(f"/api/v1/documents/{document_id}").json()
    assert approved["metadata"]["recipient"] == "△△株式会社総務部"
    assert approved["is_manually_corrected"] is True


@pytest.mark.parametrize("payload", [{"document_ids": []}, {}, {"document_ids": ["x"] * 101}])
def test_bulk_approve_validates_request(client: TestClient, payload: dict) -> None:
    login(client, APPROVER)
    assert client.post("/api/v1/documents/approve-bulk", json=payload).status_code == 422


def test_bulk_approve_is_for_approvers_only(client: TestClient) -> None:
    document_id = uploaded_id(client)
    response = client.post("/api/v1/documents/approve-bulk", json={"document_ids": [document_id]})
    assert response.status_code == 403


# --- /health・/system/info ---


def test_health_needs_no_login(app_client: TestClient) -> None:
    response = app_client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_health_returns_503_when_db_fails(app_client: TestClient) -> None:
    class BrokenSession:
        def execute(self, *_: object) -> None:
            raise RuntimeError("db down at /var/lib/secret")

    def broken_db() -> Iterator[BrokenSession]:
        yield BrokenSession()

    app.dependency_overrides[get_db] = broken_db
    response = app_client.get("/health")

    assert response.status_code == 503
    assert response.json() == {"status": "error"}


def test_system_info_requires_login_and_hides_internal_urls(client: TestClient) -> None:
    body = client.get("/api/v1/system/info").json()

    assert body["version"] == "0.3.0"
    assert body["ocr_engine"]
    assert body["ollama_model"]
    assert body["slm_fields_mode"] in {"rules", "full"}
    assert body["queue_pending"] == 0
    assert body["max_upload_mb"] == 20
    assert body["gpu_in_use"] is None
    assert "http" not in str(body)

    client.cookies.clear()
    assert client.get("/api/v1/system/info").status_code == 401


# --- P2-05：一覧用の表示名・日時とステータス別件数 ---


def test_response_includes_display_names_and_timestamps(client: TestClient) -> None:
    body = upload(client)["json"]
    assert body["uploaded_by_name"] == REGISTRAR
    assert body["approved_by_name"] is None
    assert body["created_at"] is not None and body["updated_at"] is not None
    # SQLite でも UTC であることが分かる形（+00:00 付き）で返す。
    assert body["created_at"].endswith(("+00:00", "Z"))

    login(client, APPROVER)
    payload = {**GOOD_RAW, "confidence_score": 0.9, "needs_review": False}
    approved = client.post(f"/api/v1/documents/{body['document_id']}/approve", json=payload).json()
    assert approved["approved_by_name"] == APPROVER
    listed = client.get("/api/v1/documents").json()
    assert listed[0]["uploaded_by_name"] == REGISTRAR


def test_status_counts_include_zero_statuses(client: TestClient, holder: PipelineHolder) -> None:
    upload(client)
    upload(client)
    holder.raw = {**GOOD_RAW, "document_type": None}
    upload(client)

    body = client.get("/api/v1/documents/status-counts").json()

    assert body["total"] == 3
    assert body["counts"] == {
        "PENDING": 0,
        "AWAITING_APPROVAL": 2,
        "NEEDS_REVIEW": 1,
        "APPROVED": 0,
        "FAILED": 0,
    }
    client.cookies.clear()
    assert client.get("/api/v1/documents/status-counts").status_code == 401


# --- P2-11：GPU 利用の有無（Ollama の /api/ps） ---

from app.core.config import settings  # noqa: E402
from app.services import gpu_service  # noqa: E402


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ({"models": [{"name": "llama3", "size": 5_000, "size_vram": 5_000}]}, True),
        ({"models": [{"name": "llama3", "size": 5_000, "size_vram": 0}]}, False),
        ({"models": []}, None),
        ({}, None),
        ("not json object", None),
        ({"models": [{"name": "x"}]}, None),
    ],
)
def test_gpu_in_use_is_judged_from_size_vram(body: object, expected: object) -> None:
    assert gpu_service.gpu_in_use_from_ps(body) is expected


def test_system_info_reports_gpu_from_ollama(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_detect() -> bool:
        return True

    monkeypatch.setattr("app.api.v1.endpoints.system.detect_gpu_in_use", fake_detect)
    monkeypatch.setattr(settings, "GPU_ENABLED", True)

    body = client.get("/api/v1/system/info").json()

    assert body["gpu_in_use"] is True
    assert body["gpu_configured"] is True


def test_detect_gpu_returns_none_when_ollama_is_unreachable() -> None:
    import asyncio

    import httpx

    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    async def run() -> object:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http_client:
            return await gpu_service.detect_gpu_in_use(http_client)

    assert asyncio.run(run()) is None
