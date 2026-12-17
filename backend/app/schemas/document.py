from datetime import datetime
from enum import Enum
from typing import Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator


class DocumentStatus(str, Enum):
    """文書の処理状態。AI は APPROVED にせず、確定は必ず人が行う。"""

    PENDING = "PENDING"
    AWAITING_APPROVAL = "AWAITING_APPROVAL"
    NEEDS_REVIEW = "NEEDS_REVIEW"
    APPROVED = "APPROVED"
    FAILED = "FAILED"


class DocumentMetadata(BaseModel):
    """AI抽出結果のコアデータ。"""

    document_type: Optional[str] = Field(
        default=None,
        description='文書種別（例: "申請書", "通知書", "契約書", "請求書", "その他"）',
        examples=["通知書"],
    )
    issue_date: Optional[str] = Field(
        default=None,
        description="発行日（YYYY-MM-DD形式文字列）",
        examples=["2026-04-01"],
    )
    document_number: Optional[str] = Field(
        default=None,
        description="文書番号・発信番号",
        examples=["市総第1号"],
    )
    sender: Optional[str] = Field(
        default=None,
        description="差出人",
        examples=["○○市役所"],
    )
    recipient: Optional[str] = Field(
        default=None,
        description="宛先",
        examples=["△△課"],
    )
    confidence_score: float = Field(
        ...,
        ge=0.0,
        le=1.0,
        description="抽出結果の確信度（0.0〜1.0）",
    )
    needs_review: bool = Field(
        ...,
        description="確信度が閾値未満、または必須項目が欠損している場合に True",
    )

    @field_validator(
        "document_type",
        "document_number",
        "sender",
        "recipient",
        mode="before",
    )
    @classmethod
    def blank_string_to_none(cls, value: Optional[str]) -> Optional[str]:
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @field_validator("issue_date")
    @classmethod
    def validate_issue_date(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        if isinstance(value, str) and not value.strip():
            return None
        try:
            datetime.strptime(value, "%Y-%m-%d")
        except (TypeError, ValueError) as exc:
            raise ValueError("issue_date は YYYY-MM-DD 形式で指定してください。") from exc
        return value


class FieldCheck(BaseModel):
    """抽出した1項目の自動判定。suspicious が True の項目は画面で強調し、人が確認する。

    判定できない（値が無い・対象外）ものは None。
    """

    missing: bool = Field(..., description="値が取れていない")
    in_ocr: Optional[bool] = Field(default=None, description="(a) 値が OCR テキストに含まれる")
    truncated: Optional[bool] = Field(
        default=None, description="(b) 値を含む行を整えると値より長い組織名・部署名になる（途中で切れた疑い）"
    )
    rule_match: Optional[bool] = Field(
        default=None, description="(c) 正規表現で取り出した値と SLM の値が一致する"
    )
    allowed_value: Optional[bool] = Field(
        default=None, description="文書種別が決められた5種のいずれか"
    )
    suspicious: bool = Field(..., description="いずれかの判定で疑いがある（欠損を含む）")


class DocumentProcessResponse(BaseModel):
    """文書処理APIのレスポンス。"""

    document_id: str = Field(..., description="文書ID（UUID）")
    filename: str
    status: DocumentStatus
    metadata: Optional[DocumentMetadata] = None
    field_checks: Optional[dict[str, FieldCheck]] = Field(
        default=None, description="項目ごとの自動判定（AI 抽出時点のもの。解析前・OCR 失敗時は null）"
    )
    destination_path: Optional[str] = None
    error_message: Optional[str] = None
    is_manually_corrected: bool = Field(
        default=False, description="承認時に人がAI抽出値を修正したか"
    )
    uploaded_by: Optional[str] = Field(default=None, description="登録担当（認証導入までは null）")
    uploaded_by_name: Optional[str] = Field(default=None, description="登録担当の表示名")
    approved_by: Optional[str] = Field(default=None, description="承認者（認証導入までは null）")
    approved_by_name: Optional[str] = Field(default=None, description="承認者の表示名")
    approved_at: Optional[datetime] = Field(default=None, description="承認日時（UTC）")
    created_at: Optional[datetime] = Field(default=None, description="登録日時（UTC）")
    updated_at: Optional[datetime] = Field(default=None, description="最終更新日時（UTC）")


class StatusCountsResponse(BaseModel):
    """ステータスごとの件数（一覧画面の絞り込みタブに出す）。"""

    counts: dict[DocumentStatus, int]
    total: int


class DocumentMetadataDraft(BaseModel):
    """承認者が画面で修正中の5項目（下書き保存・保存先プレビューの入力）。空欄は null。"""

    document_type: Optional[str] = Field(default=None, max_length=64, examples=["通知書"])
    issue_date: Optional[str] = Field(default=None, description="YYYY-MM-DD", examples=["2026-04-01"])
    document_number: Optional[str] = Field(default=None, max_length=255, examples=["み総第123号"])
    sender: Optional[str] = Field(default=None, max_length=255, examples=["みなと市総務部総務課"])
    recipient: Optional[str] = Field(default=None, max_length=255, examples=["各自治会長"])

    @field_validator("document_type", "document_number", "sender", "recipient", mode="before")
    @classmethod
    def blank_string_to_none(cls, value: Optional[str]) -> Optional[str]:
        if isinstance(value, str):
            stripped = value.strip()
            return stripped or None
        return value

    @field_validator("issue_date")
    @classmethod
    def validate_issue_date(cls, value: Optional[str]) -> Optional[str]:
        if value is None or not value.strip():
            return None
        try:
            datetime.strptime(value, "%Y-%m-%d")
        except ValueError as exc:
            raise ValueError("issue_date は YYYY-MM-DD 形式で指定してください。") from exc
        return value

    def to_metadata(self, confidence_score: float) -> DocumentMetadata:
        """承認時の形（DocumentMetadata）にする。確信度は AI の値を引き継ぐ。"""
        return DocumentMetadata(
            document_type=self.document_type,
            issue_date=self.issue_date,
            document_number=self.document_number,
            sender=self.sender,
            recipient=self.recipient,
            confidence_score=confidence_score,
            needs_review=False,
        )


class DestinationPreviewResponse(BaseModel):
    """承認した場合の標準ファイル名と保存先（保存ルートからの相対パス）。"""

    standardized_filename: str = Field(..., examples=["2026-04-01_みなと市総務部総務課_通知書_み総第123号.pdf"])
    destination_path: str = Field(
        ..., description="保存ルートからの相対パス", examples=["APPROVED/通知書/2026-04-01_みなと市総務部総務課_通知書_み総第123号.pdf"]
    )
    name_conflict: bool = Field(
        ..., description="同名のファイルがすでにある（承認時は末尾に _1 などを付けて保存する）"
    )
    can_approve: bool = Field(..., description="承認に必要な項目（文書種別・発行日）がそろっている")
    missing_fields: list[str] = Field(default_factory=list, description="承認に必要で空の項目")


class BulkApproveRequest(BaseModel):
    """一括承認の対象。AWAITING_APPROVAL の文書だけが承認される。"""

    document_ids: list[str] = Field(..., min_length=1, max_length=100)

    @field_validator("document_ids")
    @classmethod
    def unique_ids(cls, value: list[str]) -> list[str]:
        """重複を除き、順番は保つ。"""
        return list(dict.fromkeys(value))


class BulkApproveFailure(BaseModel):
    """一括承認で承認できなかった文書と理由。"""

    document_id: str
    code: str = Field(
        ...,
        description="NOT_FOUND / NOT_AWAITING_APPROVAL / SEGREGATION_OF_DUTIES / MISSING_REQUIRED / FILE_MISSING / MOVE_FAILED",
    )
    message: str


class BulkApproveResponse(BaseModel):
    """一括承認の結果（文書ごとに成功・失敗を判定する）。"""

    # 応答では常に両方の一覧を返す（OpenAPI でも必須として生成する）。
    model_config = ConfigDict(json_schema_serialization_defaults_required=True)

    succeeded: list[str] = Field(default_factory=list, description="承認できた文書ID")
    failed: list[BulkApproveFailure] = Field(default_factory=list)


def evaluate_needs_review(
    metadata: DocumentMetadata,
    confidence_threshold: float,
) -> bool:
    """確信度不足、または必須項目の欠損があればレビュー対象にする。"""
    required_values = (
        metadata.document_type,
        metadata.issue_date,
        metadata.document_number,
        metadata.sender,
        metadata.recipient,
    )
    missing = any(value is None or not value.strip() for value in required_values)
    return missing or metadata.confidence_score < confidence_threshold
