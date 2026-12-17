from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any, Optional

from sqlalchemy import JSON, Boolean, DateTime, Float, ForeignKey, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base
from app.schemas.document import (
    DocumentMetadata,
    DocumentProcessResponse,
    DocumentStatus,
    FieldCheck,
)

if TYPE_CHECKING:
    from app.models.user import User


# 抽出5項目。AI 抽出値と承認値の比較（人手修正の判定）に使う。
EXTRACTED_FIELDS = (
    "document_type",
    "issue_date",
    "document_number",
    "sender",
    "recipient",
)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _aware(value: Optional[datetime]) -> Optional[datetime]:
    """タイムゾーンなしの日時（SQLite から読んだ値）を UTC として返す。画面で現地時刻とずれないようにする。"""
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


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
    # 登録担当と承認者（users.id）。同一人物は承認できない（職務分離）。認証導入前の文書は NULL。
    uploaded_by: Mapped[Optional[str]] = mapped_column(
        String(36),
        ForeignKey("users.id", name="fk_documents_uploaded_by_users"),
        nullable=True,
    )
    approved_by: Mapped[Optional[str]] = mapped_column(
        String(36),
        ForeignKey("users.id", name="fk_documents_approved_by_users"),
        nullable=True,
    )
    approved_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    error_message: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    # AI 抽出時点のメタデータ（5項目と確信度）のスナップショット。承認時の修正判定に使う。
    ai_extracted: Mapped[Optional[dict[str, Any]]] = mapped_column(JSON, nullable=True)
    # AI 抽出時点の項目ごとの自動判定（P2-02）。画面で疑わしい項目を強調するのに使う。
    field_checks: Mapped[Optional[dict[str, Any]]] = mapped_column(JSON, nullable=True)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow, onupdate=_utcnow
    )

    # 一覧・詳細に表示名を出すための参照（読み取り専用）。
    uploader: Mapped[Optional["User"]] = relationship(
        "User", foreign_keys=[uploaded_by], lazy="selectin", viewonly=True
    )
    approver: Mapped[Optional["User"]] = relationship(
        "User", foreign_keys=[approved_by], lazy="selectin", viewonly=True
    )

    @classmethod
    def new_pending(
        cls,
        document_id: str,
        filename: str,
        stored_path: str,
        uploaded_by: Optional[str],
    ) -> "DocumentRecord":
        """アップロード直後（解析待ち・PENDING）のレコードを作る。"""
        return cls(
            document_id=document_id,
            filename=filename,
            status=DocumentStatus.PENDING.value,
            destination_path=stored_path,
            error_message=None,
            confidence_score=0.0,
            needs_review=True,
            is_manually_corrected=False,
            uploaded_by=uploaded_by,
        )

    def apply_analysis(
        self,
        status: DocumentStatus,
        metadata: Optional[DocumentMetadata],
        error_message: Optional[str],
        field_checks: Optional[dict[str, FieldCheck]] = None,
    ) -> None:
        """解析結果を反映する。メタデータがあれば AI 抽出値のスナップショットと自動判定も残す。"""
        self.status = status.value
        self.error_message = error_message
        if metadata is not None:
            self.apply_metadata(metadata)
            self.ai_extracted = snapshot_metadata(metadata)
            self.field_checks = snapshot_field_checks(field_checks)

    def apply_metadata(self, metadata: DocumentMetadata) -> None:
        """メタデータの各項目をレコードへ反映する。"""
        self.document_type = metadata.document_type
        self.issue_date = metadata.issue_date
        self.document_number = metadata.document_number
        self.sender = metadata.sender
        self.recipient = metadata.recipient
        self.confidence_score = metadata.confidence_score
        self.needs_review = metadata.needs_review

    def ai_values(self) -> dict[str, Optional[str]]:
        """AI 抽出時点の5項目を返す。スナップショットが無い古い文書は現在の値を使う。"""
        if self.ai_extracted is not None:
            return {field: self.ai_extracted.get(field) for field in EXTRACTED_FIELDS}
        return {field: getattr(self, field) for field in EXTRACTED_FIELDS}

    def corrections_from_ai(self, metadata: DocumentMetadata) -> dict[str, dict[str, Optional[str]]]:
        """AI 抽出値と metadata の差分を {項目: {"before": AI値, "after": 承認値}} で返す。"""
        ai_values = self.ai_values()
        return {
            field: {"before": ai_values[field], "after": getattr(metadata, field)}
            for field in EXTRACTED_FIELDS
            if ai_values[field] != getattr(metadata, field)
        }

    def differs_from(self, metadata: DocumentMetadata) -> bool:
        """AI 抽出値と metadata の5項目のいずれかが異なれば True（人手修正の判定に使う）。"""
        return bool(self.corrections_from_ai(metadata))

    def mark_approved(
        self,
        metadata: DocumentMetadata,
        destination_path: str,
        approved_by: Optional[str] = None,
    ) -> None:
        """承認内容を反映する。AI の確信度は記録として残し、上書きしない。"""
        self.is_manually_corrected = self.differs_from(metadata)
        self.document_type = metadata.document_type
        self.issue_date = metadata.issue_date
        self.document_number = metadata.document_number
        self.sender = metadata.sender
        self.recipient = metadata.recipient
        self.needs_review = False
        self.status = DocumentStatus.APPROVED.value
        self.destination_path = destination_path
        self.approved_by = approved_by
        self.approved_at = _utcnow()
        self.error_message = None

    def to_metadata(self) -> Optional[DocumentMetadata]:
        """レコードを DocumentMetadata に戻す。解析前や OCR 失敗で値が無ければ None。"""
        if self.status == DocumentStatus.PENDING.value:
            return None
        if self.status == DocumentStatus.FAILED.value and self.ai_extracted is None:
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

    def to_field_checks(self) -> Optional[dict[str, FieldCheck]]:
        """保存した自動判定を FieldCheck に戻す。無ければ（解析前・P2-02 より前の文書）None。"""
        if not self.field_checks:
            return None
        return {
            name: FieldCheck.model_validate(value)
            for name, value in self.field_checks.items()
            if isinstance(value, dict)
        }

    def to_response(self) -> DocumentProcessResponse:
        """API レスポンスへ変換する。"""
        return DocumentProcessResponse(
            document_id=self.document_id,
            filename=self.filename,
            status=DocumentStatus(self.status),
            metadata=self.to_metadata(),
            field_checks=self.to_field_checks(),
            destination_path=self.destination_path,
            error_message=self.error_message,
            is_manually_corrected=self.is_manually_corrected,
            uploaded_by=self.uploaded_by,
            uploaded_by_name=self.uploader.display_name if self.uploader else None,
            approved_by=self.approved_by,
            approved_by_name=self.approver.display_name if self.approver else None,
            approved_at=_aware(self.approved_at),
            created_at=_aware(self.created_at),
            updated_at=_aware(self.updated_at),
        )


def snapshot_metadata(metadata: DocumentMetadata) -> dict[str, Any]:
    """AI 抽出結果を JSON に保存できる辞書にする。"""
    snapshot: dict[str, Any] = {field: getattr(metadata, field) for field in EXTRACTED_FIELDS}
    snapshot["confidence_score"] = metadata.confidence_score
    return snapshot


def snapshot_field_checks(
    field_checks: Optional[dict[str, FieldCheck]],
) -> Optional[dict[str, Any]]:
    """自動判定を JSON に保存できる辞書にする。"""
    if field_checks is None:
        return None
    return {name: check.model_dump() for name, check in field_checks.items()}
