"""パスワードのハッシュ化（Argon2）と JWT・CSRF トークンの発行と検証。"""

import logging
import secrets
from datetime import datetime, timedelta, timezone
from typing import Optional

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

from app.core.config import settings

logger = logging.getLogger(__name__)

JWT_ALGORITHM = "HS256"
ACCESS_TOKEN_COOKIE = "access_token"
CSRF_COOKIE = "csrf_token"
CSRF_HEADER = "X-CSRF-Token"
PASSWORD_MIN_LENGTH = 12

_password_hasher = PasswordHasher()
# JWT_SECRET 未設定の開発・テスト環境で使う、プロセスごとの使い捨て鍵。
_ephemeral_secret: Optional[str] = None


class SecurityConfigurationError(RuntimeError):
    """認証に必要な設定（JWT_SECRET など）が不足している。"""


def hash_password(password: str) -> str:
    """パスワードを Argon2id でハッシュ化する。"""
    return _password_hasher.hash(password)


def verify_password(password: str, password_hash: str) -> bool:
    """パスワードがハッシュと一致すれば True。壊れたハッシュは不一致として扱う。"""
    try:
        return _password_hasher.verify(password_hash, password)
    except VerifyMismatchError:
        return False
    except (InvalidHashError, VerificationError):
        logger.warning("パスワードハッシュの検証に失敗しました（形式不正）。")
        return False


# ユーザーが存在しないときにも同じだけ時間をかけ、存在の有無を応答時間から推測させない。
DUMMY_PASSWORD_HASH = hash_password(secrets.token_urlsafe(16))


def get_jwt_secret() -> str:
    """JWT の署名鍵を返す。本番で未設定なら SecurityConfigurationError。"""
    global _ephemeral_secret
    secret = settings.JWT_SECRET.strip()
    if secret:
        return secret
    if settings.APP_ENV.strip().lower() == "production":
        raise SecurityConfigurationError("APP_ENV=production では JWT_SECRET の設定が必須です。")
    if _ephemeral_secret is None:
        logger.warning("JWT_SECRET が未設定のため、使い捨ての鍵を生成しました（再起動でログアウトされます）。")
        _ephemeral_secret = secrets.token_urlsafe(48)
    return _ephemeral_secret


def create_access_token(user_id: str, now: Optional[datetime] = None) -> str:
    """利用者 ID を sub に入れた JWT を作る。有効期限は JWT_EXPIRE_MINUTES 分。"""
    issued_at = now or datetime.now(timezone.utc)
    payload = {
        "sub": user_id,
        "iat": issued_at,
        "exp": issued_at + timedelta(minutes=settings.JWT_EXPIRE_MINUTES),
    }
    return jwt.encode(payload, get_jwt_secret(), algorithm=JWT_ALGORITHM)


def decode_access_token(token: str) -> Optional[str]:
    """JWT を検証して利用者 ID を返す。期限切れ・改ざん・形式不正なら None。"""
    try:
        payload = jwt.decode(
            token,
            get_jwt_secret(),
            algorithms=[JWT_ALGORITHM],
            options={"require": ["sub", "exp", "iat"]},
        )
    except jwt.PyJWTError:
        return None
    subject = payload.get("sub")
    return subject if isinstance(subject, str) and subject else None


def generate_csrf_token() -> str:
    """ダブルサブミット方式で使う CSRF トークンを作る。"""
    return secrets.token_urlsafe(32)


def csrf_tokens_match(cookie_value: Optional[str], header_value: Optional[str]) -> bool:
    """Cookie とヘッダーの CSRF トークンが両方あり、一致すれば True（定数時間で比較）。"""
    if not cookie_value or not header_value:
        return False
    return secrets.compare_digest(cookie_value.encode(), header_value.encode())
