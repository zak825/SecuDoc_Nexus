"""監査ログ・AI 抽出スナップショット・登録者/承認者の外部キー

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-05
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0003"
down_revision: Union[str, None] = "0002"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """documents に ai_extracted と users への外部キーを足し、audit_logs を作る。"""
    with op.batch_alter_table("documents") as batch:
        batch.add_column(sa.Column("ai_extracted", sa.JSON(), nullable=True))
        batch.alter_column(
            "uploaded_by", existing_type=sa.String(length=64), type_=sa.String(length=36)
        )
        batch.alter_column(
            "approved_by", existing_type=sa.String(length=64), type_=sa.String(length=36)
        )
        batch.create_foreign_key("fk_documents_uploaded_by_users", "users", ["uploaded_by"], ["id"])
        batch.create_foreign_key("fk_documents_approved_by_users", "users", ["approved_by"], ["id"])

    op.create_table(
        "audit_logs",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column(
            "actor_id",
            sa.String(length=36),
            sa.ForeignKey("users.id", name="fk_audit_logs_actor_id_users"),
            nullable=True,
        ),
        sa.Column("action", sa.String(length=32), nullable=False),
        sa.Column("document_id", sa.String(length=36), nullable=True),
        sa.Column("detail", sa.JSON(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_audit_logs_actor_id", "audit_logs", ["actor_id"])
    op.create_index("ix_audit_logs_action", "audit_logs", ["action"])
    op.create_index("ix_audit_logs_document_id", "audit_logs", ["document_id"])
    op.create_index("ix_audit_logs_created_at", "audit_logs", ["created_at"])


def downgrade() -> None:
    """0002 の状態に戻す。"""
    op.drop_index("ix_audit_logs_created_at", table_name="audit_logs")
    op.drop_index("ix_audit_logs_document_id", table_name="audit_logs")
    op.drop_index("ix_audit_logs_action", table_name="audit_logs")
    op.drop_index("ix_audit_logs_actor_id", table_name="audit_logs")
    op.drop_table("audit_logs")
    with op.batch_alter_table("documents") as batch:
        batch.drop_constraint("fk_documents_approved_by_users", type_="foreignkey")
        batch.drop_constraint("fk_documents_uploaded_by_users", type_="foreignkey")
        batch.alter_column(
            "approved_by", existing_type=sa.String(length=36), type_=sa.String(length=64)
        )
        batch.alter_column(
            "uploaded_by", existing_type=sa.String(length=36), type_=sa.String(length=64)
        )
        batch.drop_column("ai_extracted")
