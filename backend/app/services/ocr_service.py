import asyncio
import logging
from abc import ABC, abstractmethod
from typing import Any, Optional

from azure.ai.formrecognizer import DocumentAnalysisClient
from azure.core.credentials import AzureKeyCredential

from app.core.config import settings

logger = logging.getLogger(__name__)

# OCR に渡せるファイル種別（アップロード検証で許可しているものと同じ）。
SUPPORTED_CONTENT_TYPES = frozenset(
    {"application/pdf", "image/png", "image/jpeg", "image/tiff"}
)


class OCRConfigurationError(RuntimeError):
    """OCR エンジンの選択や接続情報の設定に誤りがある。"""


class OcrEngine(ABC):
    """OCR エンジンの共通インターフェース。導入形態に応じて実装を差し替える。"""

    name: str = ""

    @abstractmethod
    async def extract_text(self, file_bytes: bytes, content_type: str) -> str:
        """PDF/画像のバイト列からテキストを抽出して返す。"""


def _validate_input(file_bytes: bytes, content_type: str) -> None:
    """空ファイルと非対応の種別を弾く。"""
    if not file_bytes:
        raise ValueError("OCR対象のファイルが空です。")
    if content_type not in SUPPORTED_CONTENT_TYPES:
        raise ValueError(f"OCRが対応していないファイル種別です: {content_type}")


class AzureDocumentIntelligenceEngine(OcrEngine):
    """Azure AI Document Intelligence (prebuilt-read) でテキストを抽出する。

    Azure VM 導入時に Private Endpoint 経由で利用する想定。
    """

    name = "azure"
    MODEL_ID = "prebuilt-read"

    def __init__(self, client: Optional[DocumentAnalysisClient] = None) -> None:
        self._client = client

    def _get_client(self) -> DocumentAnalysisClient:
        """設定からクライアントを生成する（初回のみ）。接続情報が無ければ例外。"""
        if self._client is not None:
            return self._client

        endpoint = settings.AZURE_DOC_INTELLIGENCE_ENDPOINT.strip()
        key = settings.AZURE_DOC_INTELLIGENCE_KEY.strip()
        if not endpoint or not key:
            raise OCRConfigurationError(
                "AZURE_DOC_INTELLIGENCE_ENDPOINT と AZURE_DOC_INTELLIGENCE_KEY を "
                "環境変数に設定してください。"
            )

        self._client = DocumentAnalysisClient(
            endpoint=endpoint,
            credential=AzureKeyCredential(key),
        )
        return self._client

    def _analyze_sync(self, file_bytes: bytes) -> Any:
        """同期 SDK で解析する（asyncio.to_thread から呼ぶ）。"""
        client = self._get_client()
        poller = client.begin_analyze_document(self.MODEL_ID, document=file_bytes)
        return poller.result()

    @staticmethod
    def _format_result(result: Any) -> str:
        """ページ・行単位でテキストを整形する。行が無ければ content を使う。"""
        pages = getattr(result, "pages", None) or []
        page_texts: list[str] = []
        for page in pages:
            lines = getattr(page, "lines", None) or []
            line_texts = [
                line.content.strip()
                for line in lines
                if getattr(line, "content", None) and line.content.strip()
            ]
            if line_texts:
                page_texts.append("\n".join(line_texts))

        if page_texts:
            return "\n\n".join(page_texts).strip()

        content = getattr(result, "content", None)
        return content.strip() if isinstance(content, str) else ""

    async def extract_text(self, file_bytes: bytes, content_type: str) -> str:
        """PDF/画像のバイト列からテキストを抽出し、ページ・行を整形して返す。"""
        _validate_input(file_bytes, content_type)

        try:
            result = await asyncio.to_thread(self._analyze_sync, file_bytes)
        except OCRConfigurationError:
            logger.error("OCRサービスの設定が不足しています。")
            raise
        except Exception:
            logger.exception("Azure AI Document Intelligence の解析に失敗しました。")
            raise

        text = self._format_result(result)
        logger.info(
            "OCR完了: engine=%s pages=%d chars=%d",
            self.name,
            len(getattr(result, "pages", None) or []),
            len(text),
        )
        return text


# OCR_ENGINE の値と実装クラスの対応。ローカルOCR（YomiToku 等）は Phase 2 で追加する。
OCR_ENGINES: dict[str, type[OcrEngine]] = {
    AzureDocumentIntelligenceEngine.name: AzureDocumentIntelligenceEngine,
}
PLANNED_ENGINES = frozenset({"local"})


def create_ocr_engine(engine_name: Optional[str] = None) -> OcrEngine:
    """OCR_ENGINE 設定（または引数）に対応する OCR エンジンを生成する。"""
    name = (engine_name if engine_name is not None else settings.OCR_ENGINE).strip().lower()
    engine_class = OCR_ENGINES.get(name)
    if engine_class is not None:
        return engine_class()
    if name in PLANNED_ENGINES:
        raise OCRConfigurationError(
            f"OCR_ENGINE={name} は Phase 2 で実装予定のため、現在は利用できません。"
            f"利用可能: {', '.join(sorted(OCR_ENGINES))}"
        )
    raise OCRConfigurationError(
        f"不明な OCR_ENGINE です: {name!r}。利用可能: {', '.join(sorted(OCR_ENGINES))}"
    )
