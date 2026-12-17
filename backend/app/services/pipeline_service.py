import asyncio
import logging
import re
import shutil
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from app.core.config import settings
from app.schemas.document import DocumentMetadata, DocumentStatus, FieldCheck
from app.services.ocr_service import OcrEngine, get_ocr_engine
from app.services.pdf_metadata import write_pdf_metadata
from app.services.rule_extractor import extract_rule_fields
from app.services.slm_service import SLMService
from app.services.validation_service import ValidationService

logger = logging.getLogger(__name__)

# 承認前の隔離領域。AI の判定結果（確信度）に関わらず、承認されるまではここから出さない。
QUARANTINE_DIR = "QUARANTINE"
# 承認後の保存先。人が承認したときだけ移動する。
APPROVED_DIR = "APPROVED"
UNKNOWN_TYPE_DIR = "未分類"
UNKNOWN_VALUE = "不明"

# 利用者に見せる定型エラーメッセージ（例外の詳細や内部パスはログにだけ出す）。
OCR_FAILED_MESSAGE = "OCR処理に失敗しました。管理者にお問い合わせください。"
SAVE_FAILED_MESSAGE = "ファイルの保存に失敗しました。管理者にお問い合わせください。"
SLM_EMPTY_MESSAGE = "SLMからメタデータを取得できなかったため要確認として登録しました。"

_UNSAFE_PATH_CHARS = re.compile(r'[\\/:*?"<>|\x00-\x1f]')


class FileMoveError(RuntimeError):
    """ファイル移動の検証に失敗した（元ファイルは保持されている）。"""


class UnsafePathError(FileMoveError):
    """保存ルートの外を指すパスが組み立てられた（パストラバーサルの疑い）。"""


class ApprovalValidationError(ValueError):
    """承認に必要なメタデータ（文書種別・発行日）が欠けている。"""


def validate_approval_metadata(metadata: DocumentMetadata) -> None:
    """承認に必須の項目（文書種別・発行日）がそろっているか確認する。欠けていれば ApprovalValidationError。"""
    if not metadata.document_type or not metadata.issue_date:
        raise ApprovalValidationError("承認には document_type と issue_date が必要です。")


def sanitize_path_segment(value: Optional[str], fallback: str) -> str:
    """フォルダ名・ファイル名に使えない文字を取り除き、空なら fallback を返す。"""
    if not value:
        return fallback
    cleaned = _UNSAFE_PATH_CHARS.sub("_", value).strip().strip(".")
    return cleaned or fallback


def storage_root() -> Path:
    """保存ルート（STORAGE_BASE_DIR）の絶対パスを返す。"""
    return Path(settings.STORAGE_BASE_DIR).resolve()


def ensure_within_storage(path: Path) -> Path:
    """path を解決し、保存ルート配下であることを検証して返す。

    配下でなければ UnsafePathError を送出する。
    """
    root = storage_root()
    resolved = path.resolve()
    if resolved != root and not resolved.is_relative_to(root):
        raise UnsafePathError(f"保存ルートの外を指すパスは扱えません: {resolved}")
    return resolved


def build_quarantine_filename(original_filename: str, document_id: str) -> str:
    """承認前の隔離領域で使うファイル名 {document_id[:8]}_{safe_filename} を返す。"""
    original_name = Path(original_filename).name or "document"
    safe_original = sanitize_path_segment(original_name, "document")
    return f"{document_id[:8]}_{safe_original}"


def build_standardized_filename(metadata: DocumentMetadata, original_filename: str) -> str:
    """承認後の標準ファイル名 {issue_date}_{sender}_{document_type}_{document_number}{ext} を返す。

    None の項目は「不明」で埋める。拡張子は元ファイルのものを小文字で引き継ぐ。
    """
    ext = Path(Path(original_filename).name).suffix.lower()
    parts = [
        sanitize_path_segment(metadata.issue_date, UNKNOWN_VALUE),
        sanitize_path_segment(metadata.sender, UNKNOWN_VALUE),
        sanitize_path_segment(metadata.document_type, UNKNOWN_VALUE),
        sanitize_path_segment(metadata.document_number, UNKNOWN_VALUE),
    ]
    return "_".join(parts) + ext


def build_quarantine_path(original_filename: str, document_id: str) -> Path:
    """承認前の保存先 storage/QUARANTINE/{document_id[:8]}_{safe_filename} を返す。

    PENDING・AWAITING_APPROVAL・NEEDS_REVIEW・FAILED のいずれも、確信度にかかわらずここに置く。
    """
    filename = build_quarantine_filename(original_filename, document_id)
    return ensure_within_storage(storage_root() / QUARANTINE_DIR / filename)


def build_approved_path(metadata: DocumentMetadata, original_filename: str) -> Path:
    """承認後の保存先 storage/APPROVED/<文書種別>/<標準ファイル名> を返す。"""
    type_dir = sanitize_path_segment(metadata.document_type, UNKNOWN_TYPE_DIR)
    filename = build_standardized_filename(metadata, original_filename)
    return ensure_within_storage(storage_root() / APPROVED_DIR / type_dir / filename)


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
    """親ディレクトリを作成してバイト列を書き込み、書き込みサイズを検証する。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    written = path.stat().st_size
    if written != len(data):
        path.unlink(missing_ok=True)
        raise FileMoveError(f"保存後のサイズが一致しません: expected={len(data)} actual={written}")


def _move_file_safely(source: Path, destination: Path) -> None:
    """コピー → 存在＆サイズ検証 → 元ファイル削除 の順で移動する（NFR-02）。

    検証に失敗した場合はコピー先を消し、元ファイルは残したまま FileMoveError を送出する。
    """
    if not source.is_file():
        raise FileNotFoundError(f"移動元ファイルが存在しません: {source}")

    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, destination)

    if not destination.is_file():
        raise FileMoveError(f"コピー後のファイルが見つかりません: {destination}")
    source_size = source.stat().st_size
    destination_size = destination.stat().st_size
    if source_size != destination_size:
        destination.unlink(missing_ok=True)
        raise FileMoveError(
            f"コピー後のサイズが一致しません: src={source_size} dst={destination_size}"
        )

    source.unlink()


@dataclass(frozen=True)
class StageTimings:
    """解析の段階ごとの所要時間（秒）。精度評価（eval）と性能の記録に使う。"""

    ocr_sec: float
    slm_sec: float
    total_sec: float


@dataclass(frozen=True)
class AnalysisResult:
    """解析（OCR → SLM → 検証）の結果。"""

    status: DocumentStatus
    metadata: Optional[DocumentMetadata]
    error_message: Optional[str]
    # 段階ごとの所要時間。解析に入る前に失敗した場合（ファイル欠落・時間切れ）は None。
    timings: Optional[StageTimings] = None
    # 項目ごとの自動判定（P2-02）。SLM まで進まなかった場合は None。
    field_checks: Optional[dict[str, FieldCheck]] = None
    # Ollama に問い合わせた回数（リトライ率の計測用）。SLM まで進まなかった場合は None。
    slm_attempts: Optional[int] = None


async def save_to_quarantine(file_bytes: bytes, filename: str, document_id: str) -> str:
    """アップロードされたファイルを storage/QUARANTINE/{id8}_{name} に保存し、そのパスを返す。

    同名があれば連番を付けて上書きを防ぐ。保存後にサイズを検証し、失敗したら FileMoveError。
    """
    destination = build_quarantine_path(filename, document_id)
    destination = await asyncio.to_thread(_ensure_unique_path, destination)
    await asyncio.to_thread(_write_bytes, destination, file_bytes)
    logger.info("隔離領域に保存しました: id=%s", document_id)
    return destination.as_posix()


def read_stored_file(path: str) -> bytes:
    """保存ルート配下のファイルを読み込む（同期処理。to_thread から呼ぶ）。"""
    return ensure_within_storage(Path(path)).read_bytes()


class DocumentPipelineService:
    """OCR → SLM → 検証 を実行し、承認時のファイル移動も担う。"""

    def __init__(
        self,
        ocr_engine: Optional[OcrEngine] = None,
        slm_service: Optional[SLMService] = None,
        validation_service: Optional[ValidationService] = None,
    ) -> None:
        # OCR エンジンは初回利用時に OCR_ENGINE 設定から生成する（設定誤りは FAILED として記録）。
        self._ocr_engine = ocr_engine
        self.slm_service = slm_service or SLMService()
        self.validation_service = validation_service or ValidationService()

    def _get_ocr_engine(self) -> OcrEngine:
        """OCR エンジンを返す。未生成なら設定から生成する。"""
        if self._ocr_engine is None:
            self._ocr_engine = get_ocr_engine()
        return self._ocr_engine

    async def analyze_document(
        self,
        file_bytes: bytes,
        content_type: str,
        document_id: str,
    ) -> AnalysisResult:
        """OCR → SLM → 検証 を実行し、承認前のステータスとメタデータを返す（ファイルは動かさない）。

        確信度が閾値以上かつ必須項目がそろえば AWAITING_APPROVAL、それ以外は NEEDS_REVIEW。
        OCR に失敗したら FAILED。AI の判定だけで APPROVED にはしない（Human-in-the-Loop）。
        """
        logger.info("解析開始: id=%s size=%d", document_id, len(file_bytes))
        started = time.perf_counter()
        try:
            ocr_text = await self._get_ocr_engine().extract_text(file_bytes, content_type)
        except Exception:
            ocr_sec = time.perf_counter() - started
            logger.exception("OCR段階で失敗しました: id=%s ocr_sec=%.2f", document_id, ocr_sec)
            return AnalysisResult(
                status=DocumentStatus.FAILED,
                metadata=None,
                error_message=OCR_FAILED_MESSAGE,
                timings=StageTimings(ocr_sec=ocr_sec, slm_sec=0.0, total_sec=ocr_sec),
            )
        ocr_done = time.perf_counter()
        ocr_sec = ocr_done - started
        logger.info("OCR完了: id=%s ocr_sec=%.2f chars=%d", document_id, ocr_sec, len(ocr_text))

        if not ocr_text.strip():
            logger.warning("OCRテキストが空でした: id=%s", document_id)

        rules = extract_rule_fields(ocr_text)
        extraction = await self.slm_service.extract(ocr_text)
        raw_metadata = extraction.fields
        slm_sec = time.perf_counter() - ocr_done
        logger.info(
            "SLM完了: id=%s slm_sec=%.2f attempts=%d", document_id, slm_sec, extraction.attempts
        )

        outcome = self.validation_service.evaluate(
            raw_metadata,
            ocr_text,
            rules=rules,
            prefer_rules=settings.SLM_FIELDS_MODE == "rules",
        )
        metadata = outcome.metadata
        status = (
            DocumentStatus.NEEDS_REVIEW
            if metadata.needs_review
            else DocumentStatus.AWAITING_APPROVAL
        )
        timings = StageTimings(
            ocr_sec=ocr_sec, slm_sec=slm_sec, total_sec=time.perf_counter() - started
        )
        logger.info(
            "解析完了: id=%s status=%s confidence=%.2f ocr_sec=%.2f slm_sec=%.2f total_sec=%.2f",
            document_id,
            status.value,
            metadata.confidence_score,
            timings.ocr_sec,
            timings.slm_sec,
            timings.total_sec,
        )
        return AnalysisResult(
            status=status,
            metadata=metadata,
            error_message=None if raw_metadata else SLM_EMPTY_MESSAGE,
            timings=timings,
            field_checks=outcome.field_checks,
            slm_attempts=extraction.attempts,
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
        文書種別・発行日が欠けていれば ApprovalValidationError を送出する。
        """
        validate_approval_metadata(metadata)
        if not current_path:
            raise FileNotFoundError("移動元ファイルのパスが記録されていません。")

        source = ensure_within_storage(Path(current_path))
        destination = build_approved_path(metadata, original_filename)

        if source == destination:
            if not source.is_file():
                raise FileNotFoundError(f"移動元ファイルが存在しません: {source}")
            logger.info("移動先が現在地と同一のため移動をスキップ: id=%s", document_id)
            return destination.as_posix()

        destination = await asyncio.to_thread(_ensure_unique_path, destination)
        await asyncio.to_thread(_move_file_safely, source, destination)
        logger.info("承認移動完了: id=%s -> %s", document_id, destination)

        if settings.WRITE_PDF_METADATA and destination.suffix.lower() == ".pdf":
            try:
                await asyncio.to_thread(write_pdf_metadata, destination, metadata, document_id)
            except Exception:
                # プロパティの書き込みは補助機能。失敗しても承認と移動は完了しているので止めない。
                logger.warning("PDF へのメタデータ書き込みに失敗しました（承認は完了）: id=%s", document_id, exc_info=True)
        return destination.as_posix()


_pipeline_singleton: Optional[DocumentPipelineService] = None


def get_pipeline_service() -> DocumentPipelineService:
    """FastAPI の Depends から利用する共有インスタンス。"""
    global _pipeline_singleton
    if _pipeline_singleton is None:
        _pipeline_singleton = DocumentPipelineService()
    return _pipeline_singleton
