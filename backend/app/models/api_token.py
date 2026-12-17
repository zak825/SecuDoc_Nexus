from datetime import datetime, timezone
from typing import Optional

from sqlalchemy import DateTime, ForeignKey, String
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class ApiToken(Base):
    """外部システム連携用の読み取り専用 API トークン（管理者が発行）。

    平文は発行時に1回だけ表示し、DB には SHA-256 のハッシュだけを保存する。
    """

    __tablename__ = "api_tokens"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    # 画面で見分けるための先頭部分（例: sdn_AbCd1234）。秘密ではない。
    token_prefix: Mapped[str] = mapped_column(String(16), nullable=False)
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True, index=True)
    created_by: Mapped[Optional[str]] = mapped_column(
        String(36), ForeignKey("users.id", name="fk_api_tokens_created_by_users"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utcnow)
    last_used_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    revoked_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    revoked_by: Mapped[Optional[str]] = mapped_column(
        String(36), ForeignKey("users.id", name="fk_api_tokens_revoked_by_users"), nullable=True
    )

    @property
    def is_active(self) -> bool:
        """失効していなければ True。"""
        return self.revoked_at is None
