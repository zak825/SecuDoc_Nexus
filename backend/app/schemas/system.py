from typing import Literal, Optional

from pydantic import BaseModel, Field


class HealthResponse(BaseModel):
    """死活監視の応答（認証なし。内部の詳細は返さない）。"""

    status: Literal["ok", "error"]


class SystemInfoResponse(BaseModel):
    """画面のフッターや管理画面に表示する動作環境の情報。接続先 URL や秘密情報は含めない。"""

    version: str = Field(..., examples=["0.3.0"])
    ocr_engine: str = Field(..., description="azure / local / fake", examples=["azure"])
    ollama_model: str = Field(..., examples=["qwen2.5:7b-instruct-q4_K_M"])
    slm_fields_mode: str = Field(..., examples=["rules"])
    confidence_threshold: float = Field(..., examples=[0.85])
    queue_pending: int = Field(..., description="解析を待っている文書の件数（キュー内）")
    max_upload_mb: int = Field(..., description="アップロード1件あたりのサイズ上限（MB）")
    gpu_configured: bool = Field(..., description="導入時に GPU を検出して GPU 構成で起動したか（install.sh が設定）")
    gpu_in_use: Optional[bool] = Field(
        default=None,
        description="Ollama が読み込み中のモデルに VRAM を使っているか。モデル未読み込み・取得失敗は null",
    )
