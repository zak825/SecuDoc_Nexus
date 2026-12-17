"""外部連携用 API トークンの発行・一覧・失効（管理者のみ）。"""

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import require_roles
from app.core.database import get_db
from app.models.api_token import ApiToken
from app.models.audit_log import AuditAction
from app.models.user import User, UserRole
from app.schemas.export import ApiTokenCreate, ApiTokenCreated, ApiTokenResponse
from app.services import token_service
from app.services.audit_service import record_audit

router = APIRouter()

require_admin = require_roles(UserRole.ADMIN)
TOKEN_NOT_FOUND = "指定された API トークンが見つかりません。"


@router.get("", response_model=list[ApiTokenResponse])
def list_tokens(
    _: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> list[ApiToken]:
    """発行済みのトークンを新しい順に返す（失効したものも含む。平文は返さない）。"""
    return list(db.scalars(select(ApiToken).order_by(ApiToken.created_at.desc())).all())


@router.post("", response_model=ApiTokenCreated, status_code=201)
def create_token(
    body: ApiTokenCreate,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> ApiTokenCreated:
    """読み取り専用の API トークンを発行する。平文はこの応答でしか返さない。"""
    token, plaintext = token_service.issue_token(db, body.name, admin.id)
    record_audit(
        db,
        AuditAction.TOKEN_CREATED,
        actor_id=admin.id,
        detail={"api_token_id": token.id, "name": token.name, "token_prefix": token.token_prefix},
    )
    db.commit()
    db.refresh(token)
    return ApiTokenCreated(**ApiTokenResponse.model_validate(token).model_dump(), token=plaintext)


@router.post("/{token_id}/revoke", response_model=ApiTokenResponse)
def revoke_token(
    token_id: str,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> ApiToken:
    """トークンを失効させる。以後そのトークンでは /approved を呼べない。"""
    token = db.get(ApiToken, token_id)
    if token is None:
        raise HTTPException(status_code=404, detail=TOKEN_NOT_FOUND)
    if token.revoked_at is None:
        token_service.revoke_token(db, token, admin.id)
        record_audit(
            db,
            AuditAction.TOKEN_REVOKED,
            actor_id=admin.id,
            detail={"api_token_id": token.id, "name": token.name},
        )
        db.commit()
        db.refresh(token)
    return token
