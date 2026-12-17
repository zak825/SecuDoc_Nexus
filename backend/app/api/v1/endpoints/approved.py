"""外部システム連携用の承認済み文書 API（承認者、または管理者が発行した読み取り専用 API トークン）。"""

import asyncio
from datetime import date, timezone
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import FileResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import ApprovedReader, get_approved_reader
from app.core.database import get_db
from app.models.audit_log import AuditAction
from app.models.document import DocumentRecord
from app.schemas.document import DocumentStatus
from app.schemas.export import ApprovedDocumentResponse
from app.services.audit_service import record_audit
from app.services.export_service import relative_storage_path
from app.services.pipeline_service import FileMoveError, ensure_within_storage
from app.services.queue_service import content_type_for

router = APIRouter()

NOT_FOUND = "指定された承認済み文書が見つかりません。"
FILE_NOT_FOUND = "文書のファイルが見つかりません。管理者にお問い合わせください。"


def _to_response(record: DocumentRecord) -> ApprovedDocumentResponse:
    relative = relative_storage_path(record.destination_path)
    approved_at = record.approved_at
    if approved_at is not None and approved_at.tzinfo is None:
        approved_at = approved_at.replace(tzinfo=timezone.utc)
    return ApprovedDocumentResponse(
        document_id=record.document_id,
        document_type=record.document_type,
        issue_date=record.issue_date,
        document_number=record.document_number,
        sender=record.sender,
        recipient=record.recipient,
        standardized_filename=Path(relative).name if relative else "",
        destination_path=relative,
        approved_at=approved_at,
        is_manually_corrected=record.is_manually_corrected,
    )


def _get_approved_or_404(db: Session, document_id: str) -> DocumentRecord:
    record = db.get(DocumentRecord, document_id)
    if record is None or record.status != DocumentStatus.APPROVED.value:
        raise HTTPException(status_code=404, detail=NOT_FOUND)
    return record


def _record(db: Session, reader: ApprovedReader, action: AuditAction, document_id: Optional[str], detail: dict[str, object]) -> None:
    record_audit(
        db,
        action,
        actor_id=reader.actor_id,
        document_id=document_id,
        detail={**reader.audit_detail(), **detail},
    )
    db.commit()


@router.get("", response_model=list[ApprovedDocumentResponse])
def list_approved(
    date_from: Optional[date] = Query(default=None, description="発行日がこの日以降"),
    date_to: Optional[date] = Query(default=None, description="発行日がこの日以前"),
    document_type: Optional[str] = Query(default=None, max_length=64),
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    reader: ApprovedReader = Depends(get_approved_reader),
    db: Session = Depends(get_db),
) -> list[ApprovedDocumentResponse]:
    """承認済み文書を承認日時の新しい順に返す。呼び出しは監査ログ（EXPORTED）に残す。"""
    stmt = select(DocumentRecord).where(DocumentRecord.status == DocumentStatus.APPROVED.value)
    if date_from is not None:
        stmt = stmt.where(DocumentRecord.issue_date >= date_from.isoformat())
    if date_to is not None:
        stmt = stmt.where(DocumentRecord.issue_date <= date_to.isoformat())
    if document_type:
        stmt = stmt.where(DocumentRecord.document_type == document_type)
    stmt = stmt.order_by(DocumentRecord.approved_at.desc()).offset(offset).limit(limit)
    records = list(db.scalars(stmt).all())
    _record(db, reader, AuditAction.EXPORTED, None, {"format": "approved_api", "count": len(records)})
    return [_to_response(record) for record in records]


@router.get("/{document_id}", response_model=ApprovedDocumentResponse)
def get_approved(
    document_id: str,
    reader: ApprovedReader = Depends(get_approved_reader),
    db: Session = Depends(get_db),
) -> ApprovedDocumentResponse:
    """承認済み文書1件のメタデータを返す。承認前の文書は 404。"""
    record = _get_approved_or_404(db, document_id)
    _record(db, reader, AuditAction.EXPORTED, document_id, {"format": "approved_api"})
    return _to_response(record)


@router.get(
    "/{document_id}/file",
    response_class=FileResponse,
    responses={200: {"content": {"application/pdf": {}, "image/png": {}, "image/jpeg": {}, "image/tiff": {}}}},
)
async def download_approved_file(
    document_id: str,
    reader: ApprovedReader = Depends(get_approved_reader),
    db: Session = Depends(get_db),
) -> FileResponse:
    """承認済み文書のファイルをダウンロードさせる。保存ルート配下であることを確かめてから返す。"""
    record = await asyncio.to_thread(_get_approved_or_404, db, document_id)
    try:
        path = ensure_within_storage(Path(record.destination_path or ""))
        if not record.destination_path or not await asyncio.to_thread(path.is_file):
            raise FileNotFoundError(document_id)
    except (FileNotFoundError, FileMoveError):
        raise HTTPException(status_code=404, detail=FILE_NOT_FOUND) from None
    await asyncio.to_thread(_record, db, reader, AuditAction.FILE_VIEWED, document_id, {"download": True})
    return FileResponse(
        path,
        media_type=content_type_for(path.name) or "application/octet-stream",
        filename=path.name,
        headers={"X-Content-Type-Options": "nosniff", "Cache-Control": "no-store"},
    )
