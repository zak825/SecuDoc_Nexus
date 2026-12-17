"""外部連携用 API トークンの発行・検証・失効。"""

import hashlib
import secrets
import uuid
from datetime import datetime, timezone
from typing import Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.api_token import ApiToken

# トークンの形式：sdn_ ＋ 43文字の URL セーフな乱数（256 ビット）。
TOKEN_PREFIX = "sdn_"
_PREFIX_LENGTH = len(TOKEN_PREFIX) + 8


def hash_token(plaintext: str) -> str:
    """トークンを SHA-256 でハッシュ化する（十分に長い乱数なので塩は不要）。"""
    return hashlib.sha256(plaintext.encode("utf-8")).hexdigest()


def issue_token(db: Session, name: str, created_by: Optional[str]) -> tuple[ApiToken, str]:
    """トークンを発行し、（保存したレコード, 平文）を返す。平文はこの戻り値でしか得られない。

    コミットは呼び出し側で監査ログと一緒に行う。
    """
    plaintext = TOKEN_PREFIX + secrets.token_urlsafe(32)
    token = ApiToken(
        id=str(uuid.uuid4()),
        name=name.strip(),
        token_prefix=plaintext[:_PREFIX_LENGTH],
        token_hash=hash_token(plaintext),
        created_by=created_by,
    )
    db.add(token)
    db.flush()
    return token, plaintext


def authenticate_token(db: Session, plaintext: str) -> Optional[ApiToken]:
    """有効なトークンならレコードを返し、最終利用日時を更新する。無効・失効なら None。"""
    if not plaintext.startswith(TOKEN_PREFIX):
        return None
    token = db.scalars(select(ApiToken).where(ApiToken.token_hash == hash_token(plaintext))).first()
    if token is None or not token.is_active:
        return None
    token.last_used_at = datetime.now(timezone.utc)
    db.commit()
    return token


def revoke_token(db: Session, token: ApiToken, revoked_by: Optional[str]) -> None:
    """トークンを失効させる（レコードは監査のため残す）。コミットは呼び出し側で行う。"""
    if token.revoked_at is None:
        token.revoked_at = datetime.now(timezone.utc)
        token.revoked_by = revoked_by
