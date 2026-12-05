import logging
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, UploadFile
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.models.document import DocumentRecord
from app.schemas.document import (
    DocumentMetadata,
    DocumentProcessResponse,
    DocumentStatus,
)
from app.services.pipeline_service import (
    ApprovalValidationError,
    DocumentPipelineService,
    FileMoveError,
    get_pipeline_service,
)

logger = logging.getLogger(__name__)

router = APIRouter()

ALLOWED_EXTENSIONS = {".pdf", ".png", ".jpg", ".jpeg", ".tiff"}
ALLOWED_CONTENT_TYPES = {
    "application/pdf",
    "image/png",
    "image/jpeg",
    "image/tiff",
}
# ブラウザや一部クライアントは種別を判定できないとこれを送るため、拡張子検証に委ねる。
GENERIC_CONTENT_TYPES = {"", "application/octet-stream"}


def _validate_upload(upload: UploadFile) -> None:
    filename = upload.filename or ""
    if not filename:
        raise HTTPException(status_code=400, detail="ファイル名がありません。")

    extension = Path(filename).suffix.lower()
    if extension not in ALLOWED_EXTENSIONS:
        raise HTTPException(
            status_code=400,
            detail=(
                "対応していない拡張子です。"
                f"許可: {', '.join(sorted(ALLOWED_EXTENSIONS))}"
            ),
        )

    content_type = (upload.content_type or "").split(";", 1)[0].strip().lower()
    if content_type not in GENERIC_CONTENT_TYPES and content_type not in ALLOWED_CONTENT_TYPES:
        raise HTTPException(
            status_code=400,
            detail=f"対応していないMIMEタイプです: {content_type}",
        )


def _get_record_or_404(db: Session, document_id: str) -> DocumentRecord:
    record = db.get(DocumentRecord, document_id)
    if record is None:
        raise HTTPException(status_code=404, detail="指定された文書が見つかりません。")
    return record


@router.get("", response_model=list[DocumentProcessResponse])
async def list_documents(
    status: Optional[DocumentStatus] = Query(
        default=None, description="処理状態で絞り込む（例: NEEDS_REVIEW）"
    ),
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
) -> list[DocumentProcessResponse]:
    """文書一覧を新しい順に返す。status で絞り込める。"""
    stmt = select(DocumentRecord).order_by(DocumentRecord.created_at.desc())
    if status is not None:
        stmt = stmt.where(DocumentRecord.status == status.value)
    stmt = stmt.offset(offset).limit(limit)
    records = db.scalars(stmt).all()
    return [record.to_response() for record in records]


@router.post("/upload", response_model=DocumentProcessResponse)
async def upload_document(
    file: UploadFile,
    pipeline: DocumentPipelineService = Depends(get_pipeline_service),
    db: Session = Depends(get_db),
) -> DocumentProcessResponse:
    """PDFまたは画像を受け取り、OCR → SLM → 検証 → 保存 を実行して結果を記録する。"""
    _validate_upload(file)

    content = await file.read()
    if not content:
        raise HTTPException(status_code=400, detail="空のファイルは受け付けません。")

    filename = Path(file.filename or "").name
    response = await pipeline.process_document(content, filename)

    record = DocumentRecord.from_response(response)
    db.add(record)
    db.commit()
    db.refresh(record)
    return record.to_response()


@router.get("/{document_id}", response_model=DocumentProcessResponse)
async def get_document(
    document_id: str,
    db: Session = Depends(get_db),
) -> DocumentProcessResponse:
    """文書IDに対応する処理状態とメタデータを返す。"""
    return _get_record_or_404(db, document_id).to_response()


@router.post("/{document_id}/approve", response_model=DocumentProcessResponse)
async def approve_document(
    document_id: str,
    metadata: DocumentMetadata,
    pipeline: DocumentPipelineService = Depends(get_pipeline_service),
    db: Session = Depends(get_db),
) -> DocumentProcessResponse:
    """人手で修正したメタデータで確定し、ファイルを APPROVED 配下へ安全に移動する。"""
    record = _get_record_or_404(db, document_id)

    approved_metadata = metadata.model_copy(
        update={"needs_review": False, "confidence_score": 1.0}
    )

    try:
        new_path = await pipeline.approve_and_move_document(
            document_id=document_id,
            original_filename=record.filename,
            current_path=record.destination_path,
            metadata=approved_metadata,
        )
    except ApprovalValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except FileNotFoundError as exc:
        logger.warning("承認対象のファイルがありません: id=%s %s", document_id, exc)
        raise HTTPException(
            status_code=409,
            detail=f"承認対象のファイルが見つかりません: {exc}",
        ) from exc
    except (FileMoveError, OSError) as exc:
        logger.exception("承認時のファイル移動に失敗しました: id=%s", document_id)
        raise HTTPException(
            status_code=500,
            detail=f"ファイル移動に失敗しました: {exc}",
        ) from exc

    record.apply_metadata(approved_metadata)
    record.status = DocumentStatus.APPROVED.value
    record.destination_path = new_path
    record.is_manually_corrected = True
    record.error_message = None
    db.commit()
    db.refresh(record)
    return record.to_response()
