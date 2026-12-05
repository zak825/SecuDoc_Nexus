"""利用者管理（管理者のみ）。セルフサインアップはない。"""

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import require_roles
from app.core.database import get_db
from app.models.audit_log import AuditAction
from app.models.user import User, UserRole
from app.schemas.user import ResetPasswordRequest, UserCreate, UserResponse, UserUpdate
from app.services import user_service
from app.services.audit_service import record_audit

router = APIRouter()

require_admin = require_roles(UserRole.ADMIN)

USER_NOT_FOUND = "指定された利用者が見つかりません。"
USERNAME_TAKEN = "このユーザー名はすでに使われています。"
SELF_LOCKOUT = "自分自身の権限の変更や無効化はできません。"


def _get_user_or_404(db: Session, user_id: str) -> User:
    """利用者 ID で探し、無ければ 404。"""
    user = db.get(User, user_id)
    if user is None:
        raise HTTPException(status_code=404, detail=USER_NOT_FOUND)
    return user


@router.get("", response_model=list[UserResponse])
def list_users(
    _: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> list[User]:
    """利用者一覧をユーザー名順に返す。"""
    return list(db.scalars(select(User).order_by(User.username)).all())


@router.post("", response_model=UserResponse, status_code=201)
def create_user(
    body: UserCreate,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> User:
    """利用者を作る。初回ログイン時にパスワード変更を強制する。"""
    try:
        user = user_service.create_user(
            db,
            username=body.username,
            display_name=body.display_name,
            role=body.role,
            password=body.initial_password,
            must_change_password=True,
        )
    except user_service.UserAlreadyExistsError as exc:
        raise HTTPException(status_code=409, detail=USERNAME_TAKEN) from exc
    record_audit(
        db,
        AuditAction.USER_CREATED,
        actor_id=admin.id,
        detail={"user_id": user.id, "username": user.username, "role": user.role},
    )
    db.commit()
    return user


@router.patch("/{user_id}", response_model=UserResponse)
def update_user(
    user_id: str,
    body: UserUpdate,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> User:
    """表示名・権限・有効/無効を変える。管理者が自分を締め出す変更は 400。"""
    user = _get_user_or_404(db, user_id)
    changes = body.model_dump(exclude_unset=True, exclude_none=True)
    if user.id == admin.id and (
        changes.get("is_active") is False
        or ("role" in changes and changes["role"] != UserRole.ADMIN)
    ):
        raise HTTPException(status_code=400, detail=SELF_LOCKOUT)
    before = {"display_name": user.display_name, "role": user.role, "is_active": user.is_active}
    if "display_name" in changes:
        user.display_name = changes["display_name"].strip()
    if "role" in changes:
        user.role = UserRole(changes["role"]).value
    if "is_active" in changes:
        user.is_active = changes["is_active"]
    after = {"display_name": user.display_name, "role": user.role, "is_active": user.is_active}
    diff = {
        key: {"before": before[key], "after": after[key]}
        for key in before
        if before[key] != after[key]
    }
    if diff:
        record_audit(
            db,
            AuditAction.USER_UPDATED,
            actor_id=admin.id,
            detail={"user_id": user.id, "changes": diff},
        )
    db.commit()
    db.refresh(user)
    return user


@router.post("/{user_id}/reset-password", response_model=UserResponse)
def reset_password(
    user_id: str,
    body: ResetPasswordRequest,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> User:
    """パスワードを初期化し、ロックを解除する。次回ログイン時に変更を強制する。"""
    user = _get_user_or_404(db, user_id)
    record_audit(
        db,
        AuditAction.USER_UPDATED,
        actor_id=admin.id,
        detail={"user_id": user.id, "password_reset": True},
    )
    user_service.reset_password(db, user, body.new_password)
    db.refresh(user)
    return user
