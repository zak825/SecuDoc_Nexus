from datetime import datetime
from typing import Any, Optional

from pydantic import BaseModel, ConfigDict, Field

from app.models.audit_log import AuditAction


class AuditLogResponse(BaseModel):
    """監査ログ1件の応答。"""

    model_config = ConfigDict(from_attributes=True)

    id: int
    actor_id: Optional[str] = None
    actor_name: Optional[str] = Field(default=None, description="操作した利用者の表示名（システム処理・API トークンは null）")
    action: AuditAction
    document_id: Optional[str] = None
    document_filename: Optional[str] = Field(default=None, description="対象文書のファイル名")
    detail: Optional[dict[str, Any]] = None
    created_at: datetime
