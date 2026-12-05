import logging
import sqlite3
from pathlib import Path
from typing import Any, Generator, Optional

from alembic import command
from alembic.config import Config
from sqlalchemy import Connection, Engine, create_engine, event, inspect, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.core.config import settings

logger = logging.getLogger(__name__)

BACKEND_DIR = Path(__file__).resolve().parents[2]
ALEMBIC_INI = BACKEND_DIR / "alembic.ini"
# Alembic 導入前（create_all で作った DB）を引き継ぐときに付けるリビジョン。
BASELINE_REVISION = "0001"
# Alembic 導入前の DB に後から ALTER TABLE で足していた列（0001 には含まれる）。
_LEGACY_ADDED_COLUMNS: dict[str, str] = {
    "uploaded_by": "VARCHAR(64)",
    "approved_by": "VARCHAR(64)",
    "approved_at": "DATETIME",
}
# SQLite で書き込みが競合したときに待つ時間（ミリ秒）。
SQLITE_BUSY_TIMEOUT_MS = 5000


class Base(DeclarativeBase):
    """全ORMモデルの基底クラス。"""


@event.listens_for(Engine, "connect")
def _configure_sqlite_connection(dbapi_connection: Any, _: Any) -> None:
    """SQLite 接続ごとに WAL・外部キー・待ち時間を設定する（ワーカーと API の同時書き込み対策）。"""
    if not isinstance(dbapi_connection, sqlite3.Connection):
        return
    cursor = dbapi_connection.cursor()
    try:
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.execute(f"PRAGMA busy_timeout={SQLITE_BUSY_TIMEOUT_MS}")
    finally:
        cursor.close()


def _build_engine() -> Engine:
    url = make_url(settings.DATABASE_URL)
    connect_args = {}
    if url.get_backend_name() == "sqlite":
        # FastAPI はリクエストごとに別スレッドでセッションを使うため必要。
        connect_args["check_same_thread"] = False
    return create_engine(settings.DATABASE_URL, connect_args=connect_args)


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


def _adopt_legacy_database(connection: Connection) -> bool:
    """Alembic 導入前に create_all で作った DB なら、不足列を補って基準リビジョンを付ける。

    引き継いだ場合は True を返す。
    """
    inspector = inspect(connection)
    tables = set(inspector.get_table_names())
    if "documents" not in tables or "alembic_version" in tables:
        return False

    existing = {column["name"] for column in inspector.get_columns("documents")}
    for name, column_type in _LEGACY_ADDED_COLUMNS.items():
        if name not in existing:
            connection.execute(text(f'ALTER TABLE "documents" ADD COLUMN "{name}" {column_type}'))
    connection.commit()
    command.stamp(_alembic_config(connection), BASELINE_REVISION)
    logger.info("Alembic 導入前の DB を引き継ぎました（リビジョン %s を付与）。", BASELINE_REVISION)
    return True


def _alembic_config(connection: Connection) -> Config:
    """接続を渡した Alembic 設定を作る（ログ設定はアプリ側のものを保つ）。"""
    config = Config(str(ALEMBIC_INI))
    config.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    config.attributes["connection"] = connection
    config.attributes["configure_logger"] = False
    return config


def run_migrations(target_engine: Engine) -> None:
    """alembic upgrade head を実行し、スキーマを最新にする。"""
    # モデルを import してメタデータに登録する（env.py の autogenerate 用）。
    import app.models  # noqa: F401

    with target_engine.connect() as connection:
        _adopt_legacy_database(connection)
        command.upgrade(_alembic_config(connection), "head")
        connection.commit()


def init_db(target_engine: Optional[Engine] = None) -> None:
    """保存先ディレクトリを用意し、マイグレーションを最新まで適用する（起動時に呼ぶ）。"""
    bind = target_engine or engine
    if target_engine is None:
        _ensure_sqlite_directory()
    run_migrations(bind)
    logger.info("データベース初期化完了")


def get_db() -> Generator[Session, None, None]:
    """FastAPI の Depends で使うリクエスト単位のセッション。"""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
