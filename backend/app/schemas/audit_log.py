from datetime import datetime
from typing import Any, Optional

from pydantic import BaseModel, ConfigDict

from app.models.audit_log import AuditAction


class AuditLogResponse(BaseModel):
    """監査ログ1件の応答。"""

    model_config = ConfigDict(from_attributes=True)

    id: int
    actor_id: Optional[str] = None
    action: AuditAction
    document_id: Optional[str] = None
    detail: Optional[dict[str, Any]] = None
    created_at: datetime
