from datetime import datetime, timezone
from enum import Enum
from typing import Any, Optional

from sqlalchemy import JSON, DateTime, ForeignKey, Integer, String, event
from sqlalchemy.orm import Mapped, Mapper, mapped_column

from app.core.database import Base


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class AuditAction(str, Enum):
    """監査ログに残す操作の種類。"""

    LOGIN = "LOGIN"
    LOGIN_FAILED = "LOGIN_FAILED"
    UPLOAD = "UPLOAD"
    EXTRACTED = "EXTRACTED"
    METADATA_UPDATED = "METADATA_UPDATED"
    APPROVED = "APPROVED"
    RETRY = "RETRY"
    FILE_VIEWED = "FILE_VIEWED"
    EXPORTED = "EXPORTED"
    USER_CREATED = "USER_CREATED"
    USER_UPDATED = "USER_UPDATED"
    TOKEN_CREATED = "TOKEN_CREATED"
    TOKEN_REVOKED = "TOKEN_REVOKED"


class AuditLogAppendOnlyError(RuntimeError):
    """監査ログを更新・削除しようとした。"""


class AuditLog(Base):
    """誰が・いつ・何をしたかの記録。追記専用で、更新・削除はしない。"""

    __tablename__ = "audit_logs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    # システム処理（AI 抽出など）や、存在しないユーザー名でのログイン失敗は NULL。
    actor_id: Mapped[Optional[str]] = mapped_column(
        String(36),
        ForeignKey("users.id", name="fk_audit_logs_actor_id_users"),
        nullable=True,
        index=True,
    )
    action: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    document_id: Mapped[Optional[str]] = mapped_column(String(36), nullable=True, index=True)
    # 変更前後の差分など。文書本文や個人情報を丸ごと入れない。
    detail: Mapped[Optional[dict[str, Any]]] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow, index=True
    )


@event.listens_for(AuditLog, "before_update")
def _reject_update(_: Mapper[Any], __: Any, target: AuditLog) -> None:
    raise AuditLogAppendOnlyError(f"監査ログは更新できません: id={target.id}")


@event.listens_for(AuditLog, "before_delete")
def _reject_delete(_: Mapper[Any], __: Any, target: AuditLog) -> None:
    raise AuditLogAppendOnlyError(f"監査ログは削除できません: id={target.id}")
