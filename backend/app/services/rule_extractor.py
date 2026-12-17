"""OCR テキストから発行日と文書番号を正規表現で取り出す（P2-02）。

SLM に出させる項目を減らして出力時間を削るためと、SLM の値と突き合わせて誤りを見つけるために使う。
本文中の日付（支払期限・実施日など）や他文書の番号（「〇〇第12号で交付決定」など）を拾わないよう、
ラベル付きの値 → 1行に単独で書かれた値 の順に探し、どちらも無ければ None を返す（人が確認する）。
"""

import re
import unicodedata
from dataclasses import dataclass
from typing import Optional

from app.services.validation_service import ValidationService

_DATE = (
    r"(?:(?:令和|平成|昭和)\s*(?:元|\d{1,2})\s*年\s*\d{1,2}\s*月\s*\d{1,2}\s*日"
    r"|\d{4}\s*年\s*\d{1,2}\s*月\s*\d{1,2}\s*日"
    r"|\d{4}[/.\-]\d{1,2}[/.\-]\d{1,2})"
)
_DATE_PATTERN = re.compile(_DATE)
# 発行日を表すラベル（支払期限・有効期限などの日付と区別する）。
_DATE_LABEL_PATTERN = re.compile(
    r"(?:発行日|発行年月日|請求日|作成日|見積日|申請日|契約日|締結日|通知日|日付)\s*[:：]?\s*(" + _DATE + r")"
)

# 文書番号に使われる文字（英数字・記号・かな・漢字）。
_NUMBER_CHARS = r"[0-9A-Za-z\-_/ぁ-んァ-ヶー一-龥々〆]"
_NUMBER_LABEL_PATTERN = re.compile(
    r"(?:文書番号|請求書番号|請求番号|契約番号|見積番号|発行番号|管理番号|Invoice\s*No\.?|No\.?)"
    r"\s*[:：]?\s*(" + _NUMBER_CHARS + r"+)"
)
# 行頭の「み総第123号」「第12号」の形。
_DAI_GO_PATTERN = re.compile(r"^(" + _NUMBER_CHARS + r"{0,12}?第[0-9A-Za-z\-]+号)")
# 1行に単独で書かれた英字始まりのコード（例: MDS-R-0327）。
_CODE_LINE_PATTERN = re.compile(r"^[A-Z][A-Z0-9]*(?:-[A-Z0-9]+)+$")
# 単独コードを探すのは文書の冒頭だけにする（本文の型番などを拾わない）。
_CODE_LINE_SEARCH_LINES = 8


@dataclass(frozen=True)
class RuleFields:
    """正規表現で取り出した値。見つからなければ None。"""

    issue_date_raw: Optional[str]
    issue_date: Optional[str]
    document_number: Optional[str]


def _normalize_lines(text: str) -> list[str]:
    """NFKC で全角・半角をそろえ、前後の空白を除いた行の一覧を返す。"""
    normalized = unicodedata.normalize("NFKC", text or "")
    return [line.strip() for line in normalized.splitlines()]


def _valid_date(raw: str) -> Optional[str]:
    """日付の文字列を YYYY-MM-DD にする。存在しない日付なら None。"""
    return ValidationService.normalize_issue_date(raw)


def extract_issue_date(text: str) -> tuple[Optional[str], Optional[str]]:
    """発行日を探し、（書かれていた表記, YYYY-MM-DD）を返す。見つからなければ (None, None)。

    1. 「発行日」「請求日」などのラベルに続く日付
    2. 1行に日付だけ（または文書番号と日付だけ）が書かれた行の日付
    """
    lines = _normalize_lines(text)
    for line in lines:
        match = _DATE_LABEL_PATTERN.search(line)
        if match:
            iso = _valid_date(match.group(1))
            if iso:
                return match.group(1), iso

    for line in lines:
        match = _DATE_PATTERN.search(line)
        if not match:
            continue
        rest = (line[: match.start()] + line[match.end() :]).strip()
        if rest and not _DAI_GO_PATTERN.fullmatch(rest):
            continue
        iso = _valid_date(match.group(0))
        if iso:
            return match.group(0), iso
    return None, None


def extract_document_number(text: str) -> Optional[str]:
    """文書番号を探して返す。見つからなければ None。

    1. 「請求番号」「契約番号」「No.」などのラベルに続く値（数字を含むもの）
    2. 行頭の「〇〇第◯号」
    3. 文書の冒頭で1行に単独で書かれた英字始まりのコード
    """
    lines = _normalize_lines(text)
    for line in lines:
        for match in _NUMBER_LABEL_PATTERN.finditer(line):
            value = match.group(1)
            if any(char.isdigit() for char in value):
                return value

    for line in lines:
        match = _DAI_GO_PATTERN.match(line)
        if match:
            return match.group(1)

    for line in [line for line in lines if line][:_CODE_LINE_SEARCH_LINES]:
        if _CODE_LINE_PATTERN.fullmatch(line) and any(char.isdigit() for char in line):
            return line
    return None


def extract_rule_fields(text: str) -> RuleFields:
    """発行日と文書番号をまとめて取り出す。"""
    raw_date, iso_date = extract_issue_date(text)
    return RuleFields(
        issue_date_raw=raw_date,
        issue_date=iso_date,
        document_number=extract_document_number(text),
    )
