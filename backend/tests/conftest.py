"""テスト全体で共有する fixture（保存先・インメモリ SQLite・TestClient・利用者）。

Ollama と OCR の偽物は tests/fakes.py にある。
"""

import asyncio
from pathlib import Path
from typing import Callable, Iterator, Optional

import pytest
from fastapi.testclient import TestClient
from httpx import Response
from sqlalchemy import create_engine
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.api.deps import get_document_queue
from app.core.config import settings
from app.core.database import get_db, init_db
from app.core.security import CSRF_COOKIE, CSRF_HEADER
from app.main import app
from app.models.user import User, UserRole
from app.services import user_service
from app.services.pipeline_service import DocumentPipelineService, get_pipeline_service
from app.services.queue_service import DocumentQueue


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


def _current_pipeline() -> DocumentPipelineService:
    """テストで差し替えたパイプライン（無ければ本来のもの）を返す。"""
    factory = app.dependency_overrides.get(get_pipeline_service, get_pipeline_service)
    pipeline: DocumentPipelineService = factory()
    return pipeline


@pytest.fixture()
def document_queue(session_factory: sessionmaker[Session]) -> DocumentQueue:
    """テスト用 DB とテストで差し替えたパイプラインを使う解析キュー（ワーカーは起動しない）。"""
    return DocumentQueue(
        session_factory=session_factory,
        pipeline_factory=_current_pipeline,
        concurrency=1,
        timeout_sec=5,
    )


@pytest.fixture()
def run_queue(document_queue: DocumentQueue) -> Callable[[], None]:
    """キューに積まれた文書をその場ですべて処理する関数を返す。"""
    return lambda: asyncio.run(document_queue.drain())


@pytest.fixture()
def app_client(
    session_factory: sessionmaker[Session], document_queue: DocumentQueue
) -> Iterator[TestClient]:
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
    app.dependency_overrides[get_document_queue] = lambda: document_queue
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


@pytest.fixture()
def file_session_factory(tmp_path: Path) -> Iterator[sessionmaker[Session]]:
    """一時ファイルの SQLite（WAL）を使うセッションファクトリ。

    複数スレッドから同時に書き込むテスト（ワーカーの同時実行など）で使う。
    インメモリ DB は接続を1本に固定しているため、同時書き込みには向かない。
    """
    engine = create_engine(
        f"sqlite:///{(tmp_path / 'concurrent.db').as_posix()}",
        connect_args={"check_same_thread": False},
    )
    init_db(engine)
    yield sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    engine.dispose()
