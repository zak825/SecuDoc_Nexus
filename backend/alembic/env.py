"""Alembic の実行環境。

アプリ起動時（app.core.database.run_migrations）は接続を config.attributes["connection"] で受け取り、
コマンドライン（alembic upgrade head）では settings.DATABASE_URL から接続する。
"""

from logging.config import fileConfig

from alembic import context
from sqlalchemy import Connection, create_engine

import app.models  # noqa: F401  モデルをメタデータに登録する
from app.core.config import settings
from app.core.database import Base

config = context.config
if config.config_file_name is not None and config.attributes.get("configure_logger", True):
    fileConfig(config.config_file_name, disable_existing_loggers=False)

target_metadata = Base.metadata


def _run_with_connection(connection: Connection) -> None:
    """渡された接続でマイグレーションを実行する。SQLite の ALTER 制限に備えて batch モードにする。"""
    context.configure(
        connection=connection,
        target_metadata=target_metadata,
        render_as_batch=connection.dialect.name == "sqlite",
        compare_type=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_offline() -> None:
    """DB に接続せず SQL を出力する（alembic upgrade head --sql）。"""
    context.configure(
        url=settings.DATABASE_URL,
        target_metadata=target_metadata,
        literal_binds=True,
        render_as_batch=settings.DATABASE_URL.startswith("sqlite"),
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    """DB に接続してマイグレーションを実行する。"""
    connection = config.attributes.get("connection")
    if connection is not None:
        _run_with_connection(connection)
        return
    engine = create_engine(settings.DATABASE_URL)
    try:
        with engine.connect() as new_connection:
            _run_with_connection(new_connection)
    finally:
        engine.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
