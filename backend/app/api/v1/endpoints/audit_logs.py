"""監査ログの閲覧（管理者のみ）。更新・削除の API は作らない。"""

from datetime import datetime
from typing import Optional

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.api.deps import require_roles
from app.core.database import get_db
from app.models.audit_log import AuditAction, AuditLog
from app.models.user import User, UserRole
from app.schemas.audit_log import AuditLogResponse
from app.services.audit_service import search_audit_logs

router = APIRouter()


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
) -> list[AuditLog]:
    """監査ログを新しい順に返す。期間・操作・文書・利用者で絞り込める。"""
    return search_audit_logs(
        db,
        date_from=date_from,
        date_to=date_to,
        action=action,
        document_id=document_id,
        actor_id=actor_id,
        limit=limit,
        offset=offset,
    )
