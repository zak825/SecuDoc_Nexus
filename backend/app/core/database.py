import logging
from pathlib import Path
from typing import Generator

from sqlalchemy import create_engine
from sqlalchemy.engine import make_url
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.core.config import settings

logger = logging.getLogger(__name__)


class Base(DeclarativeBase):
    """全ORMモデルの基底クラス。"""


def _build_engine():
    url = make_url(settings.DATABASE_URL)
    connect_args = {}
    if url.get_backend_name() == "sqlite":
        # FastAPI はリクエストごとに別スレッドでセッションを使うため必要。
        connect_args["check_same_thread"] = False
    return create_engine(settings.DATABASE_URL, connect_args=connect_args, future=True)


engine = _build_engine()
SessionLocal = sessionmaker(
    bind=engine,
    autoflush=False,
    autocommit=False,
    expire_on_commit=False,
    class_=Session,
)


def _ensure_sqlite_directory() -> None:
    url = make_url(settings.DATABASE_URL)
    if url.get_backend_name() != "sqlite":
        return
    database = url.database
    if not database or database == ":memory:":
        return
    Path(database).expanduser().parent.mkdir(parents=True, exist_ok=True)


def init_db() -> None:
    """保存先ディレクトリを用意し、未作成のテーブルを作成する。"""
    _ensure_sqlite_directory()
    # モデルを import してメタデータに登録してから create_all する。
    import app.models  # noqa: F401

    Base.metadata.create_all(bind=engine)
    logger.info("データベース初期化完了: %s", settings.DATABASE_URL)


def get_db() -> Generator[Session, None, None]:
    """FastAPI の Depends で使うリクエスト単位のセッション。"""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
