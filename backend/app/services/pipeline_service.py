import asyncio
import logging
import re
import shutil
import uuid
from pathlib import Path, PurePosixPath
from typing import Optional

from app.core.config import settings
from app.schemas.document import (
    DocumentMetadata,
    DocumentProcessResponse,
    DocumentStatus,
)
from app.services.ocr_service import OCRService
from app.services.slm_service import SLMService
from app.services.validation_service import ValidationService

logger = logging.getLogger(__name__)

NEEDS_REVIEW_DIR = "NEEDS_REVIEW"
APPROVED_DIR = "APPROVED"
UNKNOWN_TYPE_DIR = "未分類"
UNKNOWN_VALUE = "不明"

_UNSAFE_PATH_CHARS = re.compile(r'[\\/:*?"<>|\x00-\x1f]')


class FileMoveError(RuntimeError):
    """ファイル移動の検証に失敗した（元ファイルは保持されている）。"""


def sanitize_path_segment(value: Optional[str], fallback: str) -> str:
    """フォルダ名・ファイル名に使えない文字を取り除き、空なら fallback を返す。"""
    if not value:
        return fallback
    cleaned = _UNSAFE_PATH_CHARS.sub("_", value).strip().strip(".")
    return cleaned or fallback


def _storage_base() -> PurePosixPath:
    return PurePosixPath(Path(settings.STORAGE_BASE_DIR).as_posix())


def build_standardized_filename(
    metadata: DocumentMetadata,
    original_filename: str,
    document_id: str,
) -> str:
    """保存用の標準ファイル名を返す。

    - needs_review=False: {issue_date}_{sender}_{document_type}_{document_number}{ext}
      （None の項目は「不明」で埋める）
    - needs_review=True : {document_id[:8]}_{元のファイル名}（衝突防止）
    """
    original_name = Path(original_filename).name or "document"
    safe_original = sanitize_path_segment(original_name, "document")

    if metadata.needs_review:
        return f"{document_id[:8]}_{safe_original}"

    ext = Path(original_name).suffix.lower()
    parts = [
        sanitize_path_segment(metadata.issue_date, UNKNOWN_VALUE),
        sanitize_path_segment(metadata.sender, UNKNOWN_VALUE),
        sanitize_path_segment(metadata.document_type, UNKNOWN_VALUE),
        sanitize_path_segment(metadata.document_number, UNKNOWN_VALUE),
    ]
    return "_".join(parts) + ext


def build_destination_path(
    metadata: DocumentMetadata,
    original_filename: str,
    document_id: str,
) -> str:
    """要確認なら NEEDS_REVIEW/、確定可能なら APPROVED/<文書種別>/ に振り分ける。"""
    base = _storage_base()
    filename = build_standardized_filename(metadata, original_filename, document_id)
    if metadata.needs_review:
        return (base / NEEDS_REVIEW_DIR / filename).as_posix()
    type_dir = sanitize_path_segment(metadata.document_type, UNKNOWN_TYPE_DIR)
    return (base / APPROVED_DIR / type_dir / filename).as_posix()


def _ensure_unique_path(path: Path) -> Path:
    """同名ファイルがあれば _1, _2 ... を付けて上書きを防ぐ。"""
    if not path.exists():
        return path
    stem, suffix = path.stem, path.suffix
    for index in range(1, 10_000):
        candidate = path.with_name(f"{stem}_{index}{suffix}")
        if not candidate.exists():
            return candidate
    raise FileMoveError(f"一意なファイル名を確保できませんでした: {path}")


def _write_bytes(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def _move_file_safely(source: Path, destination: Path) -> None:
    """コピー → 存在＆サイズ検証 → 元ファイル削除 の順で移動する（NFR-02）。"""
    if not source.is_file():
        raise FileNotFoundError(f"移動元ファイルが存在しません: {source}")

    destination.parent.mkdir(parents=True, exist_ok=True)

    shutil.copy2(source, destination)

    if not destination.is_file():
        raise FileMoveError(f"コピー後のファイルが見つかりません: {destination}")
    source_size = source.stat().st_size
    destination_size = destination.stat().st_size
    if source_size != destination_size:
        try:
            destination.unlink()
        finally:
            pass
        raise FileMoveError(
            f"コピー後のサイズが一致しません: src={source_size} dst={destination_size}"
        )

    source.unlink()


class DocumentPipelineService:
    """OCR → SLM → 検証 → 保存 を一貫して実行し、承認時のファイル移動も担う。"""

    def __init__(
        self,
        ocr_service: Optional[OCRService] = None,
        slm_service: Optional[SLMService] = None,
        validation_service: Optional[ValidationService] = None,
    ) -> None:
        self.ocr_service = ocr_service or OCRService()
        self.slm_service = slm_service or SLMService()
        self.validation_service = validation_service or ValidationService()

    async def process_document(
        self,
        file_bytes: bytes,
        filename: str,
    ) -> DocumentProcessResponse:
        document_id = str(uuid.uuid4())
        safe_filename = Path(filename).name or "document"
        logger.info("処理開始: id=%s file=%s size=%d", document_id, safe_filename, len(file_bytes))

        try:
            ocr_text = await self.ocr_service.analyze_document(file_bytes)
        except Exception as exc:
            logger.exception("OCR段階で失敗しました: id=%s", document_id)
            return DocumentProcessResponse(
                document_id=document_id,
                filename=safe_filename,
                status=DocumentStatus.FAILED,
                metadata=None,
                destination_path=None,
                error_message=f"OCR処理に失敗しました: {exc}",
            )

        if not ocr_text.strip():
            logger.warning("OCRテキストが空でした: id=%s", document_id)

        raw_metadata = await self.slm_service.extract_metadata(ocr_text)
        metadata = self.validation_service.validate_and_score(raw_metadata, ocr_text)

        destination = Path(build_destination_path(metadata, safe_filename, document_id))
        try:
            destination = await asyncio.to_thread(_ensure_unique_path, destination)
            await asyncio.to_thread(_write_bytes, destination, file_bytes)
        except OSError as exc:
            logger.exception("ファイル保存に失敗しました: id=%s dest=%s", document_id, destination)
            return DocumentProcessResponse(
                document_id=document_id,
                filename=safe_filename,
                status=DocumentStatus.FAILED,
                metadata=metadata,
                destination_path=None,
                error_message=f"ファイル保存に失敗しました: {exc}",
            )

        status = (
            DocumentStatus.NEEDS_REVIEW if metadata.needs_review else DocumentStatus.PENDING
        )
        error_message = None
        if not raw_metadata:
            error_message = "SLMからメタデータを取得できなかったため要確認として登録しました。"

        destination_str = destination.as_posix()
        logger.info(
            "処理完了: id=%s status=%s confidence=%.2f dest=%s",
            document_id,
            status.value,
            metadata.confidence_score,
            destination_str,
        )
        return DocumentProcessResponse(
            document_id=document_id,
            filename=safe_filename,
            status=status,
            metadata=metadata,
            destination_path=destination_str,
            error_message=error_message,
        )

    async def approve_and_move_document(
        self,
        document_id: str,
        original_filename: str,
        current_path: Optional[str],
        metadata: DocumentMetadata,
    ) -> str:
        """承認済みメタデータに基づき APPROVED/<文書種別>/<標準ファイル名> へ安全に移動し、新パスを返す。

        移動は「コピー → 存在＆サイズ検証 → 元ファイル削除」の順で行い、
        検証に失敗した場合は元ファイルを残したまま例外を送出する。
        """
        if not current_path:
            raise FileNotFoundError("移動元ファイルのパスが記録されていません。")

        approved_metadata = metadata.model_copy(
            update={"needs_review": False, "confidence_score": 1.0}
        )
        source = Path(current_path)
        destination = Path(
            build_destination_path(approved_metadata, original_filename, document_id)
        )

        if source.resolve() == destination.resolve():
            if not source.is_file():
                raise FileNotFoundError(f"移動元ファイルが存在しません: {source}")
            logger.info("移動先が現在地と同一のため移動をスキップ: %s", source)
            return destination.as_posix()

        destination = await asyncio.to_thread(_ensure_unique_path, destination)
        await asyncio.to_thread(_move_file_safely, source, destination)

        logger.info("承認移動完了: id=%s %s -> %s", document_id, source, destination)
        return destination.as_posix()


_pipeline_singleton: Optional[DocumentPipelineService] = None


def get_pipeline_service() -> DocumentPipelineService:
    """FastAPI の Depends から利用する共有インスタンス。"""
    global _pipeline_singleton
    if _pipeline_singleton is None:
        _pipeline_singleton = DocumentPipelineService()
    return _pipeline_singleton
