from typing import Literal, Optional

from pydantic import BaseModel, Field


class HealthResponse(BaseModel):
    """死活監視の応答（認証なし。内部の詳細は返さない）。"""

    status: Literal["ok", "error"]


class SystemInfoResponse(BaseModel):
    """画面のフッターや管理画面に表示する動作環境の情報。接続先 URL や秘密情報は含めない。"""

    version: str = Field(..., examples=["0.3.0"])
    ocr_engine: str = Field(..., description="azure / local / fake", examples=["azure"])
    ollama_model: str = Field(..., examples=["llama3:8b-instruct-q4_K_M"])
    slm_fields_mode: str = Field(..., examples=["rules"])
    confidence_threshold: float = Field(..., examples=[0.85])
    queue_pending: int = Field(..., description="解析を待っている文書の件数（キュー内）")
    max_upload_mb: int = Field(..., description="アップロード1件あたりのサイズ上限（MB）")
    gpu_in_use: Optional[bool] = Field(
        default=None, description="Ollama が GPU を使っているか（P2-11 で判定。未判定は null）"
    )
