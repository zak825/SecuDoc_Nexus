"""アップロードされた文書を順番に解析する非同期キュー（Redis や Celery は使わない）。

アプリの lifespan で起動し、OLLAMA_MAX_CONCURRENCY 個のワーカーが PENDING の文書を1件ずつ処理する。
起動時に PENDING のまま残っている文書を積み直す（クラッシュからの復旧）。
"""

import asyncio
import logging
import mimetypes
from pathlib import Path
from typing import Callable, Optional

from sqlalchemy import select, update
from sqlalchemy.orm import Session, sessionmaker

from app.models.audit_log import AuditAction
from app.models.document import DocumentRecord, snapshot_field_checks, snapshot_metadata
from app.schemas.document import DocumentStatus
from app.services.audit_service import record_audit
from app.services.pipeline_service import (
    AnalysisResult,
    DocumentPipelineService,
    FileMoveError,
    read_stored_file,
)

logger = logging.getLogger(__name__)

TIMEOUT_MESSAGE = "処理が制限時間内に終わりませんでした。再処理してください。"
FILE_MISSING_MESSAGE = "保存したファイルが見つからないため処理できませんでした。管理者にお問い合わせください。"
UNEXPECTED_MESSAGE = "処理中にエラーが発生しました。再処理してください。"

# 拡張子から OCR に渡す MIME タイプを決める（アップロード時に検証済み）。
_CONTENT_TYPES: dict[str, str] = {
    ".pdf": "application/pdf",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".tif": "image/tiff",
    ".tiff": "image/tiff",
}


def content_type_for(filename: str) -> str:
    """ファイル名の拡張子から MIME タイプを返す。"""
    extension = Path(filename).suffix.lower()
    return _CONTENT_TYPES.get(extension) or mimetypes.guess_type(filename)[0] or ""


class DocumentQueue:
    """文書 ID を受け取り、ワーカーで解析して結果を DB に反映するキュー。"""

    def __init__(
        self,
        session_factory: sessionmaker[Session],
        pipeline_factory: Callable[[], DocumentPipelineService],
        concurrency: int,
        timeout_sec: float,
    ) -> None:
        self._session_factory = session_factory
        self._pipeline_factory = pipeline_factory
        self._concurrency = max(1, concurrency)
        self._timeout_sec = timeout_sec
        self._queue: asyncio.Queue[str] = asyncio.Queue()
        self._workers: list[asyncio.Task[None]] = []

    @property
    def pending_count(self) -> int:
        """キューで待っている件数。"""
        return self._queue.qsize()

    def enqueue(self, document_id: str) -> None:
        """文書をキューに積む。"""
        self._queue.put_nowait(document_id)

    async def start(self) -> None:
        """PENDING のまま残っている文書を積み直し、ワーカーを起動する。"""
        for document_id in await asyncio.to_thread(self._load_pending_ids):
            self.enqueue(document_id)
        if self.pending_count:
            logger.info("未処理の文書 %d 件をキューに積み直しました。", self.pending_count)
        self._workers = [
            asyncio.create_task(self._worker(index), name=f"document-worker-{index}")
            for index in range(self._concurrency)
        ]

    async def stop(self) -> None:
        """ワーカーを止める。処理中だった文書は PENDING のまま残り、次回起動時に再処理される。"""
        for task in self._workers:
            task.cancel()
        await asyncio.gather(*self._workers, return_exceptions=True)
        self._workers = []

    async def join(self) -> None:
        """キューに積まれた文書がすべて処理されるまで待つ。"""
        await self._queue.join()

    async def drain(self) -> None:
        """ワーカーを使わず、キューに残っている文書をこの場で順に処理する（単発実行・テスト用）。"""
        while not self._queue.empty():
            document_id = self._queue.get_nowait()
            try:
                await self.process(document_id)
            finally:
                self._queue.task_done()

    async def _worker(self, index: int) -> None:
        """キューから1件ずつ取り出して処理し続ける。1件の失敗で止まらない。"""
        while True:
            document_id = await self._queue.get()
            try:
                await self.process(document_id)
            except Exception:
                logger.exception("ワーカー%d で想定外のエラー: id=%s", index, document_id)
            finally:
                self._queue.task_done()

    async def process(self, document_id: str) -> None:
        """1件を解析して結果を反映する。PENDING でなければ何もしない。"""
        target = await asyncio.to_thread(self._load_pending, document_id)
        if target is None:
            logger.info("PENDING ではないため処理を飛ばします: id=%s", document_id)
            return
        filename, stored_path = target

        try:
            if not stored_path:
                raise FileNotFoundError("保存パスが記録されていません。")
            file_bytes = await asyncio.to_thread(read_stored_file, stored_path)
        except (OSError, FileMoveError):
            logger.exception("保存したファイルを読めません: id=%s", document_id)
            result = AnalysisResult(DocumentStatus.FAILED, None, FILE_MISSING_MESSAGE)
        else:
            result = await self._analyze(document_id, filename, file_bytes)

        await asyncio.to_thread(self._save_result, document_id, result)

    async def _analyze(self, document_id: str, filename: str, file_bytes: bytes) -> AnalysisResult:
        """制限時間つきで解析する。時間切れや想定外の例外は FAILED にする。"""
        pipeline = self._pipeline_factory()
        try:
            return await asyncio.wait_for(
                pipeline.analyze_document(file_bytes, content_type_for(filename), document_id),
                timeout=self._timeout_sec,
            )
        except asyncio.TimeoutError:
            logger.error("解析が %s 秒を超えたため FAILED にします: id=%s", self._timeout_sec, document_id)
            return AnalysisResult(DocumentStatus.FAILED, None, TIMEOUT_MESSAGE)
        except Exception:
            logger.exception("解析中に想定外のエラー: id=%s", document_id)
            return AnalysisResult(DocumentStatus.FAILED, None, UNEXPECTED_MESSAGE)

    def _load_pending_ids(self) -> list[str]:
        """PENDING の文書 ID を古い順に返す。"""
        with self._session_factory() as db:
            stmt = (
                select(DocumentRecord.document_id)
                .where(DocumentRecord.status == DocumentStatus.PENDING.value)
                .order_by(DocumentRecord.created_at)
            )
            return list(db.scalars(stmt).all())

    def _load_pending(self, document_id: str) -> Optional[tuple[str, str]]:
        """PENDING の文書なら（ファイル名, 保存パス）を返す。"""
        with self._session_factory() as db:
            record = db.get(DocumentRecord, document_id)
            if record is None or record.status != DocumentStatus.PENDING.value:
                return None
            return record.filename, record.destination_path or ""

    def _save_result(self, document_id: str, result: AnalysisResult) -> None:
        """解析結果を PENDING の文書にだけ反映し（条件付き UPDATE）、EXTRACTED を監査ログに残す。"""
        values: dict[str, object] = {
            "status": result.status.value,
            "error_message": result.error_message,
        }
        if result.metadata is not None:
            metadata = result.metadata
            values.update(
                document_type=metadata.document_type,
                issue_date=metadata.issue_date,
                document_number=metadata.document_number,
                sender=metadata.sender,
                recipient=metadata.recipient,
                confidence_score=metadata.confidence_score,
                needs_review=metadata.needs_review,
                ai_extracted=snapshot_metadata(metadata),
                field_checks=snapshot_field_checks(result.field_checks),
            )
        with self._session_factory() as db:
            updated = db.execute(
                update(DocumentRecord)
                .where(
                    DocumentRecord.document_id == document_id,
                    DocumentRecord.status == DocumentStatus.PENDING.value,
                )
                .values(**values)
                .execution_options(synchronize_session=False)
            )
            if updated.rowcount != 1:
                logger.warning("解析中に状態が変わったため結果を反映しません: id=%s", document_id)
                db.rollback()
                return
            record_audit(
                db,
                AuditAction.EXTRACTED,
                document_id=document_id,
                detail={
                    "status": result.status.value,
                    "ai_extracted": values.get("ai_extracted"),
                    "suspicious_fields": sorted(
                        name
                        for name, check in (result.field_checks or {}).items()
                        if check.suspicious
                    ),
                    "slm_attempts": result.slm_attempts,
                },
            )
            db.commit()
        logger.info("解析結果を反映しました: id=%s status=%s", document_id, result.status.value)
