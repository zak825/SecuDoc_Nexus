import asyncio
import logging
from abc import ABC, abstractmethod
from typing import Any, Optional

import httpx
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


# FakeOcrEngine が返す固定テキスト（架空の通知書）。
FAKE_OCR_TEXT = (
    "市総第12号\n"
    "令和8年4月1日\n"
    "△△株式会社 代表取締役 様\n"
    "○○市長\n"
    "通知書\n"
    "このたびの申請について、下記のとおり決定したので通知します。"
)


class FakeOcrEngine(OcrEngine):
    """固定テキストを返す開発・テスト専用の OCR。APP_ENV=production では選べない。"""

    name = "fake"

    def __init__(self, text: str = FAKE_OCR_TEXT) -> None:
        self._text = text

    async def extract_text(self, file_bytes: bytes, content_type: str) -> str:
        """入力を検証したうえで、ファイルの中身にかかわらず固定テキストを返す。"""
        _validate_input(file_bytes, content_type)
        logger.info("OCR完了: engine=%s chars=%d（固定テキスト）", self.name, len(self._text))
        return self._text


class LocalOcrServiceError(RuntimeError):
    """ローカル OCR サービス（ocr-local）がエラーを返した、または応答が不正。"""


# ファイル種別から、ocr-local に送るときのファイル名の拡張子を決める。
_EXTENSIONS = {
    "application/pdf": ".pdf",
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/tiff": ".tif",
}


class LocalOcrEngine(OcrEngine):
    """閉じたネットワーク内の ocr-local コンテナ（YomiToku・Tesseract）を httpx で呼ぶ。

    オンプレ構成で使う。外部のサービスには一切接続しない。
    """

    name = "local"

    def __init__(self, client: Optional[httpx.AsyncClient] = None) -> None:
        self._client = client

    async def _post(self, url: str, files: dict[str, tuple[str, bytes, str]]) -> httpx.Response:
        timeout = settings.OCR_LOCAL_TIMEOUT_SEC
        if self._client is not None:
            return await self._client.post(url, files=files, timeout=timeout)
        async with httpx.AsyncClient(timeout=timeout) as client:
            return await client.post(url, files=files)

    async def extract_text(self, file_bytes: bytes, content_type: str) -> str:
        """ファイルを ocr-local に送り、読み順に並んだテキストを受け取る。"""
        _validate_input(file_bytes, content_type)
        url = f"{settings.OCR_LOCAL_URL.rstrip('/')}/ocr"
        files = {"file": (f"document{_EXTENSIONS[content_type]}", file_bytes, content_type)}
        try:
            response = await self._post(url, files)
        except httpx.HTTPError:
            logger.exception("ローカル OCR サービスに接続できませんでした。")
            raise
        if response.status_code != 200:
            logger.error("ローカル OCR サービスがエラーを返しました: status=%s", response.status_code)
            raise LocalOcrServiceError(f"ocr-local status={response.status_code}")
        try:
            body = response.json()
        except ValueError as exc:
            raise LocalOcrServiceError("ocr-local の応答が JSON ではありません。") from exc
        text = body.get("text") if isinstance(body, dict) else None
        if not isinstance(text, str):
            raise LocalOcrServiceError("ocr-local の応答に text がありません。")
        logger.info(
            "OCR完了: engine=%s(%s) pages=%s chars=%d service_sec=%s",
            self.name,
            body.get("engine"),
            body.get("pages"),
            len(text),
            body.get("elapsed_sec"),
        )
        return text.strip()


# OCR_ENGINE の値と実装クラスの対応。
OCR_ENGINES: dict[str, type[OcrEngine]] = {
    AzureDocumentIntelligenceEngine.name: AzureDocumentIntelligenceEngine,
    LocalOcrEngine.name: LocalOcrEngine,
    FakeOcrEngine.name: FakeOcrEngine,
}
PLANNED_ENGINES: frozenset[str] = frozenset()
# 本番環境（APP_ENV=production）で選んではいけないエンジン。
DEVELOPMENT_ONLY_ENGINES = frozenset({FakeOcrEngine.name})


def get_ocr_engine(engine_name: Optional[str] = None) -> OcrEngine:
    """OCR_ENGINE 設定（または引数）に対応する OCR エンジンを生成する。

    未対応・不明なエンジンや、本番環境での開発専用エンジンの指定は OCRConfigurationError。
    """
    name = (engine_name if engine_name is not None else settings.OCR_ENGINE).strip().lower()
    if name in DEVELOPMENT_ONLY_ENGINES and settings.APP_ENV.strip().lower() == "production":
        raise OCRConfigurationError(
            f"OCR_ENGINE={name} は開発・テスト専用のため APP_ENV=production では使えません。"
        )
    engine_class = OCR_ENGINES.get(name)
    if engine_class is not None:
        return engine_class()
    if name in PLANNED_ENGINES:
        raise OCRConfigurationError(
            f"OCR_ENGINE={name} は未対応です（Phase 2 で実装予定）。"
            f"利用可能: {', '.join(sorted(OCR_ENGINES))}"
        )
    raise OCRConfigurationError(
        f"不明な OCR_ENGINE です: {name!r}。利用可能: {', '.join(sorted(OCR_ENGINES))}"
    )
