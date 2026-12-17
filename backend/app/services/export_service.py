"""承認済み文書の出力（文書台帳 CSV・ZIP）。"""

import csv
import io
import logging
import zipfile
from dataclasses import dataclass
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Iterable, Iterator, Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.document import DocumentRecord
from app.schemas.document import DocumentStatus
from app.services.pipeline_service import (
    UNKNOWN_TYPE_DIR,
    FileMoveError,
    ensure_within_storage,
    sanitize_path_segment,
    storage_root,
)

logger = logging.getLogger(__name__)

# 表計算ソフトが数式として解釈する先頭文字（CSV インジェクション対策）。
_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")
LEDGER_HEADER = (
    "文書ID",
    "文書種別",
    "発行日",
    "文書番号",
    "差出人",
    "宛先",
    "標準ファイル名",
    "保存先",
    "登録者",
    "承認者",
    "承認日時",
    "人手修正",
    "AI確信度",
)
MISSING_LIST_NAME = "欠落ファイル一覧.txt"


@dataclass(frozen=True)
class ExportFilter:
    """出力の絞り込み条件（発行日の期間と文書種別）。"""

    date_from: Optional[date] = None
    date_to: Optional[date] = None
    document_type: Optional[str] = None

    def as_detail(self) -> dict[str, Optional[str]]:
        """監査ログに残す形にする。"""
        return {
            "date_from": self.date_from.isoformat() if self.date_from else None,
            "date_to": self.date_to.isoformat() if self.date_to else None,
            "document_type": self.document_type,
        }


def sanitize_csv_cell(value: object) -> str:
    """CSV のセルを文字列にする。数式として解釈される先頭文字なら ' を付けて無害化する。"""
    if value is None:
        return ""
    text = str(value)
    if text.startswith(_FORMULA_PREFIXES):
        return "'" + text
    return text


def query_approved(db: Session, filters: ExportFilter) -> list[DocumentRecord]:
    """承認済みの文書を発行日・承認日時の順に返す。"""
    stmt = select(DocumentRecord).where(DocumentRecord.status == DocumentStatus.APPROVED.value)
    if filters.date_from is not None:
        stmt = stmt.where(DocumentRecord.issue_date >= filters.date_from.isoformat())
    if filters.date_to is not None:
        stmt = stmt.where(DocumentRecord.issue_date <= filters.date_to.isoformat())
    if filters.document_type:
        stmt = stmt.where(DocumentRecord.document_type == filters.document_type)
    stmt = stmt.order_by(DocumentRecord.issue_date, DocumentRecord.approved_at)
    return list(db.scalars(stmt).all())


def relative_storage_path(path: Optional[str]) -> str:
    """保存先を保存ルートからの相対パスにする（外部に内部の絶対パスを出さない）。"""
    if not path:
        return ""
    try:
        return ensure_within_storage(Path(path)).relative_to(storage_root()).as_posix()
    except (FileMoveError, ValueError):
        return ""


def _format_datetime(value: Optional[datetime]) -> str:
    if value is None:
        return ""
    aware = value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    return aware.astimezone(timezone.utc).isoformat(timespec="seconds")


def build_ledger_csv(records: Iterable[DocumentRecord]) -> bytes:
    """文書台帳を BOM 付き UTF-8 の CSV にする（Excel でそのまま開ける）。"""
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\r\n")
    writer.writerow(LEDGER_HEADER)
    for record in records:
        relative = relative_storage_path(record.destination_path)
        writer.writerow(
            [
                sanitize_csv_cell(value)
                for value in (
                    record.document_id,
                    record.document_type,
                    record.issue_date,
                    record.document_number,
                    record.sender,
                    record.recipient,
                    Path(relative).name if relative else "",
                    relative,
                    record.uploader.display_name if record.uploader else "",
                    record.approver.display_name if record.approver else "",
                    _format_datetime(record.approved_at),
                    "あり" if record.is_manually_corrected else "なし",
                    f"{record.confidence_score:.2f}",
                )
            ]
        )
    return ("﻿" + buffer.getvalue()).encode("utf-8")


class _ChunkBuffer(io.RawIOBase):
    """zipfile が書き込んだバイト列をためておき、少しずつ取り出すための書き込み先。"""

    def __init__(self) -> None:
        self._chunks: list[bytes] = []
        self._position = 0

    def writable(self) -> bool:
        return True

    def write(self, data: bytes) -> int:  # type: ignore[override]
        chunk = bytes(data)
        self._chunks.append(chunk)
        self._position += len(chunk)
        return len(chunk)

    def tell(self) -> int:
        return self._position

    def flush(self) -> None:
        return None

    def take(self) -> bytes:
        """たまったバイト列を取り出して空にする。"""
        data = b"".join(self._chunks)
        self._chunks.clear()
        return data


@dataclass(frozen=True)
class ZipEntry:
    """ZIP に入れるファイル（ZIP 内のパスと実ファイル）。"""

    archive_name: str
    path: Optional[Path]
    document_id: str


def build_zip_entries(records: Iterable[DocumentRecord]) -> list[ZipEntry]:
    """承認済み文書を <文書種別>/<標準ファイル名> の構成にする。保存ルート外や欠落は path=None。"""
    entries: list[ZipEntry] = []
    used: set[str] = set()
    for record in records:
        folder = sanitize_path_segment(record.document_type, UNKNOWN_TYPE_DIR)
        path: Optional[Path] = None
        name = sanitize_path_segment(Path(record.destination_path or "").name, record.document_id)
        try:
            if record.destination_path:
                candidate = ensure_within_storage(Path(record.destination_path))
                path = candidate if candidate.is_file() else None
        except FileMoveError:
            logger.warning("保存ルート外のパスは出力しません: id=%s", record.document_id)
        archive_name = f"{folder}/{name}"
        stem, dot, suffix = name.rpartition(".")
        index = 1
        while archive_name in used:
            archive_name = f"{folder}/{stem}_{index}{dot}{suffix}" if dot else f"{folder}/{name}_{index}"
            index += 1
        used.add(archive_name)
        entries.append(ZipEntry(archive_name=archive_name, path=path, document_id=record.document_id))
    return entries


def iter_zip(entries: list[ZipEntry], chunk_size: int = 1024 * 1024) -> Iterator[bytes]:
    """ZIP を少しずつ作りながら返す（全体をメモリに載せない）。ファイル名は UTF-8 フラグ付き。

    欠落したファイルは ZIP に入れず、一覧を「欠落ファイル一覧.txt」に書く。
    """
    buffer = _ChunkBuffer()
    missing: list[str] = []
    with zipfile.ZipFile(buffer, mode="w", compression=zipfile.ZIP_STORED) as archive:
        for entry in entries:
            if entry.path is None:
                missing.append(f"{entry.archive_name}（文書ID {entry.document_id}）")
                continue
            info = zipfile.ZipInfo.from_file(entry.path, arcname=entry.archive_name)
            # 日本語のファイル名は zipfile が UTF-8 フラグ（0x800）を付けて書く。
            with entry.path.open("rb") as source, archive.open(info, mode="w") as target:
                while True:
                    block = source.read(chunk_size)
                    if not block:
                        break
                    target.write(block)
                    data = buffer.take()
                    if data:
                        yield data
            data = buffer.take()
            if data:
                yield data
        if missing:
            logger.warning("ZIP 出力で見つからないファイルが %d 件ありました。", len(missing))
            archive.writestr(MISSING_LIST_NAME, "\r\n".join(missing) + "\r\n")
    remaining = buffer.take()
    if remaining:
        yield remaining
