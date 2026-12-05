import logging
from pathlib import Path
from typing import Generator, Optional

from sqlalchemy import Engine, create_engine, inspect, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.core.config import settings

logger = logging.getLogger(__name__)


class Base(DeclarativeBase):
    """全ORMモデルの基底クラス。"""


def _build_engine() -> Engine:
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


def add_missing_nullable_columns(target_engine: Engine) -> list[str]:
    """既存テーブルに無い NULL 許容列を ALTER TABLE ADD COLUMN で追加し、追加した列名を返す。

    本格的なマイグレーション（Alembic）導入までの簡易措置。NOT NULL 列が欠けている場合は
    自動追加できないため例外を送出する。
    """
    inspector = inspect(target_engine)
    existing_tables = set(inspector.get_table_names())
    added: list[str] = []
    with target_engine.begin() as connection:
        for table in Base.metadata.sorted_tables:
            if table.name not in existing_tables:
                continue
            existing_columns = {column["name"] for column in inspector.get_columns(table.name)}
            for column in table.columns:
                if column.name in existing_columns:
                    continue
                if not column.nullable:
                    raise RuntimeError(
                        f"{table.name}.{column.name} は NOT NULL のため自動追加できません。"
                        "データベースを作り直してください。"
                    )
                column_type = column.type.compile(dialect=target_engine.dialect)
                connection.execute(
                    text(f'ALTER TABLE "{table.name}" ADD COLUMN "{column.name}" {column_type}')
                )
                added.append(f"{table.name}.{column.name}")
    if added:
        logger.info("既存テーブルへ列を追加しました: %s", ", ".join(added))
    return added


def init_db(target_engine: Optional[Engine] = None) -> None:
    """保存先ディレクトリを用意し、未作成のテーブル・列を作成する。"""
    bind = target_engine or engine
    if target_engine is None:
        _ensure_sqlite_directory()
    # モデルを import してメタデータに登録してから create_all する。
    import app.models  # noqa: F401

    Base.metadata.create_all(bind=bind)
    add_missing_nullable_columns(bind)
    logger.info("データベース初期化完了")


def get_db() -> Generator[Session, None, None]:
    """FastAPI の Depends で使うリクエスト単位のセッション。"""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
