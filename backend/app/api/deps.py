"""認証・権限チェックの依存関数。"""

from typing import Callable, Optional

from fastapi import Cookie, Depends, HTTPException, Request
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.security import ACCESS_TOKEN_COOKIE, decode_access_token
from app.models.user import User, UserRole
from app.services.queue_service import DocumentQueue

NOT_AUTHENTICATED = "ログインしてください。"
PASSWORD_CHANGE_REQUIRED = "パスワードを変更してください。"
FORBIDDEN = "この操作を行う権限がありません。"


def get_current_user_allow_password_change(
    access_token: Optional[str] = Cookie(default=None, alias=ACCESS_TOKEN_COOKIE),
    db: Session = Depends(get_db),
) -> User:
    """Cookie の JWT からログイン中の利用者を返す。初回パスワード変更前でも通す。

    /auth/me と /auth/change-password だけで使う。
    """
    if not access_token:
        raise HTTPException(status_code=401, detail=NOT_AUTHENTICATED)
    user_id = decode_access_token(access_token)
    if user_id is None:
        raise HTTPException(status_code=401, detail=NOT_AUTHENTICATED)
    user = db.get(User, user_id)
    if user is None or not user.is_active:
        raise HTTPException(status_code=401, detail=NOT_AUTHENTICATED)
    return user


def get_current_user(user: User = Depends(get_current_user_allow_password_change)) -> User:
    """ログイン中の利用者を返す。初回パスワード変更が済んでいなければ 403。"""
    if user.must_change_password:
        raise HTTPException(status_code=403, detail=PASSWORD_CHANGE_REQUIRED)
    return user


def require_roles(*roles: UserRole) -> Callable[..., User]:
    """指定した権限のいずれかを持つ利用者だけを通す依存関数を作る。"""
    allowed = {role.value for role in roles}

    def dependency(user: User = Depends(get_current_user)) -> User:
        if user.role not in allowed:
            raise HTTPException(status_code=403, detail=FORBIDDEN)
        return user

    return dependency


def get_document_queue(request: Request) -> DocumentQueue:
    """lifespan で起動した解析キューを返す。"""
    queue: DocumentQueue = request.app.state.document_queue
    return queue
