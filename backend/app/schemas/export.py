from datetime import datetime
from typing import Optional

from pydantic import BaseModel, ConfigDict, Field


class ApprovedDocumentResponse(BaseModel):
    """外部連携用の承認済み文書（保存先は保存ルートからの相対パス）。"""

    model_config = ConfigDict(json_schema_serialization_defaults_required=True)

    document_id: str
    document_type: Optional[str] = None
    issue_date: Optional[str] = None
    document_number: Optional[str] = None
    sender: Optional[str] = None
    recipient: Optional[str] = None
    standardized_filename: str
    destination_path: str = Field(..., description="保存ルートからの相対パス", examples=["APPROVED/通知書/2026-04-01_みなと市_通知書_み総第1号.pdf"])
    approved_at: Optional[datetime] = None
    is_manually_corrected: bool


class ApiTokenCreate(BaseModel):
    """API トークンの発行。名前は連携先が分かるように付ける。"""

    name: str = Field(..., min_length=1, max_length=128, examples=["文書管理システム連携"])


class ApiTokenResponse(BaseModel):
    """API トークンの情報（平文は含めない）。"""

    model_config = ConfigDict(from_attributes=True, json_schema_serialization_defaults_required=True)

    id: str
    name: str
    token_prefix: str
    created_at: datetime
    last_used_at: Optional[datetime] = None
    revoked_at: Optional[datetime] = None


class ApiTokenCreated(ApiTokenResponse):
    """発行直後の応答。token（平文）はこの1回しか表示しない。"""

    token: str = Field(..., description="Authorization: Bearer に入れる値。再表示できないので控えておく")
