from datetime import datetime
from typing import Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.core.security import PASSWORD_MIN_LENGTH
from app.models.user import UserRole

USERNAME_PATTERN = r"^[A-Za-z0-9_.\-]{3,64}$"


def _validate_password_strength(value: str) -> str:
    """パスワードの最低条件（長さ・空白のみ不可）を確認する。"""
    if len(value) < PASSWORD_MIN_LENGTH:
        raise ValueError(f"パスワードは {PASSWORD_MIN_LENGTH} 文字以上にしてください。")
    if not value.strip():
        raise ValueError("空白だけのパスワードは使えません。")
    return value


class LoginRequest(BaseModel):
    """ログインの入力。"""

    username: str = Field(..., min_length=1, max_length=64)
    password: str = Field(..., min_length=1, max_length=256)


class ChangePasswordRequest(BaseModel):
    """本人によるパスワード変更の入力。"""

    current_password: str = Field(..., min_length=1, max_length=256)
    new_password: str = Field(..., max_length=256)

    @field_validator("new_password")
    @classmethod
    def check_strength(cls, value: str) -> str:
        return _validate_password_strength(value)


class UserCreate(BaseModel):
    """管理者による利用者作成の入力。初期パスワードは初回ログイン時に変更させる。"""

    username: str = Field(..., pattern=USERNAME_PATTERN, description="半角英数字と _ . - の3〜64文字")
    display_name: str = Field(..., min_length=1, max_length=128)
    role: UserRole
    initial_password: str = Field(..., max_length=256)

    @field_validator("initial_password")
    @classmethod
    def check_strength(cls, value: str) -> str:
        return _validate_password_strength(value)


class UserUpdate(BaseModel):
    """管理者による利用者情報の変更。指定した項目だけ変える。"""

    display_name: Optional[str] = Field(default=None, min_length=1, max_length=128)
    role: Optional[UserRole] = None
    is_active: Optional[bool] = None


class ResetPasswordRequest(BaseModel):
    """管理者によるパスワード初期化の入力。"""

    new_password: str = Field(..., max_length=256)

    @field_validator("new_password")
    @classmethod
    def check_strength(cls, value: str) -> str:
        return _validate_password_strength(value)


class UserResponse(BaseModel):
    """利用者情報の応答。パスワードハッシュは含めない。"""

    model_config = ConfigDict(from_attributes=True)

    id: str
    username: str
    display_name: str
    role: UserRole
    is_active: bool
    must_change_password: bool
    locked_until: Optional[datetime] = None
    created_at: datetime
    updated_at: datetime
