"""ログイン・ログアウト・パスワード変更・本人情報。"""

from fastapi import APIRouter, Depends, HTTPException, Response
from sqlalchemy.orm import Session

from app.api.deps import get_current_user_allow_password_change
from app.core.config import settings
from app.core.database import get_db
from app.core.security import (
    ACCESS_TOKEN_COOKIE,
    CSRF_COOKIE,
    create_access_token,
    generate_csrf_token,
    verify_password,
)
from app.models.audit_log import AuditAction
from app.models.user import User
from app.schemas.user import ChangePasswordRequest, LoginRequest, UserResponse
from app.services import user_service
from app.services.audit_service import record_audit

router = APIRouter()

LOGIN_FAILED = "ユーザー名またはパスワードが正しくないか、アカウントがロックされています。"
CURRENT_PASSWORD_WRONG = "現在のパスワードが正しくありません。"
SAME_PASSWORD = "新しいパスワードは現在のものと別にしてください。"


def set_auth_cookies(response: Response, user_id: str) -> None:
    """JWT（HttpOnly）と CSRF トークン（JS から読める）を Cookie に入れる。"""
    max_age = settings.JWT_EXPIRE_MINUTES * 60
    response.set_cookie(
        ACCESS_TOKEN_COOKIE,
        create_access_token(user_id),
        max_age=max_age,
        httponly=True,
        secure=settings.COOKIE_SECURE,
        samesite="strict",
        path="/",
    )
    response.set_cookie(
        CSRF_COOKIE,
        generate_csrf_token(),
        max_age=max_age,
        httponly=False,
        secure=settings.COOKIE_SECURE,
        samesite="strict",
        path="/",
    )


def clear_auth_cookies(response: Response) -> None:
    """認証用の Cookie を消す。"""
    for name in (ACCESS_TOKEN_COOKIE, CSRF_COOKIE):
        response.delete_cookie(
            name,
            path="/",
            secure=settings.COOKIE_SECURE,
            httponly=name == ACCESS_TOKEN_COOKIE,
            samesite="strict",
        )


@router.post("/login", response_model=UserResponse)
def login(body: LoginRequest, response: Response, db: Session = Depends(get_db)) -> User:
    """ユーザー名とパスワードでログインし、認証 Cookie を発行する。

    5回続けて失敗すると15分ロックする。失敗理由（存在しない・ロック中など）は区別して返さない。
    """
    result = user_service.authenticate(db, body.username, body.password)
    if result.user is None:
        known = result.known_user
        record_audit(
            db,
            AuditAction.LOGIN_FAILED,
            actor_id=known.id if known is not None else None,
            detail={"username": body.username[:64], "locked": result.locked},
        )
        db.commit()
        raise HTTPException(status_code=401, detail=LOGIN_FAILED)
    record_audit(db, AuditAction.LOGIN, actor_id=result.user.id)
    db.commit()
    set_auth_cookies(response, result.user.id)
    return result.user


@router.post("/logout", status_code=204)
def logout(response: Response) -> Response:
    """認証 Cookie を消してログアウトする。"""
    response.status_code = 204
    clear_auth_cookies(response)
    return response


@router.post("/change-password", status_code=204)
def change_password(
    body: ChangePasswordRequest,
    response: Response,
    user: User = Depends(get_current_user_allow_password_change),
    db: Session = Depends(get_db),
) -> Response:
    """本人がパスワードを変更する。初回ログイン時はこれが済むまで他の API は 403。"""
    if not verify_password(body.current_password, user.password_hash):
        raise HTTPException(status_code=400, detail=CURRENT_PASSWORD_WRONG)
    if body.current_password == body.new_password:
        raise HTTPException(status_code=400, detail=SAME_PASSWORD)
    user_service.change_password(db, user, body.new_password)
    record_audit(
        db,
        AuditAction.USER_UPDATED,
        actor_id=user.id,
        detail={"user_id": user.id, "password_changed": True},
    )
    db.commit()
    # 変更後は CSRF トークンも新しくする。
    set_auth_cookies(response, user.id)
    response.status_code = 204
    return response


@router.get("/me", response_model=UserResponse)
def me(user: User = Depends(get_current_user_allow_password_change)) -> User:
    """ログイン中の利用者の情報を返す（初回パスワード変更前でも使える）。"""
    return user
