"""Alembic マイグレーションと SQLite 設定のテスト。"""

from pathlib import Path

from sqlalchemy import create_engine, inspect, text

from app.core.database import BASELINE_REVISION, init_db


def _version(engine_url: str) -> str:
    engine = create_engine(engine_url)
    with engine.connect() as connection:
        version = connection.execute(text("SELECT version_num FROM alembic_version")).scalar_one()
    engine.dispose()
    return version


def _head() -> str:
    from alembic.config import Config
    from alembic.script import ScriptDirectory

    from app.core.database import ALEMBIC_INI, BACKEND_DIR

    config = Config(str(ALEMBIC_INI))
    config.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    head = ScriptDirectory.from_config(config).get_current_head()
    assert head is not None
    return head


def test_init_db_creates_schema_and_is_idempotent(tmp_path: Path) -> None:
    url = f"sqlite:///{(tmp_path / 'new.db').as_posix()}"
    engine = create_engine(url)

    init_db(engine)
    init_db(engine)  # 2回目は何もしない

    tables = set(inspect(engine).get_table_names())
    assert {"documents", "alembic_version"} <= tables
    engine.dispose()
    assert _version(url) == _head()


def test_sqlite_file_database_uses_wal(tmp_path: Path) -> None:
    engine = create_engine(f"sqlite:///{(tmp_path / 'wal.db').as_posix()}")
    with engine.connect() as connection:
        assert connection.execute(text("PRAGMA journal_mode")).scalar_one() == "wal"
        assert connection.execute(text("PRAGMA foreign_keys")).scalar_one() == 1
    engine.dispose()


def test_legacy_database_without_alembic_is_adopted(tmp_path: Path) -> None:
    """create_all 時代の DB（監査列なし・alembic_version なし）を壊さずに引き継ぐ。"""
    url = f"sqlite:///{(tmp_path / 'old.db').as_posix()}"
    engine = create_engine(url)
    with engine.begin() as connection:
        connection.execute(
            text(
                "CREATE TABLE documents (document_id VARCHAR(36) PRIMARY KEY, filename VARCHAR(255) NOT NULL, "
                "status VARCHAR(32) NOT NULL, document_type VARCHAR(64), issue_date VARCHAR(10), "
                "document_number VARCHAR(255), sender VARCHAR(255), recipient VARCHAR(255), "
                "confidence_score FLOAT NOT NULL, needs_review BOOLEAN NOT NULL, destination_path TEXT, "
                "is_manually_corrected BOOLEAN NOT NULL, error_message TEXT, "
                "created_at DATETIME NOT NULL, updated_at DATETIME NOT NULL)"
            )
        )
        connection.execute(
            text(
                "INSERT INTO documents VALUES ('11111111-0000-0000-0000-000000000000', 'a.pdf', "
                "'NEEDS_REVIEW', NULL, NULL, NULL, NULL, NULL, 0.5, 1, NULL, 0, NULL, "
                "'2026-12-01 00:00:00', '2026-12-01 00:00:00')"
            )
        )

    init_db(engine)

    columns = {column["name"] for column in inspect(engine).get_columns("documents")}
    assert {"uploaded_by", "approved_by", "approved_at"} <= columns
    with engine.connect() as connection:
        assert connection.execute(text("SELECT COUNT(*) FROM documents")).scalar_one() == 1
    engine.dispose()
    assert _version(url) == _head()
    assert BASELINE_REVISION == "0001"


def test_models_match_migrations(tmp_path: Path) -> None:
    """マイグレーション適用後の DB と ORM モデルに差分がないこと（マイグレーション漏れの検知）。"""
    from alembic.autogenerate import compare_metadata
    from alembic.migration import MigrationContext

    import app.models  # noqa: F401
    from app.core.database import Base

    engine = create_engine(f"sqlite:///{(tmp_path / 'diff.db').as_posix()}")
    init_db(engine)
    with engine.connect() as connection:
        context = MigrationContext.configure(connection, opts={"compare_type": True})
        assert compare_metadata(context, Base.metadata) == []
    engine.dispose()


def test_migrations_downgrade_to_base_and_upgrade_again(tmp_path: Path) -> None:
    from alembic import command

    from app.core.database import _alembic_config

    engine = create_engine(f"sqlite:///{(tmp_path / 'roundtrip.db').as_posix()}")
    init_db(engine)
    with engine.connect() as connection:
        command.downgrade(_alembic_config(connection), "base")
        connection.commit()
    assert set(inspect(engine).get_table_names()) <= {"alembic_version"}

    init_db(engine)
    assert {"documents", "users", "audit_logs"} <= set(inspect(engine).get_table_names())
    engine.dispose()
