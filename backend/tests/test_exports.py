"""出力機能（P2-07）：文書台帳 CSV・ZIP・/approved API・API トークンのテスト。"""

import csv
import io
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.models.api_token import ApiToken
from app.models.audit_log import AuditAction, AuditLog
from app.models.document import DocumentRecord
from app.models.user import UserRole
from app.services.export_service import MISSING_LIST_NAME, sanitize_csv_cell
from tests.conftest import UserFactory, login
from tests.fakes import GOOD_RAW
from tests.test_documents_api import (  # noqa: F401  （fixture を共有する）
    APPROVER,
    REGISTRAR,
    PipelineHolder,
    client,
    holder,
    upload,
)

ADMIN = "admin"


def approve_new(client: TestClient, name: str = "scan.pdf", **overrides: object) -> str:
    """登録担当で登録し、承認者が overrides の値で承認した文書の ID を返す。"""
    document_id = upload(client, name=name)["json"]["document_id"]
    login(client, APPROVER)
    payload = {**GOOD_RAW, "confidence_score": 0.9, "needs_review": False, **overrides}
    response = client.post(f"/api/v1/documents/{document_id}/approve", json=payload)
    assert response.status_code == 200, response.text
    return document_id


def audit_actions(session_factory: sessionmaker[Session], action: AuditAction) -> list[AuditLog]:
    with session_factory() as db:
        return list(db.scalars(select(AuditLog).where(AuditLog.action == action.value)).all())


@pytest.fixture()
def admin(make_user: UserFactory) -> str:
    make_user(ADMIN, UserRole.ADMIN)
    return ADMIN


# --- CSV の無害化 ---


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("=SUM(A1:A2)", "'=SUM(A1:A2)"),
        ("+81", "'+81"),
        ("-1", "'-1"),
        ("@cmd", "'@cmd"),
        ("\tx", "'\tx"),
        ("\rx", "'\rx"),
        ("みなと市", "みなと市"),
        ("a=b", "a=b"),
        (None, ""),
        (0.9, "0.9"),
    ],
)
def test_sanitize_csv_cell(value: object, expected: str) -> None:
    assert sanitize_csv_cell(value) == expected


# --- 文書台帳 CSV ---


def test_ledger_csv_has_bom_header_and_only_approved_documents(
    client: TestClient, session_factory: sessionmaker[Session]
) -> None:
    approved_id = approve_new(client, sender="=HYPERLINK(\"http://example.invalid\")")
    upload(client, name="pending.pdf")  # 承認待ちは台帳に入れない
    login(client, APPROVER)

    response = client.get("/api/v1/exports/ledger.csv")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/csv")
    assert "attachment;" in response.headers["content-disposition"]
    assert response.content.startswith(b"\xef\xbb\xbf")
    rows = list(csv.reader(io.StringIO(response.content.decode("utf-8-sig"))))
    assert rows[0][:3] == ["文書ID", "文書種別", "発行日"]
    assert len(rows) == 2
    row = dict(zip(rows[0], rows[1]))
    assert row["文書ID"] == approved_id
    assert row["差出人"] == "'=HYPERLINK(\"http://example.invalid\")"
    assert row["保存先"].startswith("APPROVED/通知書/")
    assert row["登録者"] == REGISTRAR and row["承認者"] == APPROVER
    assert row["人手修正"] == "あり"
    logs = audit_actions(session_factory, AuditAction.EXPORTED)
    assert logs[-1].detail["format"] == "ledger_csv" and logs[-1].detail["count"] == 1


def test_ledger_csv_filters_by_type_and_issue_date(client: TestClient) -> None:
    approve_new(client, name="a.pdf")
    approve_new(client, name="b.pdf", document_type="請求書", issue_date="2025-01-10")
    login(client, APPROVER)

    def ids(params: dict[str, str]) -> int:
        text = client.get("/api/v1/exports/ledger.csv", params=params).content.decode("utf-8-sig")
        return len(list(csv.reader(io.StringIO(text)))) - 1

    assert ids({}) == 2
    assert ids({"document_type": "請求書"}) == 1
    assert ids({"date_from": "2026-01-01"}) == 1
    assert ids({"date_to": "2025-12-31", "document_type": "通知書"}) == 0


def test_exports_are_for_approvers_and_admins(client: TestClient, admin: str) -> None:
    approve_new(client)
    login(client, REGISTRAR)
    assert client.get("/api/v1/exports/ledger.csv").status_code == 403
    assert client.get("/api/v1/exports/approved.zip").status_code == 403
    login(client, admin)
    assert client.get("/api/v1/exports/ledger.csv").status_code == 200


# --- ZIP ---


def test_zip_contains_files_by_type_with_utf8_names(
    client: TestClient, storage: Path, session_factory: sessionmaker[Session]
) -> None:
    first = approve_new(client, name="a.pdf")
    approve_new(client, name="b.pdf", document_type="請求書")
    login(client, APPROVER)

    response = client.get("/api/v1/exports/approved.zip")

    assert response.status_code == 200
    archive = zipfile.ZipFile(io.BytesIO(response.content))
    names = sorted(archive.namelist())
    assert names == [
        "請求書/2026-04-01_○○市_請求書_市総第12号.pdf",
        "通知書/2026-04-01_○○市_通知書_市総第12号.pdf",
    ]
    for info in archive.infolist():
        assert info.flag_bits & 0x800  # UTF-8 のファイル名フラグ
    with session_factory() as db:
        stored = Path(db.get(DocumentRecord, first).destination_path).read_bytes()
    assert archive.read("通知書/2026-04-01_○○市_通知書_市総第12号.pdf") == stored
    assert audit_actions(session_factory, AuditAction.EXPORTED)[-1].detail["format"] == "approved_zip"


def test_zip_lists_missing_files_instead_of_failing(
    client: TestClient, session_factory: sessionmaker[Session]
) -> None:
    document_id = approve_new(client)
    with session_factory() as db:
        Path(db.get(DocumentRecord, document_id).destination_path).unlink()
    login(client, APPROVER)

    archive = zipfile.ZipFile(io.BytesIO(client.get("/api/v1/exports/approved.zip").content))

    assert archive.namelist() == [MISSING_LIST_NAME]
    assert document_id in archive.read(MISSING_LIST_NAME).decode("utf-8")


# --- API トークンと /approved ---


def issue(client: TestClient, admin: str, name: str = "連携テスト") -> dict:
    login(client, admin)
    response = client.post("/api/v1/api-tokens", json={"name": name})
    assert response.status_code == 201
    return response.json()


def test_token_is_shown_once_and_only_hash_is_stored(
    client: TestClient, admin: str, session_factory: sessionmaker[Session]
) -> None:
    created = issue(client, admin)

    assert created["token"].startswith("sdn_")
    assert created["token_prefix"] == created["token"][:12]
    listed = client.get("/api/v1/api-tokens").json()
    assert "token" not in listed[0]
    with session_factory() as db:
        stored = db.scalars(select(ApiToken)).one()
        assert stored.token_hash != created["token"]
        assert created["token"] not in (stored.token_hash, stored.token_prefix)
    assert audit_actions(session_factory, AuditAction.TOKEN_CREATED)[0].detail["name"] == "連携テスト"


def test_bearer_token_reads_approved_documents_and_is_audited(
    client: TestClient, admin: str, session_factory: sessionmaker[Session]
) -> None:
    document_id = approve_new(client)
    pending_id = upload(client, name="pending.pdf")["json"]["document_id"]
    token = issue(client, admin)["token"]
    client.cookies.clear()
    headers = {"Authorization": f"Bearer {token}"}

    listed = client.get("/api/v1/approved", headers=headers)
    assert listed.status_code == 200
    assert [item["document_id"] for item in listed.json()] == [document_id]
    assert listed.json()[0]["destination_path"].startswith("APPROVED/")
    assert client.get(f"/api/v1/approved/{document_id}", headers=headers).status_code == 200
    assert client.get(f"/api/v1/approved/{pending_id}", headers=headers).status_code == 404

    file_response = client.get(f"/api/v1/approved/{document_id}/file", headers=headers)
    assert file_response.status_code == 200
    assert "attachment" in file_response.headers["content-disposition"]

    viewed = audit_actions(session_factory, AuditAction.FILE_VIEWED)[-1]
    assert viewed.actor_id is None
    assert viewed.detail["via"] == "api_token"
    with session_factory() as db:
        assert db.scalars(select(ApiToken)).one().last_used_at is not None


def test_invalid_or_revoked_token_is_rejected(client: TestClient, admin: str) -> None:
    approve_new(client)
    created = issue(client, admin)
    client.cookies.clear()
    assert client.get("/api/v1/approved", headers={"Authorization": "Bearer sdn_wrong"}).status_code == 401

    login(client, admin)
    revoked = client.post(f"/api/v1/api-tokens/{created['id']}/revoke")
    assert revoked.status_code == 200 and revoked.json()["revoked_at"] is not None
    client.cookies.clear()
    response = client.get("/api/v1/approved", headers={"Authorization": f"Bearer {created['token']}"})
    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"


def test_approved_api_with_session_is_for_approvers(client: TestClient, admin: str) -> None:
    approve_new(client)
    login(client, APPROVER)
    assert client.get("/api/v1/approved").status_code == 200
    login(client, REGISTRAR)
    assert client.get("/api/v1/approved").status_code == 403
    client.cookies.clear()
    assert client.get("/api/v1/approved").status_code == 401


def test_token_management_is_admin_only(client: TestClient) -> None:
    login(client, APPROVER)
    assert client.post("/api/v1/api-tokens", json={"name": "x"}).status_code == 403
    assert client.get("/api/v1/api-tokens").status_code == 403
