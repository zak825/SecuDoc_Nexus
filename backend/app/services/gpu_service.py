"""GPU 利用の有無を Ollama の /api/ps（読み込み中のモデルと VRAM 使用量）から判定する（P2-11）。"""

import logging
from typing import Any, Optional

import httpx

from app.core.config import settings

logger = logging.getLogger(__name__)

# 画面表示のための補助情報なので、Ollama が応答しなくても長く待たない。
PS_TIMEOUT_SEC = 2.0


def gpu_in_use_from_ps(body: Any) -> Optional[bool]:
    """/api/ps の応答から判定する。読み込み中のモデルが VRAM を使っていれば True、

    モデルが読み込まれていて VRAM を使っていなければ False（CPU 推論）、モデルが無ければ判定できないので None。
    """
    if not isinstance(body, dict):
        return None
    models = body.get("models")
    if not isinstance(models, list) or not models:
        return None
    vram = [model.get("size_vram") for model in models if isinstance(model, dict)]
    numbers = [value for value in vram if isinstance(value, (int, float))]
    if not numbers:
        return None
    return any(value > 0 for value in numbers)


async def detect_gpu_in_use(client: Optional[httpx.AsyncClient] = None) -> Optional[bool]:
    """Ollama に問い合わせて GPU 利用の有無を返す。問い合わせに失敗したら None（不明）。"""
    url = f"{settings.OLLAMA_BASE_URL.rstrip('/')}/api/ps"
    try:
        if client is not None:
            response = await client.get(url, timeout=PS_TIMEOUT_SEC)
        else:
            async with httpx.AsyncClient(timeout=PS_TIMEOUT_SEC) as own_client:
                response = await own_client.get(url)
        response.raise_for_status()
        return gpu_in_use_from_ps(response.json())
    except (httpx.HTTPError, ValueError):
        logger.warning("Ollama から GPU の利用状況を取得できませんでした。", exc_info=True)
        return None
