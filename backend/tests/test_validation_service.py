"""ValidationService（和暦の正規化・確信度・要確認判定）のテスト。"""

from typing import Optional

import pytest

from app.services import validation_service
from app.services.validation_service import ValidationService
from tests.fakes import GOOD_RAW, OCR_TEXT


@pytest.fixture()
def service() -> ValidationService:
    """閾値 0.85 の検証サービス。"""
    return ValidationService(confidence_threshold=0.85)


# --- 発行日の正規化 ---


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("令和元年5月1日", "2019-05-01"),
        ("令和6年4月1日", "2024-04-01"),
        ("R6.4.1", "2024-04-01"),
        ("r6/4/1", "2024-04-01"),
        ("Ｒ６．４．１", "2024-04-01"),
        ("平成31年4月30日", "2019-04-30"),
        ("H31.4.30", "2019-04-30"),
        ("平成元年1月8日", "1989-01-08"),
        ("昭和64年1月7日", "1989-01-07"),
        ("令和 8 年 4 月 1 日", "2026-04-01"),
        ("2026-04-01", "2026-04-01"),
        ("2026/4/1", "2026-04-01"),
        ("2026年4月1日", "2026-04-01"),
        ("２０２６年４月１日", "2026-04-01"),
        ("20260401", "2026-04-01"),
    ],
)
def test_normalize_issue_date_accepts_western_and_japanese_era(raw: str, expected: str) -> None:
    assert ValidationService.normalize_issue_date(raw) == expected


@pytest.mark.parametrize(
    "raw",
    [None, "", "令和6年2月30日", "2026-13-01", "来年の春", "X6.4.1", "令和6年"],
)
def test_normalize_issue_date_returns_none_when_unparsable(raw: Optional[str]) -> None:
    assert ValidationService.normalize_issue_date(raw) is None


# --- 確信度と要確認判定 ---


def test_complete_and_grounded_result_scores_full(service: ValidationService) -> None:
    metadata = service.validate_and_score(dict(GOOD_RAW), OCR_TEXT)

    assert metadata.confidence_score == 1.0
    assert metadata.needs_review is False
    assert metadata.issue_date == "2026-04-01"


def test_japanese_era_date_in_slm_output_is_converted(service: ValidationService) -> None:
    raw = {**GOOD_RAW, "issue_date": "令和8年4月1日"}
    metadata = service.validate_and_score(raw, OCR_TEXT)

    assert metadata.issue_date == "2026-04-01"
    assert metadata.needs_review is False


def test_score_exactly_at_threshold_is_not_review(monkeypatch: pytest.MonkeyPatch) -> None:
    """確信度 0.85 ちょうどは閾値以上なので要確認にしない。"""
    monkeypatch.setattr(validation_service, "PENALTY_OPTIONAL_MISSING", 0.15)
    service = ValidationService(confidence_threshold=0.85)

    metadata = service.validate_and_score({**GOOD_RAW, "recipient": None}, OCR_TEXT)

    assert metadata.confidence_score == 0.85
    assert metadata.needs_review is False


def test_score_just_below_threshold_is_review(monkeypatch: pytest.MonkeyPatch) -> None:
    """確信度 0.84 は閾値未満なので要確認にする。"""
    monkeypatch.setattr(validation_service, "PENALTY_OPTIONAL_MISSING", 0.16)
    service = ValidationService(confidence_threshold=0.85)

    metadata = service.validate_and_score({**GOOD_RAW, "recipient": None}, OCR_TEXT)

    assert metadata.confidence_score == 0.84
    assert metadata.needs_review is True


def test_threshold_is_read_from_settings_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(validation_service.settings, "CONFIDENCE_THRESHOLD", 0.95)
    metadata = ValidationService().validate_and_score({**GOOD_RAW, "recipient": None}, OCR_TEXT)

    assert metadata.confidence_score == 0.9
    assert metadata.needs_review is True


@pytest.mark.parametrize("missing", ["document_type", "issue_date"])
def test_missing_required_field_is_review(service: ValidationService, missing: str) -> None:
    metadata = service.validate_and_score({**GOOD_RAW, missing: None}, OCR_TEXT)

    assert metadata.needs_review is True
    assert metadata.confidence_score == pytest.approx(0.7)


def test_unparsable_date_is_review(service: ValidationService) -> None:
    metadata = service.validate_and_score({**GOOD_RAW, "issue_date": "来年の春"}, OCR_TEXT)

    assert metadata.issue_date is None
    assert metadata.needs_review is True


def test_value_not_in_ocr_text_is_penalized(service: ValidationService) -> None:
    """OCR テキストに無い差出人（捏造の疑い）は減点して要確認にする。"""
    metadata = service.validate_and_score({**GOOD_RAW, "sender": "架空商事"}, OCR_TEXT)

    assert metadata.confidence_score == pytest.approx(0.8)
    assert metadata.needs_review is True


def test_null_like_strings_are_treated_as_missing(service: ValidationService) -> None:
    raw = {**GOOD_RAW, "document_number": "不明", "recipient": "null"}
    metadata = service.validate_and_score(raw, OCR_TEXT)

    assert metadata.document_number is None
    assert metadata.recipient is None


def test_non_dict_input_falls_back_to_review(service: ValidationService) -> None:
    metadata = service.validate_and_score("壊れた出力", OCR_TEXT)  # type: ignore[arg-type]

    assert metadata.needs_review is True
    assert metadata.document_type is None


# --- P2-02：項目ごとの判定（field_checks）と確信度 ---

from app.services.rule_extractor import extract_rule_fields  # noqa: E402

INVOICE_TEXT = (
    "請求書\n請求番号：MDS-2026-1130\n請求日：2026年11月30日\n"
    "みなと市\n総務部情報政策課　御中\n株式会社ミナトデータサービス\n"
    "お支払期限　2026年12月25日"
)
INVOICE_SLM = {
    "document_type": "請求書",
    "sender": "株式会社ミナトデータサービス",
    "recipient": "みなと市総務部情報政策課",
}


def evaluate_invoice(service: ValidationService, **overrides: object):  # type: ignore[no-untyped-def]
    raw = {**INVOICE_SLM, **overrides}
    return service.evaluate(raw, INVOICE_TEXT, rules=extract_rule_fields(INVOICE_TEXT), prefer_rules=True)


def test_rules_fill_date_and_number_when_slm_outputs_three_fields(service: ValidationService) -> None:
    outcome = evaluate_invoice(service)

    assert outcome.metadata.issue_date == "2026-11-30"
    assert outcome.metadata.document_number == "MDS-2026-1130"
    assert outcome.metadata.confidence_score == 1.0
    assert outcome.metadata.needs_review is False
    assert not any(check.suspicious for check in outcome.field_checks.values())
    assert set(outcome.field_checks) == {
        "document_type", "issue_date", "document_number", "sender", "recipient"
    }


def test_truncated_recipient_is_suspicious_and_below_threshold(service: ValidationService) -> None:
    """P1-09 の誤り（宛先の部署名の欠落）を確信度に反映する。"""
    outcome = evaluate_invoice(service, recipient="みなと市")

    check = outcome.field_checks["recipient"]
    assert check.in_ocr is True
    assert check.truncated is True
    assert check.suspicious is True
    assert outcome.metadata.confidence_score < 0.85
    assert outcome.metadata.needs_review is True


def test_honorific_and_person_name_are_removed_by_code(service: ValidationService) -> None:
    outcome = evaluate_invoice(
        service,
        sender="株式会社ミナトデータサービス 代表取締役 浜田 花子",
        recipient="みなと市 総務部情報政策課 御中",
    )
    assert outcome.metadata.sender == "株式会社ミナトデータサービス"
    assert outcome.metadata.recipient == "みなと市総務部情報政策課"
    assert outcome.metadata.needs_review is False


def test_slm_value_disagreeing_with_rule_is_suspicious(service: ValidationService) -> None:
    """full モード：SLM の文書番号・発行日が正規表現の値と食い違えば疑いあり。"""
    raw = {**INVOICE_SLM, "issue_date": "2026-12-25", "document_number": "MDS-2026-1130"}
    outcome = service.evaluate(raw, INVOICE_TEXT, rules=extract_rule_fields(INVOICE_TEXT))

    assert outcome.metadata.issue_date == "2026-12-25"
    assert outcome.field_checks["issue_date"].rule_match is False
    assert outcome.field_checks["issue_date"].suspicious is True
    assert outcome.field_checks["document_number"].rule_match is True
    assert outcome.metadata.needs_review is True


def test_unknown_document_type_is_suspicious(service: ValidationService) -> None:
    outcome = evaluate_invoice(service, document_type="通知")

    assert outcome.field_checks["document_type"].allowed_value is False
    assert outcome.metadata.needs_review is True


def test_missing_field_is_marked_missing_and_suspicious(service: ValidationService) -> None:
    outcome = evaluate_invoice(service, sender=None)

    check = outcome.field_checks["sender"]
    assert check.missing is True and check.suspicious is True
    assert check.in_ocr is None and check.truncated is None


def test_without_ocr_text_checks_are_not_judged(service: ValidationService) -> None:
    outcome = service.evaluate(dict(GOOD_RAW), "")
    check = outcome.field_checks["sender"]
    assert check.in_ocr is None and check.truncated is None and check.suspicious is False
