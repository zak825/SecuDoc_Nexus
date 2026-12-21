import asyncio
import logging
from contextlib import asynccontextmanager, suppress
from typing import AsyncIterator

from typing import Awaitable, Callable

from fastapi import FastAPI, Request, Response
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from app import __version__
from app.api.docs import create_docs_router
from app.api.v1.endpoints.system import health_router
from app.api.v1.router import api_router
from app.core.config import settings
from app.core.database import SessionLocal, init_db
from app.core.security import CSRF_COOKIE, CSRF_HEADER, csrf_tokens_match, get_jwt_secret
from app.services.pipeline_service import get_pipeline_service
from app.services.queue_service import DocumentQueue
from app.services.slm_service import SLMService

logger = logging.getLogger(__name__)


def configure_app_logging(level: str) -> None:
    """アプリのロガー（app.*）を標準エラーに出す。

    uvicorn は自分のロガーしか設定しないため、設定しないと解析の所要時間などの INFO が
    docker compose logs に出ない。文書本文や個人情報はもともとログに出さない。
    """
    app_logger = logging.getLogger("app")
    app_logger.setLevel(level.upper())
    if not app_logger.handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s"))
        app_logger.addHandler(handler)
        app_logger.propagate = False


configure_app_logging(settings.LOG_LEVEL)


async def warm_up_model() -> None:
    """起動時に裏で Ollama のモデルを読み込む。失敗してもログに残すだけで、アプリは止めない。"""
    try:
        await SLMService().warm_up()
    except asyncio.CancelledError:
        raise
    except Exception:
        logger.exception("起動時のモデル読み込みで想定外のエラーが発生しました。")


@asynccontextmanager
async def lifespan(application: FastAPI) -> AsyncIterator[None]:
    """起動時に設定確認・マイグレーション・解析キューの起動・モデルの読み込みを行い、終了時に止める。"""
    # 本番で JWT_SECRET が無ければここで起動を止める。
    get_jwt_secret()
    init_db()
    queue = DocumentQueue(
        session_factory=SessionLocal,
        pipeline_factory=get_pipeline_service,
        concurrency=settings.OLLAMA_MAX_CONCURRENCY,
        timeout_sec=settings.PROCESS_TIMEOUT_SEC,
    )
    application.state.document_queue = queue
    await queue.start()
    warmup_task: asyncio.Task[None] | None = None
    if settings.OLLAMA_WARMUP_ON_STARTUP:
        warmup_task = asyncio.create_task(warm_up_model(), name="ollama-warmup")
    application.state.warmup_task = warmup_task
    try:
        yield
    finally:
        if warmup_task is not None and not warmup_task.done():
            warmup_task.cancel()
            with suppress(asyncio.CancelledError):
                await warmup_task
        await queue.stop()


app = FastAPI(
    title="公文書自動フォルダ分けシステム REST API",
    description="公文書自動フォルダ分けシステム REST API",
    version=__version__,
    lifespan=lifespan,
    # /docs は CSRF ヘッダーを自動で付ける独自版を使う（app/api/docs.py）。
    docs_url=None,
)

# CSRF 検査をしないメソッドと、セッションがまだ無いため対象外にするパス。
CSRF_SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
CSRF_EXEMPT_PATHS = frozenset({f"{settings.API_V1_STR}/auth/login"})
CSRF_FAILED = "CSRF トークンが不正です。画面を再読み込みしてください。"


@app.middleware("http")
async def csrf_protect(
    request: Request, call_next: Callable[[Request], Awaitable[Response]]
) -> Response:
    """ダブルサブミット方式の CSRF 対策。GET 以外の API は Cookie とヘッダーの一致を求める。

    フロントエンドは同一オリジンの /api だけを呼ぶため、CORS は許可しない。
    """
    path = request.url.path
    if (
        request.method not in CSRF_SAFE_METHODS
        and path.startswith(settings.API_V1_STR)
        and path not in CSRF_EXEMPT_PATHS
        and not csrf_tokens_match(
            request.cookies.get(CSRF_COOKIE), request.headers.get(CSRF_HEADER)
        )
    ):
        return JSONResponse(status_code=403, content={"detail": CSRF_FAILED})
    return await call_next(request)


@app.exception_handler(RequestValidationError)
async def validation_exception_handler(
    request: Request,
    exc: RequestValidationError,
) -> JSONResponse:
    return JSONResponse(
        status_code=422,
        content={"detail": jsonable_encoder(exc.errors())},
    )


@app.exception_handler(Exception)
async def unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    logger.exception("未処理の例外が発生しました: %s", request.url.path)
    return JSONResponse(
        status_code=500,
        content={"detail": "内部エラーが発生しました。"},
    )


app.include_router(api_router, prefix=settings.API_V1_STR)
app.include_router(health_router, tags=["system"])
app.include_router(create_docs_router(app.openapi_url or "/openapi.json", app.title))
