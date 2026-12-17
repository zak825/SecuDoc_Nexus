"""文書台帳 CSV と承認済み文書の ZIP 出力（承認者・管理者）。"""

import asyncio
from datetime import date, datetime, timezone
from typing import Optional
from urllib.parse import quote

from fastapi import APIRouter, Depends, Query
from fastapi.responses import Response, StreamingResponse
from sqlalchemy.orm import Session

from app.api.deps import require_roles
from app.core.database import get_db
from app.models.audit_log import AuditAction
from app.models.user import User, UserRole
from app.services.audit_service import record_audit
from app.services.export_service import (
    ExportFilter,
    build_ledger_csv,
    build_zip_entries,
    iter_zip,
    query_approved,
)

router = APIRouter()

require_exporter = require_roles(UserRole.APPROVER, UserRole.ADMIN)


def _filters(
    date_from: Optional[date] = Query(default=None, description="発行日がこの日以降（YYYY-MM-DD）"),
    date_to: Optional[date] = Query(default=None, description="発行日がこの日以前（YYYY-MM-DD）"),
    document_type: Optional[str] = Query(default=None, max_length=64, description="文書種別"),
) -> ExportFilter:
    return ExportFilter(date_from=date_from, date_to=date_to, document_type=document_type or None)


def _attachment(filename: str) -> str:
    """ダウンロード用の Content-Disposition（日本語のファイル名は filename* に入れる）。"""
    return f"attachment; filename=\"{filename.encode('ascii', 'replace').decode().replace('?', '_')}\"; filename*=UTF-8''{quote(filename, safe='')}"


def _stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")


def _record_export(db: Session, user: User, export_format: str, count: int, filters: ExportFilter) -> None:
    record_audit(
        db,
        AuditAction.EXPORTED,
        actor_id=user.id,
        detail={"format": export_format, "count": count, "filters": filters.as_detail()},
    )
    db.commit()


@router.get(
    "/ledger.csv",
    response_class=Response,
    responses={200: {"content": {"text/csv": {}}, "description": "BOM 付き UTF-8 の CSV"}},
)
async def export_ledger(
    filters: ExportFilter = Depends(_filters),
    user: User = Depends(require_exporter),
    db: Session = Depends(get_db),
) -> Response:
    """承認済み文書の文書台帳を CSV で出力する。数式として解釈されうるセルは無害化する。"""
    records = await asyncio.to_thread(query_approved, db, filters)
    body = await asyncio.to_thread(build_ledger_csv, records)
    await asyncio.to_thread(_record_export, db, user, "ledger_csv", len(records), filters)
    return Response(
        content=body,
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": _attachment(f"文書台帳_{_stamp()}.csv"),
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.get(
    "/approved.zip",
    response_class=StreamingResponse,
    responses={200: {"content": {"application/zip": {}}, "description": "<文書種別>/<標準ファイル名> の ZIP"}},
)
async def export_zip(
    filters: ExportFilter = Depends(_filters),
    user: User = Depends(require_exporter),
    db: Session = Depends(get_db),
) -> StreamingResponse:
    """承認済み文書を <文書種別>/<標準ファイル名> の構成の ZIP でストリーミング出力する。"""
    records = await asyncio.to_thread(query_approved, db, filters)
    entries = await asyncio.to_thread(build_zip_entries, records)
    await asyncio.to_thread(_record_export, db, user, "approved_zip", len(entries), filters)
    return StreamingResponse(
        iter_zip(entries),
        media_type="application/zip",
        headers={
            "Content-Disposition": _attachment(f"承認済み文書_{_stamp()}.zip"),
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )
