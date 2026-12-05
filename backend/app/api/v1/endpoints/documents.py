import asyncio
import io
import logging
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, UploadFile
from pypdf import PdfReader
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.api.deps import get_current_user, get_document_queue, require_roles
from app.core.config import settings
from app.core.database import get_db
from app.models.audit_log import AuditAction
from app.models.document import DocumentRecord
from app.models.user import User, UserRole
from app.schemas.document import (
    DocumentMetadata,
    DocumentProcessResponse,
    DocumentStatus,
)
from app.services.audit_service import record_audit
from app.services.pipeline_service import (
    SAVE_FAILED_MESSAGE,
    ApprovalValidationError,
    DocumentPipelineService,
    FileMoveError,
    get_pipeline_service,
    save_to_quarantine,
    validate_approval_metadata,
)
from app.services.queue_service import DocumentQueue

logger = logging.getLogger(__name__)

router = APIRouter()

# 拡張子ごとの正規 MIME タイプと、ファイル先頭のマジックバイト。
EXTENSION_CONTENT_TYPES: dict[str, str] = {
    ".pdf": "application/pdf",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".tif": "image/tiff",
    ".tiff": "image/tiff",
}
MAGIC_BYTES: dict[str, tuple[bytes, ...]] = {
    "application/pdf": (b"%PDF-",),
    "image/png": (b"\x89PNG\r\n\x1a\n",),
    "image/jpeg": (b"\xff\xd8\xff",),
    "image/tiff": (b"II*\x00", b"MM\x00*"),
}
ALLOWED_EXTENSIONS = set(EXTENSION_CONTENT_TYPES)
# ブラウザや一部クライアントは種別を判定できないとこれを送るため、拡張子とマジックバイトで判定する。
GENERIC_CONTENT_TYPES = {"", "application/octet-stream"}
# 承認操作を受け付けるステータス。
APPROVABLE_STATUSES = {
    DocumentStatus.AWAITING_APPROVAL.value,
    DocumentStatus.NEEDS_REVIEW.value,
}
PDF_ENCRYPTED = "パスワード付き（暗号化された）PDF は受け付けられません。解除してから登録してください。"
PDF_NO_PAGES = "ページのない PDF は受け付けられません。"
PDF_BROKEN = "PDF ファイルが壊れているため読み込めません。"
SEGREGATION_OF_DUTIES = "自分で登録した文書は承認できません。別の承認者に依頼してください。"
NOT_APPROVABLE = "この文書は承認できない状態です。"

require_registrar = require_roles(UserRole.REGISTRAR)
require_approver = require_roles(UserRole.APPROVER)


def _validate_upload_headers(upload: UploadFile) -> str:
    """ファイル名・拡張子・申告された MIME タイプを検証し、期待する MIME タイプを返す。"""
    filename = upload.filename or ""
    if not Path(filename).name:
        raise HTTPException(status_code=400, detail="ファイル名がありません。")

    extension = Path(filename).suffix.lower()
    expected_type = EXTENSION_CONTENT_TYPES.get(extension)
    if expected_type is None:
        raise HTTPException(
            status_code=400,
            detail=(
                "対応していない拡張子です。"
                f"許可: {', '.join(sorted(ALLOWED_EXTENSIONS))}"
            ),
        )

    content_type = (upload.content_type or "").split(";", 1)[0].strip().lower()
    if content_type not in GENERIC_CONTENT_TYPES and content_type != expected_type:
        raise HTTPException(
            status_code=400,
            detail=f"拡張子と MIME タイプが一致しません: {extension} / {content_type}",
        )
    return expected_type


def _validate_magic_bytes(content: bytes, expected_type: str) -> None:
    """ファイル先頭のマジックバイトが拡張子の種別と一致するか検証する。"""
    signatures = MAGIC_BYTES[expected_type]
    if not any(content.startswith(signature) for signature in signatures):
        raise HTTPException(
            status_code=400,
            detail="ファイルの中身が拡張子の種別と一致しません。",
        )


def _inspect_pdf(content: bytes) -> Optional[str]:
    """PDF を pypdf で開き、受け付けられない理由（無ければ None）を返す（同期処理）。"""
    try:
        reader = PdfReader(io.BytesIO(content), strict=False)
        if reader.is_encrypted:
            return PDF_ENCRYPTED
        if len(reader.pages) == 0:
            return PDF_NO_PAGES
    except Exception:
        # 破損した PDF は pypdf がさまざまな例外を送出するため、まとめて扱う（中身はログに出さない）。
        logger.warning("PDF を読み込めませんでした（破損の疑い）。", exc_info=True)
        return PDF_BROKEN
    return None


async def _validate_pdf(content: bytes) -> None:
    """破損・暗号化・ページなしの PDF を 400 で弾く（FR-01 の事前エラー判定）。"""
    problem = await asyncio.to_thread(_inspect_pdf, content)
    if problem is not None:
        raise HTTPException(status_code=400, detail=problem)


async def _read_limited(upload: UploadFile, limit_mb: int) -> bytes:
    """上限+1 バイトまで読み込み、上限を超えていれば 413 を返す。"""
    limit = limit_mb * 1024 * 1024
    content = await upload.read(limit + 1)
    if len(content) > limit:
        raise HTTPException(
            status_code=413,
            detail=f"ファイルサイズが上限（{limit_mb} MB）を超えています。",
        )
    return content


def _get_record_or_404(db: Session, document_id: str) -> DocumentRecord:
    """文書IDでレコードを取得し、無ければ 404 を送出する。"""
    record = db.get(DocumentRecord, document_id)
    if record is None:
        raise HTTPException(status_code=404, detail="指定された文書が見つかりません。")
    return record


def _save_record(db: Session, record: DocumentRecord) -> None:
    """レコードを確定して最新状態を読み直す（同期処理。to_thread から呼ぶ）。"""
    db.add(record)
    db.commit()
    db.refresh(record)


def _requeue_failed(db: Session, document_id: str, registrar_id: str) -> bool:
    """FAILED の文書を PENDING に戻し（条件付き UPDATE）、RETRY を監査ログに残す。戻せたら True。"""
    result = db.execute(
        update(DocumentRecord)
        .where(
            DocumentRecord.document_id == document_id,
            DocumentRecord.status == DocumentStatus.FAILED.value,
        )
        .values(status=DocumentStatus.PENDING.value, error_message=None)
        .execution_options(synchronize_session=False)
    )
    if result.rowcount != 1:
        db.rollback()
        return False
    record_audit(db, AuditAction.RETRY, actor_id=registrar_id, document_id=document_id)
    db.commit()
    return True


def _claim_for_approval(
    db: Session, document_id: str, expected_status: str, approver_id: str
) -> bool:
    """ステータスが expected_status のままなら APPROVED に切り替える（条件付き UPDATE）。

    同時に承認された場合、切り替えられるのは1人だけ。切り替えられたら True。
    """
    result = db.execute(
        update(DocumentRecord)
        .where(
            DocumentRecord.document_id == document_id,
            DocumentRecord.status == expected_status,
        )
        .values(
            status=DocumentStatus.APPROVED.value,
            approved_by=approver_id,
            approved_at=datetime.now(timezone.utc),
        )
        .execution_options(synchronize_session=False)
    )
    db.commit()
    return result.rowcount == 1


def _release_claim(db: Session, document_id: str, previous_status: str) -> None:
    """ファイル移動に失敗したとき、承認の確保を取り消して元のステータスに戻す。"""
    db.execute(
        update(DocumentRecord)
        .where(
            DocumentRecord.document_id == document_id,
            DocumentRecord.status == DocumentStatus.APPROVED.value,
        )
        .values(status=previous_status, approved_by=None, approved_at=None)
        .execution_options(synchronize_session=False)
    )
    db.commit()


def _finalize_approval(
    db: Session,
    record: DocumentRecord,
    metadata: DocumentMetadata,
    destination_path: str,
    approver: User,
) -> None:
    """承認内容をレコードに反映し、監査ログ（修正の有無と内容・移動先）と一緒に確定する。"""
    db.refresh(record)
    approved_at = record.approved_at
    corrections = record.corrections_from_ai(metadata)
    record.mark_approved(metadata, destination_path, approved_by=approver.id)
    if approved_at is not None:
        record.approved_at = approved_at
    record_audit(
        db,
        AuditAction.APPROVED,
        actor_id=approver.id,
        document_id=record.document_id,
        detail={
            "uploaded_by": record.uploaded_by,
            "is_manually_corrected": record.is_manually_corrected,
            "corrections": corrections,
            "destination_path": destination_path,
        },
    )
    db.commit()
    db.refresh(record)


@router.get("", response_model=list[DocumentProcessResponse])
def list_documents(
    status: Optional[DocumentStatus] = Query(
        default=None, description="処理状態で絞り込む（例: NEEDS_REVIEW）"
    ),
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    _: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> list[DocumentProcessResponse]:
    """文書一覧を新しい順に返す。status で絞り込める。"""
    stmt = select(DocumentRecord).order_by(DocumentRecord.created_at.desc())
    if status is not None:
        stmt = stmt.where(DocumentRecord.status == status.value)
    stmt = stmt.offset(offset).limit(limit)
    records = db.scalars(stmt).all()
    return [record.to_response() for record in records]


@router.post("/upload", response_model=DocumentProcessResponse, status_code=202)
async def upload_document(
    file: UploadFile,
    registrar: User = Depends(require_registrar),
    queue: DocumentQueue = Depends(get_document_queue),
    db: Session = Depends(get_db),
) -> DocumentProcessResponse:
    """PDFまたは画像を受け取り、隔離領域に保存して PENDING で登録する（登録担当のみ）。

    解析（OCR → SLM → 検証）はキューで順に行い、AWAITING_APPROVAL / NEEDS_REVIEW / FAILED になる。
    APPROVED にはならない。
    """
    expected_type = _validate_upload_headers(file)
    content = await _read_limited(file, settings.MAX_UPLOAD_MB)
    if not content:
        raise HTTPException(status_code=400, detail="空のファイルは受け付けません。")
    _validate_magic_bytes(content, expected_type)
    if expected_type == "application/pdf":
        await _validate_pdf(content)

    document_id = str(uuid.uuid4())
    filename = Path(file.filename or "").name
    try:
        stored_path = await save_to_quarantine(content, filename, document_id)
    except (OSError, FileMoveError) as exc:
        logger.exception("アップロードの保存に失敗しました: id=%s", document_id)
        raise HTTPException(status_code=500, detail=SAVE_FAILED_MESSAGE) from exc

    record = DocumentRecord.new_pending(document_id, filename, stored_path, registrar.id)
    record_audit(
        db,
        AuditAction.UPLOAD,
        actor_id=registrar.id,
        document_id=document_id,
        detail={"filename": filename, "size": len(content)},
    )
    await asyncio.to_thread(_save_record, db, record)
    queue.enqueue(document_id)
    return record.to_response()


@router.get("/{document_id}", response_model=DocumentProcessResponse)
def get_document(
    document_id: str,
    _: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> DocumentProcessResponse:
    """文書IDに対応する処理状態とメタデータを返す。"""
    return _get_record_or_404(db, document_id).to_response()


@router.post("/{document_id}/approve", response_model=DocumentProcessResponse)
async def approve_document(
    document_id: str,
    metadata: DocumentMetadata,
    approver: User = Depends(require_approver),
    pipeline: DocumentPipelineService = Depends(get_pipeline_service),
    db: Session = Depends(get_db),
) -> DocumentProcessResponse:
    """人が確認・修正したメタデータで確定し、ファイルを APPROVED 配下へ安全に移動する（承認者のみ）。

    - AWAITING_APPROVAL と NEEDS_REVIEW の文書だけを受け付け、それ以外は 409。
    - 自分で登録した文書は承認できない（職務分離、403）。
    - ステータスは条件付き UPDATE で切り替え、同時に承認されても確定するのは1件だけ。
    """
    record = await asyncio.to_thread(_get_record_or_404, db, document_id)
    if record.status not in APPROVABLE_STATUSES:
        raise HTTPException(status_code=409, detail=NOT_APPROVABLE)
    if record.uploaded_by is not None and record.uploaded_by == approver.id:
        raise HTTPException(status_code=403, detail=SEGREGATION_OF_DUTIES)

    approved_metadata = metadata.model_copy(update={"needs_review": False})
    try:
        validate_approval_metadata(approved_metadata)
    except ApprovalValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    previous_status = record.status
    claimed = await asyncio.to_thread(
        _claim_for_approval, db, document_id, previous_status, approver.id
    )
    if not claimed:
        raise HTTPException(status_code=409, detail=NOT_APPROVABLE)

    try:
        new_path = await pipeline.approve_and_move_document(
            document_id=document_id,
            original_filename=record.filename,
            current_path=record.destination_path,
            metadata=approved_metadata,
        )
    except FileNotFoundError as exc:
        logger.warning("承認対象のファイルがありません: id=%s", document_id)
        await asyncio.to_thread(_release_claim, db, document_id, previous_status)
        raise HTTPException(
            status_code=409,
            detail="承認対象のファイルが見つかりません。",
        ) from exc
    except (FileMoveError, OSError) as exc:
        logger.exception("承認時のファイル移動に失敗しました: id=%s", document_id)
        await asyncio.to_thread(_release_claim, db, document_id, previous_status)
        raise HTTPException(
            status_code=500,
            detail="ファイル移動に失敗しました。",
        ) from exc

    try:
        await asyncio.to_thread(
            _finalize_approval, db, record, approved_metadata, new_path, approver
        )
    except Exception:
        logger.exception(
            "ファイル移動後のDB更新に失敗しました。手動で整合を取ってください: id=%s",
            document_id,
        )
        raise
    return record.to_response()


@router.post("/{document_id}/retry", response_model=DocumentProcessResponse, status_code=202)
async def retry_document(
    document_id: str,
    registrar: User = Depends(require_registrar),
    queue: DocumentQueue = Depends(get_document_queue),
    db: Session = Depends(get_db),
) -> DocumentProcessResponse:
    """FAILED の文書を PENDING に戻して再びキューに積む（登録担当のみ）。FAILED 以外は 409。"""
    record = await asyncio.to_thread(_get_record_or_404, db, document_id)
    if record.status != DocumentStatus.FAILED.value:
        raise HTTPException(status_code=409, detail="再処理できるのは FAILED の文書だけです。")
    requeued = await asyncio.to_thread(_requeue_failed, db, document_id, registrar.id)
    if not requeued:
        raise HTTPException(status_code=409, detail="再処理できるのは FAILED の文書だけです。")
    queue.enqueue(document_id)
    await asyncio.to_thread(db.refresh, record)
    return record.to_response()
