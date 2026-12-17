"""差出人・宛先の後処理と「途中で切れた疑い」の判定（P2-02）のテスト。"""

from typing import Optional

import pytest

from app.services.party_normalizer import normalize_party, strip_honorifics, truncation_suspected
from eval.dataset import DOCUMENTS

SPECS = {spec.doc_id: spec for spec in DOCUMENTS}


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        # P1-09 で起きた誤り（敬称付き・人名入り）が定義どおりに直る。
        ("みなと市総務部総務課長　港 一郎", "みなと市総務部総務課"),
        ("株式会社ミナトデータサービス　代表取締役　浜田 花子　様", "株式会社ミナトデータサービス"),
        ("みなと市　総務部情報政策課　御中", "みなと市総務部情報政策課"),
        ("各自治会長　様", "各自治会長"),
        ("各町内会長", "各町内会長"),
        ("みなと市長　港 一郎　様", "みなと市"),
        ("青葉県知事 青山 一郎 様", "青葉県"),
        ("みなと市立港小学校長　様", "みなと市立港小学校"),
        ("みなと市教育委員会教育長　殿", "みなと市教育委員会"),
        ("みなと市教育委員会　教育長 汐見 誠一 様", "みなと市教育委員会"),
        ("みなと市保健所長　様", "みなと市保健所"),
        ("請求先　かもめ町建設課　御中", "かもめ町建設課"),
        ("名　称　一般社団法人みなと観光協会", "一般社団法人みなと観光協会"),
        ("甲　みなと市", "みなと市"),
        ("株式会社 青葉システム", "株式会社青葉システム"),
        ("青葉県 総務部 財政課 御中", "青葉県総務部財政課"),
        ("株式会社青葉システム　営業部　森 拓海", "株式会社青葉システム営業部"),
        ("ＡＢＣ株式会社", "ABC株式会社"),
        # 役職と人名だけで組織名が無い。
        ("代表者　会長　汐見 太郎", None),
        ("", None),
        (None, None),
    ],
)
def test_normalize_party(raw: Optional[str], expected: Optional[str]) -> None:
    assert normalize_party(raw) == expected


def test_strip_honorifics_removes_trailing_titles_of_respect() -> None:
    assert strip_honorifics("〇〇課 御中") == "〇〇課"
    assert strip_honorifics("〇〇様") == "〇〇"
    assert strip_honorifics("〇〇殿") == "〇〇"


@pytest.mark.parametrize("spec", DOCUMENTS, ids=lambda spec: spec.filename)
def test_correct_parties_are_not_flagged(spec) -> None:  # type: ignore[no-untyped-def]
    """評価セットの正解の差出人・宛先は、すでに定義どおりで、切れた疑いにもならない。"""
    text = spec.plain_text()
    for value in (spec.sender, spec.recipient):
        assert normalize_party(value) == value
        assert truncation_suspected(value, text) is False


@pytest.mark.parametrize(
    ("doc_id", "value"),
    [
        ("02", "みなと市"),  # P1-09 の誤り：宛先の部署名（総務部情報政策課）が欠けた
        ("04", "みなと市教育委員会事務局"),  # 差出人の課が欠けた
        ("11", "株式会社ミナトデータサービス"),  # 差出人の部署（2行目）が欠けた
        ("17", "青葉県"),  # 宛先の部・課が欠けた
        ("21", "株式会社青葉システム"),
        ("01", "総務課"),  # 前が欠けた
    ],
)
def test_truncated_values_are_flagged(doc_id: str, value: str) -> None:
    assert truncation_suspected(value, SPECS[doc_id].plain_text()) is True


def test_value_not_in_text_cannot_be_judged() -> None:
    assert truncation_suspected("架空商事", "みなと市総務部総務課") is None
    assert truncation_suspected(None, "みなと市") is None
