"""テスト全体で共有する fixture（保存先・インメモリ SQLite・TestClient・利用者）。

Ollama と OCR の偽物は tests/fakes.py にある。
"""

from pathlib import Path
from typing import Callable, Iterator, Optional

import pytest
from fastapi.testclient import TestClient
from httpx import Response
from sqlalchemy import create_engine
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.config import settings
from app.core.database import get_db, init_db
from app.core.security import CSRF_COOKIE, CSRF_HEADER
from app.main import app
from app.models.user import User, UserRole
from app.services import user_service


@pytest.fixture()
def storage(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """保存ルート（STORAGE_BASE_DIR）を一時ディレクトリに差し替え、その絶対パスを返す。"""
    root = tmp_path / "storage"
    root.mkdir()
    monkeypatch.setattr(settings, "STORAGE_BASE_DIR", str(root))
    return root.resolve()


@pytest.fixture()
def db_engine() -> Iterator[Engine]:
    """インメモリ SQLite のエンジンを作り、テーブルを用意する。

    StaticPool で接続を1本に固定し、スレッドをまたいでも同じインメモリ DB を使う。
    """
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    init_db(engine)
    yield engine
    engine.dispose()


@pytest.fixture()
def session_factory(db_engine: Engine) -> sessionmaker[Session]:
    """テスト用 DB に接続するセッションファクトリ。"""
    return sessionmaker(bind=db_engine, autoflush=False, expire_on_commit=False)


# --- API テスト用 ---

DEFAULT_PASSWORD = "correct-horse-battery"
ANONYMOUS_CSRF = "test-csrf-token"


@pytest.fixture()
def app_client(session_factory: sessionmaker[Session]) -> Iterator[TestClient]:
    """テスト用 DB を使う TestClient。Secure Cookie を扱うため https で接続する（lifespan は実行しない）。

    ログイン前の GET 以外の呼び出し用に、CSRF の Cookie とヘッダーを入れておく。
    """

    def override_db() -> Iterator[Session]:
        db = session_factory()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_db
    client = TestClient(app, base_url="https://testserver")
    client.cookies.set(CSRF_COOKIE, ANONYMOUS_CSRF)
    client.headers[CSRF_HEADER] = ANONYMOUS_CSRF
    yield client
    app.dependency_overrides.clear()


UserFactory = Callable[..., User]


@pytest.fixture()
def make_user(session_factory: sessionmaker[Session]) -> UserFactory:
    """利用者を作る関数を返す。既定ではパスワード変更済み（must_change_password=False）。"""

    def factory(
        username: str,
        role: UserRole = UserRole.REGISTRAR,
        password: str = DEFAULT_PASSWORD,
        must_change_password: bool = False,
        display_name: Optional[str] = None,
    ) -> User:
        with session_factory() as db:
            return user_service.create_user(
                db,
                username=username,
                display_name=display_name or username,
                role=role,
                password=password,
                must_change_password=must_change_password,
            )

    return factory


def login(client: TestClient, username: str, password: str = DEFAULT_PASSWORD) -> Response:
    """ログインし、発行された CSRF トークンを以後のリクエストヘッダーに入れる。"""
    client.cookies.clear()
    client.headers.pop(CSRF_HEADER, None)
    response = client.post("/api/v1/auth/login", json={"username": username, "password": password})
    csrf = client.cookies.get(CSRF_COOKIE)
    if csrf:
        client.headers[CSRF_HEADER] = csrf
    return response
