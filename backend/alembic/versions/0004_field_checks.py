"""documents に項目ごとの自動判定（field_checks）を追加

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-17
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0004"
down_revision: Union[str, None] = "0003"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """documents.field_checks（JSON・NULL 可）を足す。既存の文書は NULL のまま。"""
    with op.batch_alter_table("documents") as batch:
        batch.add_column(sa.Column("field_checks", sa.JSON(), nullable=True))


def downgrade() -> None:
    """0003 の状態に戻す。"""
    with op.batch_alter_table("documents") as batch:
        batch.drop_column("field_checks")
