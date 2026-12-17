"""職務分離・権限・二重承認防止・監査ログのテスト。"""

from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.api.v1.endpoints import documents as documents_endpoint
from app.main import app
from app.models.audit_log import AuditAction, AuditLog, AuditLogAppendOnlyError
from app.models.document import DocumentRecord
from app.models.user import User, UserRole
from app.services.audit_service import record_audit
from app.services.pipeline_service import (
    DocumentPipelineService,
    FileMoveError,
    get_pipeline_service,
)
from app.services.validation_service import ValidationService
from tests.conftest import UserFactory, login
from tests.fakes import GOOD_RAW, PDF_BYTES, FakeOcr, FakeSlm


@pytest.fixture()
def client(
    storage: Path, app_client: TestClient, make_user: UserFactory, run_queue: Callable[[], None]
) -> TestClient:
    """登録担当・承認者・管理者を用意し、偽 OCR・偽 SLM のパイプラインを使う TestClient。"""
    make_user("registrar", UserRole.REGISTRAR)
    make_user("approver", UserRole.APPROVER)
    make_user("admin", UserRole.ADMIN)
    app.dependency_overrides[get_pipeline_service] = lambda: DocumentPipelineService(
        ocr_engine=FakeOcr(),
        slm_service=FakeSlm(GOOD_RAW),
        validation_service=ValidationService(confidence_threshold=0.85),
    )
    app_client.run_queue = run_queue  # type: ignore[attr-defined]
    return app_client


def upload_as(client: TestClient, username: str = "registrar") -> dict:
    login(client, username)
    response = client.post(
        "/api/v1/documents/upload", files={"file": ("scan.pdf", PDF_BYTES, "application/pdf")}
    )
    assert response.status_code == 202, response.text
    client.run_queue()  # type: ignore[attr-defined]
    return client.get(f"/api/v1/documents/{response.json()['document_id']}").json()


def approve_as(client: TestClient, document_id: str, username: str = "approver", **overrides: object) -> int:
    login(client, username)
    payload = {**GOOD_RAW, "confidence_score": 0.9, "needs_review": False, **overrides}
    return client.post(f"/api/v1/documents/{document_id}/approve", json=payload).status_code


def audit_actions(session_factory: sessionmaker[Session], document_id: str) -> list[str]:
    with session_factory() as db:
        logs = db.scalars(
            select(AuditLog).where(AuditLog.document_id == document_id).order_by(AuditLog.id)
        ).all()
        return [log.action for log in logs]


# --- 権限 ---


def test_documents_require_login(client: TestClient) -> None:
    assert client.get("/api/v1/documents").status_code == 401
    assert client.get("/api/v1/documents/any").status_code == 401


@pytest.mark.parametrize("username", ["approver", "admin"])
def test_only_registrar_can_upload(client: TestClient, username: str) -> None:
    login(client, username)
    response = client.post(
        "/api/v1/documents/upload", files={"file": ("scan.pdf", PDF_BYTES, "application/pdf")}
    )
    assert response.status_code == 403


@pytest.mark.parametrize("username", ["registrar", "admin"])
def test_only_approver_can_approve(client: TestClient, username: str) -> None:
    document_id = upload_as(client)["document_id"]
    assert approve_as(client, document_id, username) == 403


def test_any_logged_in_user_can_read_documents(client: TestClient) -> None:
    document_id = upload_as(client)["document_id"]
    for username in ("registrar", "approver", "admin"):
        login(client, username)
        assert client.get(f"/api/v1/documents/{document_id}").status_code == 200


# --- 職務分離 ---


def test_uploader_cannot_approve_own_document(
    client: TestClient, session_factory: sessionmaker[Session]
) -> None:
    uploaded = upload_as(client)
    # 登録担当が後から承認者になっても、自分の登録した文書は承認できない。
    with session_factory() as db:
        user = db.scalars(select(User).where(User.username == "registrar")).one()
        user.role = UserRole.APPROVER.value
        db.commit()

    login(client, "registrar")
    payload = {**GOOD_RAW, "confidence_score": 0.9, "needs_review": False}
    response = client.post(f"/api/v1/documents/{uploaded['document_id']}/approve", json=payload)

    assert response.status_code == 403
    assert "自分で登録した文書" in response.json()["detail"]
    assert Path(uploaded["destination_path"]).is_file()


def test_upload_records_uploader_and_approval_records_approver(
    client: TestClient, session_factory: sessionmaker[Session]
) -> None:
    document_id = upload_as(client)["document_id"]
    assert approve_as(client, document_id) == 200

    with session_factory() as db:
        record = db.get(DocumentRecord, document_id)
        registrar = db.scalars(select(User).where(User.username == "registrar")).one()
        approver = db.scalars(select(User).where(User.username == "approver")).one()
        assert record.uploaded_by == registrar.id
        assert record.approved_by == approver.id
        assert record.approved_at is not None


# --- 二重承認の防止 ---


def test_claim_succeeds_only_once(client: TestClient, session_factory: sessionmaker[Session]) -> None:
    document_id = upload_as(client)["document_id"]
    with session_factory() as db:
        approver = db.scalars(select(User).where(User.username == "approver")).one()
        first = documents_endpoint._claim_for_approval(db, document_id, "AWAITING_APPROVAL", approver.id)
        second = documents_endpoint._claim_for_approval(db, document_id, "AWAITING_APPROVAL", approver.id)
    assert (first, second) == (True, False)


def test_status_changed_by_someone_else_returns_409(
    client: TestClient, session_factory: sessionmaker[Session]
) -> None:
    """読み込んだ後に別の承認者が先に承認した場合（条件付き UPDATE が 0 件）は 409。"""
    document_id = upload_as(client)["document_id"]
    original_claim = documents_endpoint._claim_for_approval

    def claim_after_other_approver(db: Session, doc_id: str, expected: str, approver_id: str) -> bool:
        assert original_claim(db, doc_id, expected, approver_id)  # 先に誰かが確保した
        return original_claim(db, doc_id, expected, approver_id)

    documents_endpoint._claim_for_approval = claim_after_other_approver  # type: ignore[assignment]
    try:
        assert approve_as(client, document_id) == 409
    finally:
        documents_endpoint._claim_for_approval = original_claim  # type: ignore[assignment]


def test_failed_move_releases_claim(
    client: TestClient, session_factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    uploaded = upload_as(client)

    async def broken_move(self: DocumentPipelineService, **_: object) -> str:
        raise FileMoveError("disk full")

    monkeypatch.setattr(DocumentPipelineService, "approve_and_move_document", broken_move)
    assert approve_as(client, uploaded["document_id"]) == 500

    with session_factory() as db:
        record = db.get(DocumentRecord, uploaded["document_id"])
        assert record.status == "AWAITING_APPROVAL"
        assert record.approved_by is None
        assert record.approved_at is None
    assert "APPROVED" not in audit_actions(session_factory, uploaded["document_id"])


# --- 人手修正の判定 ---


def test_manual_correction_compares_with_ai_snapshot(
    client: TestClient, session_factory: sessionmaker[Session]
) -> None:
    """レコードの値が下書きで変わっていても、AI 抽出値どおりに承認すれば修正なし。"""
    document_id = upload_as(client)["document_id"]
    with session_factory() as db:
        record = db.get(DocumentRecord, document_id)
        assert record.ai_extracted["sender"] == "○○市"
        record.sender = "下書きで変えた値"
        db.commit()

    assert approve_as(client, document_id) == 200
    with session_factory() as db:
        assert db.get(DocumentRecord, document_id).is_manually_corrected is False


def test_correction_is_recorded_with_before_and_after(
    client: TestClient, session_factory: sessionmaker[Session]
) -> None:
    document_id = upload_as(client)["document_id"]
    assert approve_as(client, document_id, recipient="△△株式会社総務部") == 200

    with session_factory() as db:
        record = db.get(DocumentRecord, document_id)
        assert record.is_manually_corrected is True
        approved = db.scalars(
            select(AuditLog).where(
                AuditLog.document_id == document_id, AuditLog.action == AuditAction.APPROVED.value
            )
        ).one()
        assert approved.detail["corrections"] == {
            "recipient": {"before": "△△株式会社", "after": "△△株式会社総務部"}
        }
        assert approved.detail["is_manually_corrected"] is True
        assert approved.detail["destination_path"] == record.destination_path
        assert approved.detail["uploaded_by"] == record.uploaded_by


# --- 監査ログ ---


def test_upload_and_approval_are_audited(client: TestClient, session_factory: sessionmaker[Session]) -> None:
    document_id = upload_as(client)["document_id"]
    approve_as(client, document_id)
    assert audit_actions(session_factory, document_id) == ["UPLOAD", "EXTRACTED", "APPROVED"]


def test_login_success_and_failure_are_audited(
    client: TestClient, session_factory: sessionmaker[Session]
) -> None:
    login(client, "registrar")
    login(client, "registrar", "wrong-password")
    login(client, "nobody", "wrong-password")

    with session_factory() as db:
        logs = db.scalars(select(AuditLog).order_by(AuditLog.id)).all()
        assert [log.action for log in logs] == ["LOGIN", "LOGIN_FAILED", "LOGIN_FAILED"]
        assert logs[1].actor_id == logs[0].actor_id
        assert logs[2].actor_id is None
        assert logs[2].detail == {"username": "nobody", "locked": False}
        # パスワードは記録しない。
        assert all("wrong-password" not in str(log.detail) for log in logs)


def test_user_management_is_audited(client: TestClient, session_factory: sessionmaker[Session]) -> None:
    login(client, "admin")
    created = client.post(
        "/api/v1/users",
        json={"username": "bob", "display_name": "Bob", "role": "REGISTRAR", "initial_password": "initial-password-1"},
    ).json()
    client.patch(f"/api/v1/users/{created['id']}", json={"role": "APPROVER"})
    client.post(f"/api/v1/users/{created['id']}/reset-password", json={"new_password": "another-password-1"})

    with session_factory() as db:
        logs = db.scalars(
            select(AuditLog).where(AuditLog.action.in_(["USER_CREATED", "USER_UPDATED"])).order_by(AuditLog.id)
        ).all()
        assert [log.action for log in logs] == ["USER_CREATED", "USER_UPDATED", "USER_UPDATED"]
        assert logs[1].detail["changes"] == {"role": {"before": "REGISTRAR", "after": "APPROVER"}}
        assert logs[2].detail == {"user_id": created["id"], "password_reset": True}


def test_audit_logs_are_append_only(session_factory: sessionmaker[Session]) -> None:
    with session_factory() as db:
        entry = record_audit(db, AuditAction.LOGIN)
        db.commit()
        entry.action = AuditAction.APPROVED.value
        with pytest.raises(AuditLogAppendOnlyError):
            db.commit()
        db.rollback()
        db.delete(entry)
        with pytest.raises(AuditLogAppendOnlyError):
            db.commit()


@pytest.mark.parametrize("username", ["registrar", "approver"])
def test_audit_log_api_is_admin_only(client: TestClient, username: str) -> None:
    login(client, username)
    assert client.get("/api/v1/audit-logs").status_code == 403


def test_audit_log_api_filters(client: TestClient) -> None:
    first = upload_as(client)["document_id"]
    upload_as(client)
    login(client, "admin")

    by_document = client.get("/api/v1/audit-logs", params={"document_id": first}).json()
    assert {log["action"] for log in by_document} == {"UPLOAD", "EXTRACTED"}
    # 画面で読めるよう、操作者の表示名と文書のファイル名を添える（AI 抽出はシステム処理なので null）。
    names = {log["action"]: log["actor_name"] for log in by_document}
    assert names == {"UPLOAD": "registrar", "EXTRACTED": None}
    assert {log["document_filename"] for log in by_document} == {"scan.pdf"}
    assert all(log["created_at"].endswith(("+00:00", "Z")) for log in by_document)

    uploads = client.get("/api/v1/audit-logs", params={"action": "UPLOAD"}).json()
    assert len(uploads) == 2

    future = (datetime.now(timezone.utc) + timedelta(days=1)).isoformat()
    assert client.get("/api/v1/audit-logs", params={"date_from": future}).json() == []
    past = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()
    assert len(client.get("/api/v1/audit-logs", params={"date_from": past, "limit": 3}).json()) == 3

    assert client.get("/api/v1/audit-logs", params={"action": "UNKNOWN"}).status_code == 422
    # 更新・削除の API はない。
    assert client.delete("/api/v1/audit-logs").status_code == 405
