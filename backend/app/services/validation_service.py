import logging
import re
import unicodedata
from dataclasses import dataclass
from datetime import date
from typing import TYPE_CHECKING, Any, Optional

from pydantic import ValidationError

from app.core.config import settings
from app.schemas.document import DocumentMetadata, FieldCheck
from app.services.party_normalizer import normalize_party, truncation_suspected

if TYPE_CHECKING:
    # rule_extractor は日付の正規化にこのモジュールを使うため、実行時には import しない（循環 import 回避）。
    from app.services.rule_extractor import RuleFields

logger = logging.getLogger(__name__)

# 和暦の元年（西暦）。元年 = その年。
ERA_START_YEAR = {
    "令和": 2019,
    "平成": 1989,
    "昭和": 1926,
    "大正": 1912,
    "明治": 1868,
}
ERA_ABBREVIATIONS = {"R": "令和", "H": "平成", "S": "昭和", "T": "大正", "M": "明治"}

_ISO_PATTERN = re.compile(r"^(\d{4})[-/.年](\d{1,2})[-/.月](\d{1,2})日?$")
_COMPACT_PATTERN = re.compile(r"^(\d{4})(\d{2})(\d{2})$")
_ERA_PATTERN = re.compile(
    r"^(令和|平成|昭和|大正|明治|[RHSTMrhstm])\s*(元|\d{1,2})\s*[年.\-/]\s*(\d{1,2})\s*[月.\-/]\s*(\d{1,2})\s*日?$"
)

PENALTY_REQUIRED_MISSING = 0.3
PENALTY_DATE_UNPARSABLE = 0.2
PENALTY_OPTIONAL_MISSING = 0.1
# field_checks で疑いのある項目1つあたりの減点。1項目でも疑いがあれば閾値（既定 0.85）を下回る。
PENALTY_SUSPICIOUS_FIELD = 0.2

DOCUMENT_TYPES = ("申請書", "通知書", "契約書", "請求書", "その他")
FIELD_NAMES = ("document_type", "issue_date", "document_number", "sender", "recipient")


@dataclass(frozen=True)
class ValidationOutcome:
    """検証の結果（確信度つきのメタデータと、項目ごとの自動判定）。"""

    metadata: DocumentMetadata
    field_checks: dict[str, FieldCheck]


def _build_check(
    value: Optional[str],
    in_ocr: Optional[bool] = None,
    truncated: Optional[bool] = None,
    rule_match: Optional[bool] = None,
    allowed_value: Optional[bool] = None,
) -> FieldCheck:
    """1項目の判定をまとめ、疑いの有無（suspicious）を決める。"""
    missing = value is None
    suspicious = (
        missing
        or in_ocr is False
        or truncated is True
        or rule_match is False
        or allowed_value is False
    )
    return FieldCheck(
        missing=missing,
        in_ocr=None if missing else in_ocr,
        truncated=None if missing else truncated,
        rule_match=None if missing else rule_match,
        allowed_value=None if missing else allowed_value,
        suspicious=suspicious,
    )


class ValidationService:
    """SLM出力を DocumentMetadata に変換し、確信度と要確認フラグを決める。"""

    def __init__(self, confidence_threshold: Optional[float] = None) -> None:
        self._threshold = confidence_threshold

    @property
    def threshold(self) -> float:
        if self._threshold is not None:
            return self._threshold
        return settings.CONFIDENCE_THRESHOLD

    @staticmethod
    def _clean(value: Any) -> Optional[str]:
        if value is None:
            return None
        if isinstance(value, (list, dict)):
            return None
        text = unicodedata.normalize("NFKC", str(value)).strip()
        if not text or text.lower() in {"null", "none", "不明", "なし", "n/a"}:
            return None
        return text

    @classmethod
    def normalize_issue_date(cls, value: Optional[str]) -> Optional[str]:
        """西暦・和暦・区切り違いを YYYY-MM-DD に正規化する。できなければ None。"""
        if value is None:
            return None
        text = unicodedata.normalize("NFKC", value).strip().replace(" ", "")
        if not text:
            return None

        match = _ISO_PATTERN.match(text)
        if match:
            year, month, day = (int(g) for g in match.groups())
            return cls._to_iso(year, month, day)

        match = _COMPACT_PATTERN.match(text)
        if match:
            year, month, day = (int(g) for g in match.groups())
            return cls._to_iso(year, month, day)

        match = _ERA_PATTERN.match(text)
        if match:
            era_token, era_year_token, month_token, day_token = match.groups()
            era = ERA_ABBREVIATIONS.get(era_token.upper(), era_token)
            start = ERA_START_YEAR.get(era)
            if start is None:
                return None
            era_year = 1 if era_year_token == "元" else int(era_year_token)
            year = start + era_year - 1
            return cls._to_iso(year, int(month_token), int(day_token))

        return None

    @staticmethod
    def _to_iso(year: int, month: int, day: int) -> Optional[str]:
        try:
            return date(year, month, day).isoformat()
        except ValueError:
            return None

    @staticmethod
    def _compact(text: str) -> str:
        """比較用に全角/半角を揃え、空白を除去する。"""
        return re.sub(r"\s+", "", unicodedata.normalize("NFKC", text))

    def _text_present(self, needle: Optional[str], haystack: str) -> bool:
        if not needle:
            return True
        compact_needle = self._compact(needle)
        if not compact_needle:
            return True
        return compact_needle in haystack

    def _date_present(self, raw_date: Optional[str], iso_date: Optional[str], haystack: str) -> bool:
        """日付は表記ゆれが大きいため、複数表現のいずれかがOCRテキストにあれば存在とみなす。"""
        candidates: list[str] = []
        if raw_date:
            candidates.append(raw_date)
        if iso_date:
            year, month, day = (int(part) for part in iso_date.split("-"))
            candidates.extend(
                [
                    iso_date,
                    f"{year}/{month:02d}/{day:02d}",
                    f"{year}/{month}/{day}",
                    f"{year}.{month:02d}.{day:02d}",
                    f"{year}年{month}月{day}日",
                    f"{year}年{month:02d}月{day:02d}日",
                    f"{year}{month:02d}{day:02d}",
                ]
            )
            for era, start in ERA_START_YEAR.items():
                era_year = year - start + 1
                if era_year >= 1:
                    era_label = "元" if era_year == 1 else str(era_year)
                    candidates.append(f"{era}{era_label}年{month}月{day}日")
                    candidates.append(f"{era}{era_label}年{month:02d}月{day:02d}日")
        if not candidates:
            return True
        return any(self._compact(candidate) in haystack for candidate in candidates)

    def validate_and_score(self, raw_data: dict, ocr_text: str) -> DocumentMetadata:
        """SLMの辞書出力を検証し、確信度を計算した DocumentMetadata を返す。"""
        return self.evaluate(raw_data, ocr_text).metadata

    def evaluate(
        self,
        raw_data: dict,
        ocr_text: str,
        rules: Optional["RuleFields"] = None,
        prefer_rules: bool = False,
    ) -> ValidationOutcome:
        """SLM の出力と正規表現の抽出値をまとめ、項目ごとの判定（field_checks）と確信度を計算する。

        - 差出人・宛先は「組織名と部署名まで」に整える（敬称・役職・人名を除く）。
        - 発行日・文書番号は prefer_rules なら正規表現の値を優先し、無ければ SLM の値を使う（逆も同じ）。
        - 判定 (a) 値が OCR テキストにあるか (b) 途中で切れた疑いがないか (c) 正規表現の値と SLM の値が
          一致するか のいずれかで疑いがある項目は減点し、1項目でも疑いがあれば閾値未満になるようにする。
        """
        data = raw_data if isinstance(raw_data, dict) else {}
        haystack = self._compact(ocr_text or "")

        document_type = self._clean(data.get("document_type"))
        slm_issue_date = self._clean(data.get("issue_date"))
        slm_number = self._clean(data.get("document_number"))
        sender = normalize_party(self._clean(data.get("sender")))
        recipient = normalize_party(self._clean(data.get("recipient")))

        rule_issue_date = rules.issue_date_raw if rules is not None else None
        rule_number = rules.document_number if rules is not None else None
        if prefer_rules:
            raw_issue_date = rule_issue_date or slm_issue_date
            document_number = rule_number or slm_number
        else:
            raw_issue_date = slm_issue_date or rule_issue_date
            document_number = slm_number or rule_number
        issue_date = self.normalize_issue_date(raw_issue_date)

        field_checks = self._field_checks(
            ocr_text=ocr_text or "",
            haystack=haystack,
            document_type=document_type,
            raw_issue_date=raw_issue_date,
            issue_date=issue_date,
            document_number=document_number,
            sender=sender,
            recipient=recipient,
            slm_issue_date=slm_issue_date,
            slm_number=slm_number,
            rules=rules,
        )

        score = 1.0
        reasons: list[str] = []
        if document_type is None:
            score -= PENALTY_REQUIRED_MISSING
            reasons.append("document_type欠損")
        if raw_issue_date is None:
            score -= PENALTY_REQUIRED_MISSING
            reasons.append("issue_date欠損")
        elif issue_date is None:
            score -= PENALTY_DATE_UNPARSABLE
            reasons.append("issue_date正規化不可")
        for name, value in (
            ("document_number", document_number),
            ("sender", sender),
            ("recipient", recipient),
        ):
            if value is None:
                score -= PENALTY_OPTIONAL_MISSING
                reasons.append(f"{name}欠損")
        for name, check in field_checks.items():
            if check.suspicious and not check.missing:
                score -= PENALTY_SUSPICIOUS_FIELD
                reasons.append(f"{name}に疑い({self._describe(check)})")

        score = round(min(1.0, max(0.0, score)), 4)
        needs_review = (
            score < self.threshold or document_type is None or issue_date is None
        )

        if reasons:
            # 値そのもの（個人情報を含みうる）はログに出さず、項目名と理由だけを出す。
            logger.info(
                "確信度=%.2f needs_review=%s 減点理由=%s",
                score,
                needs_review,
                ", ".join(reasons),
            )

        try:
            metadata = DocumentMetadata(
                document_type=document_type,
                issue_date=issue_date,
                document_number=document_number,
                sender=sender,
                recipient=recipient,
                confidence_score=score,
                needs_review=needs_review,
            )
        except ValidationError:
            logger.exception("DocumentMetadata の生成に失敗したため要確認として扱います。")
            metadata = DocumentMetadata(
                document_type=None,
                issue_date=None,
                document_number=None,
                sender=None,
                recipient=None,
                confidence_score=0.0,
                needs_review=True,
            )
            field_checks = {name: _build_check(None) for name in FIELD_NAMES}
        return ValidationOutcome(metadata=metadata, field_checks=field_checks)

    def _field_checks(
        self,
        *,
        ocr_text: str,
        haystack: str,
        document_type: Optional[str],
        raw_issue_date: Optional[str],
        issue_date: Optional[str],
        document_number: Optional[str],
        sender: Optional[str],
        recipient: Optional[str],
        slm_issue_date: Optional[str],
        slm_number: Optional[str],
        rules: Optional["RuleFields"],
    ) -> dict[str, FieldCheck]:
        """項目ごとの判定を作る。OCR テキストが空なら (a)(b) は判定しない（None）。"""
        has_text = bool(haystack)

        date_rule_match: Optional[bool] = None
        if slm_issue_date and rules is not None and rules.issue_date:
            date_rule_match = self.normalize_issue_date(slm_issue_date) == rules.issue_date
        number_rule_match: Optional[bool] = None
        if slm_number and rules is not None and rules.document_number:
            number_rule_match = self._compact(slm_number) == self._compact(rules.document_number)

        return {
            "document_type": _build_check(
                document_type, allowed_value=document_type in DOCUMENT_TYPES
            ),
            "issue_date": _build_check(
                issue_date,
                in_ocr=(
                    self._date_present(raw_issue_date, issue_date, haystack) if has_text else None
                ),
                rule_match=date_rule_match,
            ),
            "document_number": _build_check(
                document_number,
                in_ocr=self._text_present(document_number, haystack) if has_text else None,
                rule_match=number_rule_match,
            ),
            "sender": _build_check(
                sender,
                in_ocr=self._text_present(sender, haystack) if has_text else None,
                truncated=truncation_suspected(sender, ocr_text) if has_text else None,
            ),
            "recipient": _build_check(
                recipient,
                in_ocr=self._text_present(recipient, haystack) if has_text else None,
                truncated=truncation_suspected(recipient, ocr_text) if has_text else None,
            ),
        }

    @staticmethod
    def _describe(check: FieldCheck) -> str:
        """ログ用に、疑いの理由を短い文字列にする。"""
        parts = []
        if check.in_ocr is False:
            parts.append("OCRに無い")
        if check.truncated is True:
            parts.append("切れた疑い")
        if check.rule_match is False:
            parts.append("正規表現と不一致")
        if check.allowed_value is False:
            parts.append("想定外の値")
        return "・".join(parts) or "不明"
