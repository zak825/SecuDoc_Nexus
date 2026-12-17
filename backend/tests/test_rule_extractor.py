"""正規表現による発行日・文書番号の抽出（P2-02）のテスト。"""

from typing import Optional

import pytest

from app.services.party_normalizer import compact
from app.services.rule_extractor import (
    extract_document_number,
    extract_issue_date,
    extract_rule_fields,
)
from eval.dataset import DOCUMENTS


@pytest.mark.parametrize("spec", DOCUMENTS, ids=lambda spec: spec.filename)
def test_rules_extract_expected_date_and_number_from_evaluation_set(spec) -> None:  # type: ignore[no-untyped-def]
    """評価セット25件すべてで、発行日と文書番号が正解どおりに取れる（本文中の日付・番号の罠を含む）。"""
    fields = extract_rule_fields(spec.plain_text())

    assert fields.issue_date == spec.issue_date
    expected_number: Optional[str] = spec.document_number
    assert (compact(fields.document_number) if fields.document_number else None) == (
        compact(expected_number) if expected_number else None
    )


@pytest.mark.parametrize(
    ("text", "raw", "iso"),
    [
        ("請求日：2026年11月30日\nお支払期限 2026年12月25日", "2026年11月30日", "2026-11-30"),
        ("発行日 2026/08/31\nお振込期限 2026/09/30", "2026/08/31", "2026-08-31"),
        ("み情第88号　2026年7月10日", "2026年7月10日", "2026-07-10"),
        ("令和元年5月8日", "令和元年5月8日", "2019-05-08"),
        ("令和８年９月３０日", "令和8年9月30日", "2026-09-30"),
        # 本文中の日付（期間・期限）だけなら取らない。
        ("実施日時　令和8年5月17日（日）午前9時から", None, None),
        # 存在しない日付は取らない。
        ("令和8年2月30日", None, None),
    ],
)
def test_extract_issue_date(text: str, raw: Optional[str], iso: Optional[str]) -> None:
    assert extract_issue_date(text) == (raw, iso)


def test_label_date_wins_over_standalone_line() -> None:
    text = "2026年1月1日\n請求日 2026年2月2日"
    assert extract_issue_date(text)[1] == "2026-02-02"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("請求番号：MDS-2026-1130", "MDS-2026-1130"),
        ("No.　NP-0815", "NP-0815"),
        ("Invoice No. AS-INV-20260831", "AS-INV-20260831"),
        ("契約番号　み契第2026-15号", "み契第2026-15号"),
        ("請求番号　ＫＦ－２６０９－０７", "KF-2609-07"),
        ("み総第123号\n令和8年4月1日", "み総第123号"),
        ("MDS-R-0327\n令和8年3月27日", "MDS-R-0327"),
        # 本文中の他文書の番号（行頭でない）は取らない。
        ("令和8年6月10日付けみ観第204号で交付決定のあった補助金", None),
        # 条文の「第1条」は文書番号ではない。
        ("第1条（目的）　甲は、本業務を乙に委託する。", None),
        ("営業許可申請書\n2026年11月4日", None),
    ],
)
def test_extract_document_number(text: str, expected: Optional[str]) -> None:
    assert extract_document_number(text) == expected


def test_empty_text_returns_nothing() -> None:
    fields = extract_rule_fields("")
    assert fields.issue_date is None and fields.issue_date_raw is None
    assert fields.document_number is None
