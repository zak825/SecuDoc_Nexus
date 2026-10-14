from datetime import datetime, timezone
from typing import Optional

from sqlalchemy import Boolean, DateTime, Float, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base
from app.schemas.document import (
    DocumentMetadata,
    DocumentProcessResponse,
    DocumentStatus,
)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class DocumentRecord(Base):
    """文書1件の処理状態・抽出メタデータ・保存先を保持する。"""

    __tablename__ = "documents"

    document_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    filename: Mapped[str] = mapped_column(String(255), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, index=True)

    document_type: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    issue_date: Mapped[Optional[str]] = mapped_column(String(10), nullable=True)
    document_number: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    sender: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    recipient: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)

    confidence_score: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    needs_review: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    destination_path: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    is_manually_corrected: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False
    )
    error_message: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow, onupdate=_utcnow
    )

    @classmethod
    def from_response(cls, response: DocumentProcessResponse) -> "DocumentRecord":
        record = cls(
            document_id=response.document_id,
            filename=response.filename,
            status=response.status.value,
            destination_path=response.destination_path,
            error_message=response.error_message,
            confidence_score=0.0,
            needs_review=True,
        )
        if response.metadata is not None:
            record.apply_metadata(response.metadata)
        return record

    def apply_metadata(self, metadata: DocumentMetadata) -> None:
        self.document_type = metadata.document_type
        self.issue_date = metadata.issue_date
        self.document_number = metadata.document_number
        self.sender = metadata.sender
        self.recipient = metadata.recipient
        self.confidence_score = metadata.confidence_score
        self.needs_review = metadata.needs_review

    def to_metadata(self) -> Optional[DocumentMetadata]:
        if self.status == DocumentStatus.FAILED.value and self.document_type is None:
            return None
        return DocumentMetadata(
            document_type=self.document_type,
            issue_date=self.issue_date,
            document_number=self.document_number,
            sender=self.sender,
            recipient=self.recipient,
            confidence_score=self.confidence_score,
            needs_review=self.needs_review,
        )

    def to_response(self) -> DocumentProcessResponse:
        return DocumentProcessResponse(
            document_id=self.document_id,
            filename=self.filename,
            status=DocumentStatus(self.status),
            metadata=self.to_metadata(),
            destination_path=self.destination_path,
            error_message=self.error_message,
        )
