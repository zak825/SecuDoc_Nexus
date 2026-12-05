"""利用者の作成・認証（ロックアウト付き）・パスワード変更。DB は同期セッションで扱う。"""

import logging
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Optional

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.security import DUMMY_PASSWORD_HASH, hash_password, verify_password
from app.models.user import User, UserRole

logger = logging.getLogger(__name__)


class UserAlreadyExistsError(ValueError):
    """同じユーザー名の利用者がすでにいる。"""


@dataclass
class AuthResult:
    """ログイン試行の結果。user は成功時だけ入る。locked は今回の失敗でロックされたか。"""

    user: Optional[User]
    locked: bool = False
    known_user: Optional[User] = None


def get_user_by_username(db: Session, username: str) -> Optional[User]:
    """ユーザー名（大文字小文字は区別しない）で利用者を探す。"""
    stmt = select(User).where(func.lower(User.username) == username.strip().lower())
    return db.scalars(stmt).first()


def create_user(
    db: Session,
    username: str,
    display_name: str,
    role: UserRole,
    password: str,
    must_change_password: bool = True,
) -> User:
    """利用者を作って保存する。ユーザー名が重複していれば UserAlreadyExistsError。"""
    if get_user_by_username(db, username) is not None:
        raise UserAlreadyExistsError("このユーザー名はすでに使われています。")
    user = User(
        id=str(uuid.uuid4()),
        username=username.strip(),
        display_name=display_name.strip(),
        role=role.value,
        password_hash=hash_password(password),
        is_active=True,
        must_change_password=must_change_password,
        failed_login_count=0,
        locked_until=None,
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    logger.info("利用者を作成しました: id=%s role=%s", user.id, user.role)
    return user


def authenticate(db: Session, username: str, password: str) -> AuthResult:
    """ユーザー名とパスワードを検証する。

    LOGIN_MAX_FAILURES 回続けて失敗したら LOGIN_LOCK_MINUTES 分ロックする。
    ロック中・無効・存在しない利用者は、パスワードが正しくても失敗にする。
    """
    now = datetime.now(timezone.utc)
    user = get_user_by_username(db, username)
    if user is None or not user.is_active:
        # 存在しない場合も同じだけ時間をかける（応答時間からの推測を防ぐ）。
        verify_password(password, DUMMY_PASSWORD_HASH)
        return AuthResult(user=None, known_user=user)

    if user.is_locked(now):
        verify_password(password, DUMMY_PASSWORD_HASH)
        logger.info("ロック中の利用者がログインを試みました: id=%s", user.id)
        return AuthResult(user=None, known_user=user)

    if verify_password(password, user.password_hash):
        user.failed_login_count = 0
        user.locked_until = None
        db.commit()
        return AuthResult(user=user, known_user=user)

    user.failed_login_count += 1
    locked = False
    if user.failed_login_count >= settings.LOGIN_MAX_FAILURES:
        user.locked_until = now + timedelta(minutes=settings.LOGIN_LOCK_MINUTES)
        user.failed_login_count = 0
        locked = True
        logger.warning("ログイン失敗が続いたため利用者をロックしました: id=%s", user.id)
    db.commit()
    return AuthResult(user=None, locked=locked, known_user=user)


def change_password(db: Session, user: User, new_password: str) -> None:
    """パスワードを変更し、初回変更の強制を解除する。"""
    user.password_hash = hash_password(new_password)
    user.must_change_password = False
    db.commit()


def reset_password(db: Session, user: User, new_password: str) -> None:
    """管理者がパスワードを初期化する。次回ログイン時に変更を強制し、ロックも解除する。"""
    user.password_hash = hash_password(new_password)
    user.must_change_password = True
    user.failed_login_count = 0
    user.locked_until = None
    db.commit()
