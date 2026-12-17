"""ローカル OCR サービス。バックエンドから閉じたネットワーク（internal）経由で呼ばれる。

POST /ocr にファイルを送るとテキストを返す。GET /health はモデルを読み込み終えたら ok を返す。
モデルの重みはイメージに含めてあり、実行時にインターネットへは出ない。
"""

import asyncio
import logging
import sys
import time
from contextlib import asynccontextmanager
from typing import AsyncIterator, Optional

from fastapi import Depends, FastAPI, File, HTTPException, Request, UploadFile
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from app.config import settings
from app.engines import OcrBackend, create_backend
from app.render import SUPPORTED_CONTENT_TYPES, UnsupportedDocumentError, iter_pages

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
logger = logging.getLogger("ocr-local")

# 拡張子から種別を決める（バックエンドは検証済みのファイルだけを送る）。
_EXTENSION_TYPES = {
    ".pdf": "application/pdf",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".tif": "image/tiff",
    ".tiff": "image/tiff",
}
OCR_FAILED = "OCR に失敗しました。"


class OcrResponse(BaseModel):
    """OCR の結果。text はページの区切りに空行を入れる。"""

    text: str
    pages: int
    engine: str
    elapsed_sec: float


class HealthResponse(BaseModel):
    status: str
    engine: str


def _max_rss_mb() -> Optional[float]:
    """プロセスの最大メモリ使用量（MB）。Linux 以外では None（計測用のログに出す）。"""
    if sys.platform.startswith("linux"):
        import resource

        return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024
    return None


@asynccontextmanager
async def lifespan(application: FastAPI) -> AsyncIterator[None]:
    """起動時にモデルを読み込む（初回の OCR が遅くならないように）。"""
    started = time.perf_counter()
    application.state.backend = await asyncio.to_thread(
        create_backend,
        settings.ENGINE,
        settings.DEVICE,
        settings.TESSERACT_LANG,
        settings.READING_ORDER,
        settings.MODEL_DIR or None,
    )
    # CPU とメモリを使い切らないよう、OCR は1件ずつ処理する。
    application.state.lock = asyncio.Lock()
    logger.info(
        "OCR エンジンを読み込みました: engine=%s device=%s load_sec=%.1f max_rss_mb=%s",
        settings.ENGINE,
        settings.DEVICE,
        time.perf_counter() - started,
        _max_rss_mb(),
    )
    yield


app = FastAPI(title="SecuDoc Nexus ローカル OCR", version="0.3.0", lifespan=lifespan, docs_url=None, redoc_url=None)


def get_backend(request: Request) -> OcrBackend:
    backend: OcrBackend = request.app.state.backend
    return backend


def get_lock(request: Request) -> asyncio.Lock:
    lock: asyncio.Lock = request.app.state.lock
    return lock


def _content_type(upload: UploadFile) -> str:
    declared = (upload.content_type or "").split(";", 1)[0].strip().lower()
    if declared in SUPPORTED_CONTENT_TYPES:
        return declared
    name = (upload.filename or "").lower()
    for extension, content_type in _EXTENSION_TYPES.items():
        if name.endswith(extension):
            return content_type
    raise HTTPException(status_code=400, detail="対応していない形式です。")


def _run_ocr(backend: OcrBackend, data: bytes, content_type: str) -> tuple[str, int]:
    """ページごとに OCR してつなげる（同期処理。to_thread から呼ぶ）。"""
    texts: list[str] = []
    for index, image in enumerate(iter_pages(data, content_type, settings.PDF_DPI, settings.MAX_PAGES), start=1):
        started = time.perf_counter()
        texts.append(backend.recognize(image))
        logger.info(
            "ページ %d を読み取りました: %dx%d sec=%.2f max_rss_mb=%s",
            index,
            image.width,
            image.height,
            time.perf_counter() - started,
            _max_rss_mb(),
        )
    return "\n\n".join(text for text in texts if text), len(texts)


@app.get("/health", response_model=HealthResponse)
def health(request: Request) -> HealthResponse | JSONResponse:
    """モデルを読み込み終えていれば ok。"""
    if getattr(request.app.state, "backend", None) is None:
        return JSONResponse(status_code=503, content={"status": "loading", "engine": settings.ENGINE})
    return HealthResponse(status="ok", engine=settings.ENGINE)


@app.post("/ocr", response_model=OcrResponse)
async def ocr(
    file: UploadFile = File(...),
    backend: OcrBackend = Depends(get_backend),
    lock: asyncio.Lock = Depends(get_lock),
) -> OcrResponse:
    """PDF・画像を受け取り、読み順に並べたテキストを返す。文書の内容はログに出さない。"""
    content_type = _content_type(file)
    limit = settings.MAX_UPLOAD_MB * 1024 * 1024
    data = await file.read(limit + 1)
    if not data:
        raise HTTPException(status_code=400, detail="空のファイルです。")
    if len(data) > limit:
        raise HTTPException(status_code=413, detail="ファイルが大きすぎます。")

    started = time.perf_counter()
    async with lock:
        try:
            text, pages = await asyncio.to_thread(_run_ocr, backend, data, content_type)
        except UnsupportedDocumentError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except Exception as exc:
            logger.exception("OCR に失敗しました: content_type=%s size=%d", content_type, len(data))
            raise HTTPException(status_code=500, detail=OCR_FAILED) from exc
    elapsed = time.perf_counter() - started
    logger.info("OCR 完了: engine=%s pages=%d chars=%d sec=%.2f", backend.name, pages, len(text), elapsed)
    return OcrResponse(text=text, pages=pages, engine=backend.name, elapsed_sec=round(elapsed, 3))
