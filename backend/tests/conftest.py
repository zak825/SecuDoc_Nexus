"""テスト全体で共有する fixture（保存先・インメモリ SQLite）。

Ollama と OCR の偽物は tests/fakes.py にある。
"""

from pathlib import Path
from typing import Iterator

import pytest
from sqlalchemy import create_engine
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.config import settings
from app.core.database import init_db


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
