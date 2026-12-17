"""差出人・宛先の後処理（P2-02「差出人・宛先の定義」）。

- 差出人と宛先は「組織名と部署名まで」とし、役職・人名・敬称は含めない。
- 宛先が「各自治会長」のように役職そのもの（「各」で始まる）の場合だけ、例外として役職を残す。
- 敬称の除去はモデルの出力に頼らず、ここで行う。

あわせて、値を含む OCR の行と見比べて「途中で切れた疑い」（部署名の欠落など）を判定する。
"""

import re
import unicodedata
from typing import Optional

# 末尾の敬称。
_HONORIFIC_PATTERN = re.compile(r"(?:\s*(?:様|さま|御中|殿|宛て|宛))+$")
# 行頭の欄名・甲乙（「請求先　〇〇御中」「甲　〇〇」など）。住所・所在地は残す（住所の行を組織名と誤認しないため）。
_LABEL_PATTERN = re.compile(
    r"^(?:[（(]?[甲乙丙丁][）)]?(?=[\s:：]|$)"
    r"|宛先|宛名|差出人|発信者|発行者|発行元|請求先|請求元|申請者|申請先|名\s*称|商号|事業者名"
    r"|受注者|発注者|代表者)"
    r"\s*[:：]?\s*"
)
# 住所・日付・番号らしい文字列（数字・丁目・番地・郵便記号を含む）。組織名とは見なさない。
_ADDRESS_LIKE_PATTERN = re.compile(r"\d|丁目|番地|〒")
# 法人格（単独の語として書かれたら次の語とつなげる）。
_CORPORATE_FORMS = (
    "株式会社", "有限会社", "合同会社", "合資会社", "合名会社",
    "一般社団法人", "一般財団法人", "公益社団法人", "公益財団法人",
    "特定非営利活動法人", "社会福祉法人", "学校法人", "医療法人", "独立行政法人",
)
# 組織・部署の名前の末尾。
_ORG_SUFFIXES = (
    "市", "町", "村", "区", "県", "都", "府", "道", "国", "省", "庁", "署",
    "部", "課", "係", "室", "局", "所", "班", "本部", "支部", "支所", "支店", "支社", "本社",
    "営業所", "事務所", "工場", "センター", "委員会", "事務局", "協会", "組合", "連合会",
    "法人", "会社", "学校", "大学", "病院", "館", "園", "会", "団", "機構", "財団", "社団",
)
# 単独で書かれる役職（これ以降は人名なので切り捨てる）。
_PURE_TITLES = frozenset(
    {
        "代表取締役", "取締役", "代表", "代表者", "代表理事", "理事長", "理事", "会長", "副会長",
        "社長", "副社長", "校長", "学校長", "教頭", "教育長", "所長", "院長", "園長", "館長",
        "知事", "副知事", "市長", "副市長", "町長", "副町長", "村長", "副村長", "区長",
        "部長", "課長", "課長補佐", "室長", "局長", "係長", "主任", "主査", "担当", "担当者",
        "センター長", "支店長", "工場長", "委員長",
    }
)
# 組織名に役職が続けて書かれた場合の置き換え（長いものから順に試す）。
_TITLE_SUFFIX_REPLACEMENTS: tuple[tuple[str, str], ...] = (
    ("委員会委員長", "委員会"),
    ("学校長", "学校"),
    ("保健所長", "保健所"),
    ("センター長", "センター"),
    ("事務局長", "事務局"),
    ("課長補佐", "課"),
    ("副市長", ""),
    ("副町長", ""),
    ("副村長", ""),
    ("副知事", ""),
    ("教育長", ""),
    ("理事長", ""),
    ("知事", ""),
    ("所長", "所"),
    ("課長", "課"),
    ("部長", "部"),
    ("室長", "室"),
    ("局長", "局"),
    ("係長", "係"),
    ("館長", "館"),
    ("園長", "園"),
    ("院長", "院"),
    ("市長", "市"),
    ("町長", "町"),
    ("村長", "村"),
    ("区長", "区"),
)
# 「各自治会長」のように役職そのものが宛先になっている場合の目印。
_ROLE_RECIPIENT_PREFIX = "各"


def compact(text: str) -> str:
    """比較用に NFKC で全角・半角をそろえ、空白を除く。"""
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", text))


def strip_honorifics(text: str) -> str:
    """末尾の敬称（様・御中・殿 など）を取り除く。"""
    return _HONORIFIC_PATTERN.sub("", text).strip()


def is_org_like(token: str) -> bool:
    """組織名・部署名らしい語なら True（法人格を含むか、組織の末尾で終わる）。"""
    if any(form in token for form in _CORPORATE_FORMS):
        return True
    return token.endswith(_ORG_SUFFIXES)


def _strip_title_suffix(token: str) -> tuple[str, bool]:
    """語の末尾に付いた役職を取り除く。（取り除いた後の語, 役職があったか）を返す。"""
    if token.startswith(_ROLE_RECIPIENT_PREFIX):
        return token, False
    for suffix, replacement in _TITLE_SUFFIX_REPLACEMENTS:
        if token.endswith(suffix) and len(token) > len(suffix):
            return token[: -len(suffix)] + replacement, True
    return token, False


def _merge_corporate_forms(tokens: list[str]) -> list[str]:
    """「株式会社 青葉システム」のように法人格が単独の語になっていたら、隣の語とつなげる。"""
    merged: list[str] = []
    index = 0
    while index < len(tokens):
        token = tokens[index]
        if token in _CORPORATE_FORMS and index + 1 < len(tokens):
            merged.append(token + tokens[index + 1])
            index += 2
            continue
        if token in _CORPORATE_FORMS and merged:
            merged[-1] = merged[-1] + token
            index += 1
            continue
        merged.append(token)
        index += 1
    return merged


def normalize_party(value: Optional[str]) -> Optional[str]:
    """差出人・宛先を「組織名と部署名まで」に整える。空になれば None。

    例:
    - 「みなと市総務部総務課長　港 一郎」→「みなと市総務部総務課」
    - 「株式会社ミナトデータサービス　代表取締役　浜田 花子　様」→「株式会社ミナトデータサービス」
    - 「みなと市　総務部情報政策課　御中」→「みなと市総務部情報政策課」
    - 「各自治会長　様」→「各自治会長」（役職そのものの宛先は残す）
    """
    if value is None:
        return None
    text = unicodedata.normalize("NFKC", value).strip()
    text = strip_honorifics(_LABEL_PATTERN.sub("", text))
    tokens = _merge_corporate_forms(text.split())
    # 先頭に役職だけが書かれている（「代表取締役 株式会社〇〇」など）場合は読み飛ばす。
    # 役職の後が組織名でなければ（「会長 汐見 太郎」）、人名だけなので組織名は無いとみなす。
    skipped_title = False
    while len(tokens) > 1 and tokens[0] in _PURE_TITLES:
        tokens = tokens[1:]
        skipped_title = True
    if not tokens or (skipped_title and not is_org_like(tokens[0])):
        return None

    first, had_title = _strip_title_suffix(tokens[0])
    kept = [first] if first else []
    if not had_title:
        for token in tokens[1:]:
            if token in _PURE_TITLES:
                break
            stripped, token_had_title = _strip_title_suffix(token)
            if token_had_title:
                if stripped and is_org_like(stripped):
                    _append_unless_repeated(kept, stripped)
                break
            if not is_org_like(token):
                break
            _append_unless_repeated(kept, token)
    result = "".join(kept)
    return result or None


def _append_unless_repeated(kept: list[str], token: str) -> None:
    """同じ組織名が続けて書かれた場合（「かもめ町」の次の行に「かもめ町長」）は重ねない。"""
    if "".join(kept).endswith(token):
        return
    kept.append(token)


def truncation_suspected(value: Optional[str], ocr_text: str) -> Optional[bool]:
    """値が途中で切れている疑い（部署名の欠落など）があれば True。

    値を含む OCR の行（と、組織名が2行に分かれた場合に備えた隣り合う2行）を同じ規則で整え、
    値より長い組織名・部署名になる行があれば True。値を含む行が無ければ判定できないので None。
    """
    if not value:
        return None
    target = compact(value)
    if not target:
        return None
    lines = [line for line in unicodedata.normalize("NFKC", ocr_text or "").splitlines() if line.strip()]
    candidates = list(lines) + [f"{first} {second}" for first, second in zip(lines, lines[1:])]

    found = False
    for candidate in candidates:
        if target not in compact(candidate):
            continue
        found = True
        normalized = normalize_party(candidate)
        if normalized is None:
            continue
        shaped = compact(normalized)
        if _ADDRESS_LIKE_PATTERN.search(shaped):
            continue
        if (
            len(shaped) > len(target)
            and (shaped.startswith(target) or shaped.endswith(target))
            and shaped.endswith(_ORG_SUFFIXES)
        ):
            return True
    return False if found else None
