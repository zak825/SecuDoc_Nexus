"""監査ログの記録と検索。"""

from datetime import datetime
from typing import Any, Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.audit_log import AuditAction, AuditLog


def record_audit(
    db: Session,
    action: AuditAction,
    actor_id: Optional[str] = None,
    document_id: Optional[str] = None,
    detail: Optional[dict[str, Any]] = None,
) -> AuditLog:
    """監査ログを1件追加する。コミットは呼び出し側の業務処理と一緒に行う。"""
    entry = AuditLog(
        actor_id=actor_id,
        action=action.value,
        document_id=document_id,
        detail=detail,
    )
    db.add(entry)
    return entry


def search_audit_logs(
    db: Session,
    date_from: Optional[datetime] = None,
    date_to: Optional[datetime] = None,
    action: Optional[AuditAction] = None,
    document_id: Optional[str] = None,
    actor_id: Optional[str] = None,
    limit: int = 100,
    offset: int = 0,
) -> list[AuditLog]:
    """条件に合う監査ログを新しい順に返す。"""
    stmt = select(AuditLog).order_by(AuditLog.created_at.desc(), AuditLog.id.desc())
    if date_from is not None:
        stmt = stmt.where(AuditLog.created_at >= date_from)
    if date_to is not None:
        stmt = stmt.where(AuditLog.created_at <= date_to)
    if action is not None:
        stmt = stmt.where(AuditLog.action == action.value)
    if document_id is not None:
        stmt = stmt.where(AuditLog.document_id == document_id)
    if actor_id is not None:
        stmt = stmt.where(AuditLog.actor_id == actor_id)
    return list(db.scalars(stmt.offset(offset).limit(limit)).all())
