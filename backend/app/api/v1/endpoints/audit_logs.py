"""監査ログの閲覧（管理者のみ）。更新・削除の API は作らない。"""

from datetime import datetime, timezone
from typing import Optional

from fastapi import APIRouter, Depends, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import require_roles
from app.core.database import get_db
from app.models.audit_log import AuditAction, AuditLog
from app.models.document import DocumentRecord
from app.models.user import User, UserRole
from app.schemas.audit_log import AuditLogResponse
from app.services.audit_service import search_audit_logs

router = APIRouter()


def _to_responses(db: Session, logs: list[AuditLog]) -> list[AuditLogResponse]:
    """利用者の表示名と文書のファイル名を添えて応答にする（画面で ID だけを並べないため）。"""
    actor_ids = {log.actor_id for log in logs if log.actor_id}
    document_ids = {log.document_id for log in logs if log.document_id}
    names: dict[str, str] = {}
    if actor_ids:
        rows = db.execute(select(User.id, User.display_name).where(User.id.in_(actor_ids))).all()
        names = {user_id: display_name for user_id, display_name in rows}
    filenames: dict[str, str] = {}
    if document_ids:
        rows = db.execute(
            select(DocumentRecord.document_id, DocumentRecord.filename).where(
                DocumentRecord.document_id.in_(document_ids)
            )
        ).all()
        filenames = {document_id: filename for document_id, filename in rows}
    responses = []
    for log in logs:
        created_at = log.created_at if log.created_at.tzinfo else log.created_at.replace(tzinfo=timezone.utc)
        responses.append(
            AuditLogResponse(
                id=log.id,
                actor_id=log.actor_id,
                actor_name=names.get(log.actor_id) if log.actor_id else None,
                action=AuditAction(log.action),
                document_id=log.document_id,
                document_filename=filenames.get(log.document_id) if log.document_id else None,
                detail=log.detail,
                created_at=created_at,
            )
        )
    return responses


@router.get("", response_model=list[AuditLogResponse])
def list_audit_logs(
    date_from: Optional[datetime] = Query(default=None, description="この日時以降（ISO 8601）"),
    date_to: Optional[datetime] = Query(default=None, description="この日時以前（ISO 8601）"),
    action: Optional[AuditAction] = Query(default=None, description="操作の種類"),
    document_id: Optional[str] = Query(default=None, description="文書ID"),
    actor_id: Optional[str] = Query(default=None, description="操作した利用者のID"),
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    _: User = Depends(require_roles(UserRole.ADMIN)),
    db: Session = Depends(get_db),
) -> list[AuditLogResponse]:
    """監査ログを新しい順に返す。期間・操作・文書・利用者で絞り込める。"""
    logs = search_audit_logs(
        db,
        date_from=date_from,
        date_to=date_to,
        action=action,
        document_id=document_id,
        actor_id=actor_id,
        limit=limit,
        offset=offset,
    )
    return _to_responses(db, logs)
