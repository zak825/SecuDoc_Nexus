"""認証（ログイン・ロック・CSRF・初回パスワード変更）と利用者管理のテスト。"""

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import jwt
import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session, sessionmaker

from app import cli
from app.core import security
from app.core.config import settings
from app.core.security import (
    ACCESS_TOKEN_COOKIE,
    CSRF_COOKIE,
    CSRF_HEADER,
    create_access_token,
    decode_access_token,
    hash_password,
    verify_password,
)
from app.models.user import User, UserRole
from tests.conftest import DEFAULT_PASSWORD, UserFactory, login

NEW_PASSWORD = "brand-new-password-123"


# --- security ---


def test_password_hash_is_argon2_and_verifies() -> None:
    hashed = hash_password("secret-password-1")
    assert hashed.startswith("$argon2id$")
    assert verify_password("secret-password-1", hashed)
    assert not verify_password("wrong", hashed)
    assert not verify_password("secret-password-1", "not-a-hash")


def test_jwt_roundtrip_and_expiry() -> None:
    token = create_access_token("user-1")
    assert decode_access_token(token) == "user-1"

    expired = create_access_token("user-1", now=datetime.now(timezone.utc) - timedelta(hours=9))
    assert decode_access_token(expired) is None
    assert decode_access_token("garbage") is None


def test_jwt_signed_with_other_key_is_rejected() -> None:
    now = datetime.now(timezone.utc)
    forged = jwt.encode(
        {"sub": "user-1", "iat": now, "exp": now + timedelta(hours=1)}, "other-key-" * 8, algorithm="HS256"
    )
    assert decode_access_token(forged) is None


def test_jwt_secret_is_required_in_production(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "APP_ENV", "production")
    monkeypatch.setattr(settings, "JWT_SECRET", "")
    with pytest.raises(security.SecurityConfigurationError):
        security.get_jwt_secret()

    monkeypatch.setattr(settings, "JWT_SECRET", "configured-secret")
    assert security.get_jwt_secret() == "configured-secret"


# --- ログイン ---


def test_login_success_sets_secure_httponly_cookies(app_client: TestClient, make_user: UserFactory) -> None:
    make_user("alice", UserRole.APPROVER)
    response = login(app_client, "alice")

    assert response.status_code == 200
    assert response.json()["username"] == "alice"
    assert "password_hash" not in response.json()
    cookies = response.headers.get_list("set-cookie")
    access = next(c for c in cookies if c.startswith(f"{ACCESS_TOKEN_COOKIE}="))
    csrf = next(c for c in cookies if c.startswith(f"{CSRF_COOKIE}="))
    for cookie in (access, csrf):
        lowered = cookie.lower()
        assert "secure" in lowered
        assert "samesite=strict" in lowered
        assert "max-age=28800" in lowered
    assert "httponly" in access.lower()
    assert "httponly" not in csrf.lower()

    me = app_client.get("/api/v1/auth/me")
    assert me.status_code == 200
    assert me.json()["role"] == "APPROVER"


def test_login_is_case_insensitive_for_username(app_client: TestClient, make_user: UserFactory) -> None:
    make_user("Alice")
    assert login(app_client, "alice").status_code == 200


@pytest.mark.parametrize(("username", "password"), [("alice", "wrong-password"), ("nobody", DEFAULT_PASSWORD)])
def test_login_failure_returns_same_401(
    app_client: TestClient, make_user: UserFactory, username: str, password: str
) -> None:
    make_user("alice")
    response = login(app_client, username, password)

    assert response.status_code == 401
    assert response.json()["detail"] == "ユーザー名またはパスワードが正しくないか、アカウントがロックされています。"
    assert ACCESS_TOKEN_COOKIE not in app_client.cookies


def test_inactive_user_cannot_login(
    app_client: TestClient, make_user: UserFactory, session_factory: sessionmaker[Session]
) -> None:
    user = make_user("alice")
    with session_factory() as db:
        db.get(User, user.id).is_active = False
        db.commit()
    assert login(app_client, "alice").status_code == 401


def test_five_failures_lock_account_for_15_minutes(
    app_client: TestClient, make_user: UserFactory, session_factory: sessionmaker[Session]
) -> None:
    user = make_user("alice")
    for _ in range(4):
        assert login(app_client, "alice", "wrong-password").status_code == 401
    # 4回目までは正しいパスワードで入れる状態のまま（カウンタだけ増える）。
    with session_factory() as db:
        assert db.get(User, user.id).failed_login_count == 4

    assert login(app_client, "alice", "wrong-password").status_code == 401
    # 5回目の失敗でロックされ、正しいパスワードでも入れない。
    assert login(app_client, "alice").status_code == 401
    with session_factory() as db:
        locked = db.get(User, user.id)
        assert locked.is_locked()
        assert not locked.is_locked(datetime.now(timezone.utc) + timedelta(minutes=16))

    # ロック期限を過ぎたら入れる。
    with session_factory() as db:
        db.get(User, user.id).locked_until = datetime.now(timezone.utc) - timedelta(seconds=1)
        db.commit()
    assert login(app_client, "alice").status_code == 200


def test_success_resets_failure_count(
    app_client: TestClient, make_user: UserFactory, session_factory: sessionmaker[Session]
) -> None:
    user = make_user("alice")
    login(app_client, "alice", "wrong-password")
    assert login(app_client, "alice").status_code == 200
    with session_factory() as db:
        assert db.get(User, user.id).failed_login_count == 0


def test_me_requires_login(app_client: TestClient) -> None:
    assert app_client.get("/api/v1/auth/me").status_code == 401


def test_tampered_cookie_is_rejected(app_client: TestClient, make_user: UserFactory) -> None:
    make_user("alice")
    login(app_client, "alice")
    token = app_client.cookies.get(ACCESS_TOKEN_COOKIE)
    app_client.cookies.set(ACCESS_TOKEN_COOKIE, token[:-2] + "xx", domain="testserver.local")
    assert app_client.get("/api/v1/auth/me").status_code == 401


def test_logout_clears_cookies(app_client: TestClient, make_user: UserFactory) -> None:
    make_user("alice")
    login(app_client, "alice")

    response = app_client.post("/api/v1/auth/logout")

    assert response.status_code == 204
    assert app_client.get("/api/v1/auth/me").status_code == 401


# --- CSRF ---


def test_post_without_csrf_header_is_403(app_client: TestClient, make_user: UserFactory) -> None:
    make_user("admin", UserRole.ADMIN)
    login(app_client, "admin")
    app_client.headers.pop(CSRF_HEADER)

    response = app_client.post(
        "/api/v1/users",
        json={"username": "bob", "display_name": "Bob", "role": "REGISTRAR", "initial_password": NEW_PASSWORD},
    )

    assert response.status_code == 403
    assert "CSRF" in response.json()["detail"]


def test_post_with_mismatched_csrf_header_is_403(app_client: TestClient, make_user: UserFactory) -> None:
    make_user("alice")
    login(app_client, "alice")
    app_client.headers[CSRF_HEADER] = "different"
    assert app_client.post("/api/v1/auth/logout").status_code == 403


def test_get_does_not_require_csrf(app_client: TestClient, make_user: UserFactory) -> None:
    make_user("alice")
    login(app_client, "alice")
    app_client.headers.pop(CSRF_HEADER)
    assert app_client.get("/api/v1/auth/me").status_code == 200


# --- 初回パスワード変更 ---


def test_must_change_password_blocks_other_apis(app_client: TestClient, make_user: UserFactory) -> None:
    make_user("admin", UserRole.ADMIN, must_change_password=True)
    assert login(app_client, "admin").status_code == 200

    assert app_client.get("/api/v1/auth/me").status_code == 200
    blocked = app_client.get("/api/v1/users")
    assert blocked.status_code == 403
    assert blocked.json()["detail"] == "パスワードを変更してください。"

    changed = app_client.post(
        "/api/v1/auth/change-password",
        json={"current_password": DEFAULT_PASSWORD, "new_password": NEW_PASSWORD},
    )
    assert changed.status_code == 204
    # 変更で CSRF トークンが新しくなるので、ヘッダーを合わせる。
    app_client.headers[CSRF_HEADER] = app_client.cookies.get(CSRF_COOKIE)

    assert app_client.get("/api/v1/users").status_code == 200
    assert app_client.get("/api/v1/auth/me").json()["must_change_password"] is False
    assert login(app_client, "admin", NEW_PASSWORD).status_code == 200


@pytest.mark.parametrize(
    ("current", "new", "status"),
    [("wrong-password", NEW_PASSWORD, 400), (DEFAULT_PASSWORD, DEFAULT_PASSWORD, 400), (DEFAULT_PASSWORD, "short", 422)],
)
def test_change_password_rejects_bad_input(
    app_client: TestClient, make_user: UserFactory, current: str, new: str, status: int
) -> None:
    make_user("alice", must_change_password=True)
    login(app_client, "alice")
    response = app_client.post(
        "/api/v1/auth/change-password", json={"current_password": current, "new_password": new}
    )
    assert response.status_code == status


# --- 利用者管理 ---


@pytest.mark.parametrize("role", [UserRole.REGISTRAR, UserRole.APPROVER])
def test_non_admin_cannot_manage_users(app_client: TestClient, make_user: UserFactory, role: UserRole) -> None:
    make_user("someone", role)
    login(app_client, "someone")

    assert app_client.get("/api/v1/users").status_code == 403
    response = app_client.post(
        "/api/v1/users",
        json={"username": "bob", "display_name": "Bob", "role": "ADMIN", "initial_password": NEW_PASSWORD},
    )
    assert response.status_code == 403


def test_admin_creates_user_who_must_change_password(app_client: TestClient, make_user: UserFactory) -> None:
    make_user("admin", UserRole.ADMIN)
    login(app_client, "admin")

    created = app_client.post(
        "/api/v1/users",
        json={"username": "bob", "display_name": "Bob", "role": "REGISTRAR", "initial_password": NEW_PASSWORD},
    )
    assert created.status_code == 201
    assert created.json()["must_change_password"] is True

    duplicate = app_client.post(
        "/api/v1/users",
        json={"username": "BOB", "display_name": "Bob2", "role": "REGISTRAR", "initial_password": NEW_PASSWORD},
    )
    assert duplicate.status_code == 409

    usernames = [user["username"] for user in app_client.get("/api/v1/users").json()]
    assert usernames == ["admin", "bob"]


@pytest.mark.parametrize(
    "payload",
    [
        {"username": "../evil", "display_name": "x", "role": "REGISTRAR", "initial_password": NEW_PASSWORD},
        {"username": "bob", "display_name": "x", "role": "ROOT", "initial_password": NEW_PASSWORD},
        {"username": "bob", "display_name": "x", "role": "REGISTRAR", "initial_password": "short"},
    ],
)
def test_create_user_validates_input(app_client: TestClient, make_user: UserFactory, payload: dict) -> None:
    make_user("admin", UserRole.ADMIN)
    login(app_client, "admin")
    assert app_client.post("/api/v1/users", json=payload).status_code == 422


def test_admin_updates_role_and_deactivates_user(app_client: TestClient, make_user: UserFactory) -> None:
    make_user("admin", UserRole.ADMIN)
    bob = make_user("bob", UserRole.REGISTRAR)
    login(app_client, "admin")

    updated = app_client.patch(f"/api/v1/users/{bob.id}", json={"role": "APPROVER", "display_name": "Bob 承認"})
    assert updated.status_code == 200
    assert updated.json()["role"] == "APPROVER"
    assert updated.json()["display_name"] == "Bob 承認"

    assert app_client.patch(f"/api/v1/users/{bob.id}", json={"is_active": False}).json()["is_active"] is False
    assert login(app_client, "bob").status_code == 401


def test_deactivated_user_session_is_rejected(
    app_client: TestClient, make_user: UserFactory, session_factory: sessionmaker[Session]
) -> None:
    bob = make_user("bob")
    login(app_client, "bob")
    with session_factory() as db:
        db.get(User, bob.id).is_active = False
        db.commit()
    assert app_client.get("/api/v1/auth/me").status_code == 401


def test_admin_cannot_lock_themself_out(app_client: TestClient, make_user: UserFactory) -> None:
    admin = make_user("admin", UserRole.ADMIN)
    login(app_client, "admin")

    assert app_client.patch(f"/api/v1/users/{admin.id}", json={"is_active": False}).status_code == 400
    assert app_client.patch(f"/api/v1/users/{admin.id}", json={"role": "APPROVER"}).status_code == 400
    assert app_client.patch(f"/api/v1/users/{admin.id}", json={"display_name": "管理者"}).status_code == 200


def test_update_unknown_user_is_404(app_client: TestClient, make_user: UserFactory) -> None:
    make_user("admin", UserRole.ADMIN)
    login(app_client, "admin")
    assert app_client.patch("/api/v1/users/unknown", json={"display_name": "x"}).status_code == 404


def test_reset_password_unlocks_and_forces_change(
    app_client: TestClient, make_user: UserFactory, session_factory: sessionmaker[Session]
) -> None:
    make_user("admin", UserRole.ADMIN)
    bob = make_user("bob")
    with session_factory() as db:
        db.get(User, bob.id).locked_until = datetime.now(timezone.utc) + timedelta(minutes=10)
        db.commit()
    login(app_client, "admin")

    response = app_client.post(f"/api/v1/users/{bob.id}/reset-password", json={"new_password": NEW_PASSWORD})

    assert response.status_code == 200
    assert response.json()["must_change_password"] is True
    assert login(app_client, "bob", NEW_PASSWORD).status_code == 200
    assert app_client.get("/api/v1/auth/me").json()["must_change_password"] is True


# --- CLI ---


def test_cli_create_admin(session_factory: sessionmaker[Session]) -> None:
    with session_factory() as db:
        user = cli.create_admin(db, "admin", "管理者", NEW_PASSWORD)
        assert user.role == "ADMIN"
        assert user.must_change_password is False
        with pytest.raises(cli.CliError):
            cli.create_admin(db, "admin", "管理者", NEW_PASSWORD)
        with pytest.raises(cli.CliError):
            cli.create_admin(db, "admin2", "管理者", "short")


def test_cli_password_prompt_must_match() -> None:
    answers = iter(["pass-one-123456", "pass-two-123456"])
    with pytest.raises(cli.CliError):
        cli.prompt_new_password(lambda _: next(answers))


# --- export-openapi（P2-04：フロントエンドの型生成用） ---


def test_export_openapi_writes_schema_with_document_and_auth_paths(tmp_path: Path) -> None:
    output = tmp_path / "nested" / "openapi.json"

    assert cli.main(["export-openapi", "--output", str(output)]) == 0

    schema = json.loads(output.read_text(encoding="utf-8"))
    assert schema["info"]["version"] == "0.3.0"
    for path in ("/api/v1/auth/login", "/api/v1/auth/me", "/api/v1/documents/approve-bulk", "/health"):
        assert path in schema["paths"]
    assert "FieldCheck" in schema["components"]["schemas"]


def test_migrate_command_brings_database_to_head(monkeypatch: pytest.MonkeyPatch) -> None:
    """install.sh から呼ぶ migrate は init_db（alembic upgrade head）を実行する。"""
    calls: list[str] = []
    monkeypatch.setattr(cli, "init_db", lambda: calls.append("init_db"))

    assert cli.main(["migrate"]) == 0
    assert calls == ["init_db"]
