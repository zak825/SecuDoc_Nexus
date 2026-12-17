"""動作環境の情報（/api/v1/system/info）と死活監視（/health）。"""

import logging

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.orm import Session

from app import __version__
from app.api.deps import get_current_user, get_document_queue
from app.core.config import settings
from app.core.database import get_db
from app.models.user import User
from app.schemas.system import HealthResponse, SystemInfoResponse
from app.services.gpu_service import detect_gpu_in_use
from app.services.queue_service import DocumentQueue

logger = logging.getLogger(__name__)

router = APIRouter()
# /health はプロキシ（Caddy）や Compose の healthcheck から認証なしで呼ぶため、/api/v1 の外に置く。
health_router = APIRouter()


@router.get("/info", response_model=SystemInfoResponse)
async def system_info(
    _: User = Depends(get_current_user),
    queue: DocumentQueue = Depends(get_document_queue),
) -> SystemInfoResponse:
    """OCR エンジン・モデル・バージョン・GPU 利用の有無などを返す（ログイン済み）。

    GPU 利用の有無は Ollama の /api/ps（読み込み中のモデルの VRAM 使用量）で判定する。
    接続先 URL や秘密情報は返さない。
    """
    return SystemInfoResponse(
        version=__version__,
        ocr_engine=settings.OCR_ENGINE.strip().lower(),
        ollama_model=settings.OLLAMA_MODEL,
        slm_fields_mode=settings.SLM_FIELDS_MODE,
        confidence_threshold=settings.CONFIDENCE_THRESHOLD,
        queue_pending=queue.pending_count,
        max_upload_mb=settings.MAX_UPLOAD_MB,
        gpu_configured=settings.GPU_ENABLED,
        gpu_in_use=await detect_gpu_in_use(),
    )


@health_router.get(
    "/health",
    response_model=HealthResponse,
    responses={503: {"model": HealthResponse, "description": "DB に接続できない"}},
)
def health(db: Session = Depends(get_db)) -> HealthResponse | JSONResponse:
    """API と DB が応答するかを返す（認証なし）。失敗の詳細はログにだけ出す。"""
    try:
        db.execute(text("SELECT 1"))
    except Exception:
        logger.exception("ヘルスチェックで DB に接続できませんでした。")
        return JSONResponse(status_code=503, content={"status": "error"})
    return HealthResponse(status="ok")
