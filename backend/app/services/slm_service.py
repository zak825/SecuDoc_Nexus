import asyncio
import json
import logging
import time
from dataclasses import dataclass
from typing import Any, Optional

import httpx

from app.core.config import settings

logger = logging.getLogger(__name__)

DOCUMENT_TYPES = ("申請書", "通知書", "契約書", "請求書", "その他")

# 固定の指示文（system）。文書ごとに変わる OCR テキストはプロンプトの末尾に置き、
# Ollama のプレフィックスキャッシュが効くようにする。
_FIELD_DESCRIPTIONS = {
    "document_type": "- document_type: 文書種別。「申請書」「通知書」「契約書」「請求書」「その他」のいずれか1つ。",
    "issue_date": "- issue_date: 発行年月日。必ず YYYY-MM-DD 形式（西暦）。和暦（令和・平成など）は西暦に換算する。",
    "document_number": "- document_number: 文書番号・発信番号（例: 「う環第45号」）。",
    "sender": "- sender: 差出人。",
    "recipient": "- recipient: 宛先。",
}
_PARTY_RULES = """差出人・宛先の決まり:
1. 組織名と部署名までを書く。役職（市長・課長・代表取締役など）、人名、敬称（様・御中・殿）は書かない。
2. 宛先が「各地区委員長」のように役職そのものの場合だけ、役職を残す。
3. 契約書は甲を差出人、乙を宛先とする。
例:
- 「うみべ市環境部環境課長　山田 一郎」→ "うみべ市環境部環境課"
- 「株式会社サンプル商事　代表取締役　佐藤 花子　様」→ "株式会社サンプル商事"
- 「うみべ市長　山田 太郎　様」→ "うみべ市"
- 「各地区委員長　様」→ "各地区委員長"
"""
_RULES = """厳守事項:
1. 出力は純粋なJSONオブジェクトのみ。説明文、前置き、Markdownのコードブロックは一切含めない。
2. キーは上記の項目だけを使い、すべてのキーを必ず含める。
3. テキスト中に存在しない情報は推測せず null にする。捏造は禁止。
4. 値はOCRテキストの表記をできるだけそのまま使う（{exceptions}を除く）。
"""

# SLM_FIELDS_MODE ごとに SLM に出させる項目。
FIELDS_BY_MODE: dict[str, tuple[str, ...]] = {
    "rules": ("document_type", "sender", "recipient"),
    "full": ("document_type", "issue_date", "document_number", "sender", "recipient"),
}
# リトライの判断に使う必須項目（すべて欠けていたら再試行する）。
REQUIRED_BY_MODE: dict[str, tuple[str, ...]] = {
    "rules": ("document_type",),
    "full": ("document_type", "issue_date"),
}


def build_system_prompt(fields: tuple[str, ...]) -> str:
    """抽出する項目に合わせた固定の指示文を組み立てる。"""
    example = {
        "document_type": "通知書",
        "issue_date": "2026-04-01",
        "document_number": "う環第45号",
        "sender": "うみべ市環境部環境課",
        "recipient": "各地区委員長",
    }
    example_json = json.dumps({name: example[name] for name in fields}, ensure_ascii=False)
    return (
        "あなたは日本の公文書を解析する情報抽出エンジンです。\n"
        "与えられたOCRテキストから、以下の項目を抽出してください。\n\n"
        + "\n".join(_FIELD_DESCRIPTIONS[name] for name in fields)
        + "\n\n"
        + _PARTY_RULES
        + "\n"
        + _RULES.format(
            exceptions=(
                "issue_date の形式変換と、差出人・宛先の決まり"
                if "issue_date" in fields
                else "差出人・宛先の決まり"
            )
        )
        + f"\n出力例:\n{example_json}\n"
    )


def build_output_schema(fields: tuple[str, ...]) -> dict[str, Any]:
    """Ollama の structured outputs に渡す JSON Schema。文書種別は enum で縛る。"""
    nullable_string: dict[str, Any] = {"anyOf": [{"type": "string"}, {"type": "null"}]}
    properties: dict[str, Any] = {}
    for name in fields:
        if name == "document_type":
            properties[name] = {"type": "string", "enum": list(DOCUMENT_TYPES)}
        else:
            properties[name] = dict(nullable_string)
    return {"type": "object", "properties": properties, "required": list(fields)}


# 互換のため、5項目すべてを出させるときの指示文を定数でも持っておく。
SYSTEM_PROMPT = build_system_prompt(FIELDS_BY_MODE["full"])

EXPECTED_KEYS = (
    "document_type",
    "issue_date",
    "document_number",
    "sender",
    "recipient",
)
REQUIRED_KEYS = REQUIRED_BY_MODE["full"]

# NFR-02: 抽出失敗時は自動で1回だけリトライする（最大2回試行）。
MAX_ATTEMPTS = 2
# 1回目は決定的に出力させる。
FIRST_ATTEMPT_TEMPERATURE = 0.0
# 再試行時は同一出力の繰り返しを避けるため、わずかに温度を上げる。
RETRY_TEMPERATURE = 0.2
# 再試行時に OCR テキストの直前へ差し込む補足指示。
RETRY_INSTRUCTION = (
    "注意: 前回の出力はJSONとして不正、または必須項目が欠けていました。"
    "指定したキーをすべて含むJSONオブジェクトだけを出力してください。説明文やコードブロックは禁止です。"
    "document_type はOCRテキストを再確認して必ず埋めてください。\n\n"
)
# 冒頭と末尾の間を省いたことを SLM に伝える目印。
OMISSION_MARKER = "\n（中略）\n"
PROMPT_LEAD = "次のOCRテキストからメタデータを抽出し、JSONのみを出力してください。\n\n"


@dataclass(frozen=True)
class SlmExtraction:
    """SLM の抽出結果と、Ollama に問い合わせた回数（リトライ率の計測用）。"""

    fields: dict[str, Optional[str]]
    attempts: int


def trim_ocr_text(ocr_text: str, head_chars: int, tail_chars: int) -> str:
    """OCR テキストを冒頭 head_chars 文字と末尾 tail_chars 文字に切り詰める。

    合計以下の長さなら全文を返す。間を省いたときは「（中略）」を挟む。
    """
    if len(ocr_text) <= head_chars + tail_chars:
        return ocr_text
    head = ocr_text[:head_chars]
    if tail_chars <= 0:
        return head
    return head + OMISSION_MARKER + ocr_text[-tail_chars:]


def keep_alive_value(value: str) -> int | str:
    """OLLAMA_KEEP_ALIVE を Ollama に渡す形にする。

    Ollama は文字列を時間表記として読むため、整数だけの値（"-1"・"600" など）は数値（秒）にして渡す。
    """
    text = value.strip()
    try:
        return int(text)
    except ValueError:
        return text


# 起動時のモデル読み込みで、Ollama がまだ応答しないときにやり直す回数と間隔（秒）。
WARMUP_ATTEMPTS = 12
WARMUP_INTERVAL_SEC = 5.0


def describe_http_error(exc: httpx.HTTPError) -> str:
    """ログ用に、例外の種類と内容を返す（ReadTimeout などは内容が空のため、種類だけでも分かるようにする）。"""
    detail = str(exc).strip()
    return f"{type(exc).__name__}: {detail}" if detail else type(exc).__name__


class SLMService:
    """Ollama の /api/generate に問い合わせてメタデータをJSONで抽出する。"""

    def __init__(
        self,
        client: Optional[httpx.AsyncClient] = None,
        timeout: Optional[float] = None,
    ) -> None:
        """timeout を省略すると、問い合わせのたびに OLLAMA_TIMEOUT_SEC を使う。"""
        self._client = client
        self._timeout_override = timeout

    @property
    def _timeout(self) -> float:
        return self._timeout_override if self._timeout_override is not None else settings.OLLAMA_TIMEOUT_SEC

    @property
    def _generate_url(self) -> str:
        return f"{settings.OLLAMA_BASE_URL.rstrip('/')}/api/generate"

    @staticmethod
    def _fields() -> tuple[str, ...]:
        """SLM_FIELDS_MODE に応じて SLM に出させる項目を返す。"""
        return FIELDS_BY_MODE[settings.SLM_FIELDS_MODE]

    @staticmethod
    def _trim_ocr_text(ocr_text: str) -> str:
        """OCR_HEAD_CHARS・OCR_TAIL_CHARS に従って冒頭と末尾だけを残す。"""
        head, tail = settings.OCR_HEAD_CHARS, settings.OCR_TAIL_CHARS
        trimmed = trim_ocr_text(ocr_text, head, tail)
        if trimmed is not ocr_text:
            logger.info(
                "OCRテキストが %d 文字のため冒頭 %d 文字と末尾 %d 文字に切り詰めます。",
                len(ocr_text),
                head,
                tail,
            )
        return trimmed

    def _build_payload(self, ocr_text: str, is_retry: bool = False) -> dict[str, Any]:
        """Ollama /api/generate へ送るペイロードを組み立てる。

        固定の指示文を先頭（system と PROMPT_LEAD）、文書テキストを末尾に置く。
        is_retry が True のときは補足指示を OCR テキストの直前に差し込み、温度を RETRY_TEMPERATURE に上げる。
        """
        fields = self._fields()
        ocr_text = self._trim_ocr_text(ocr_text)
        prompt = (
            PROMPT_LEAD
            + (RETRY_INSTRUCTION if is_retry else "")
            + "=== OCRテキスト開始 ===\n"
            + f"{ocr_text}\n"
            + "=== OCRテキスト終了 ==="
        )
        temperature = RETRY_TEMPERATURE if is_retry else FIRST_ATTEMPT_TEMPERATURE
        output_format: str | dict[str, Any] = (
            build_output_schema(fields) if settings.OLLAMA_OUTPUT_FORMAT == "schema" else "json"
        )
        return {
            "model": settings.OLLAMA_MODEL,
            "system": build_system_prompt(fields),
            "prompt": prompt,
            "format": output_format,
            "stream": False,
            "keep_alive": keep_alive_value(settings.OLLAMA_KEEP_ALIVE),
            # num_ctx は必ず指定する。num_thread は実測で効果がなかったため指定しない。
            "options": {"temperature": temperature, "num_ctx": settings.OLLAMA_NUM_CTX},
        }

    async def _post(self, payload: dict[str, Any]) -> httpx.Response:
        if self._client is not None:
            return await self._client.post(
                self._generate_url,
                json=payload,
                timeout=self._timeout,
            )
        async with httpx.AsyncClient(timeout=self._timeout) as client:
            return await client.post(self._generate_url, json=payload)

    async def warm_up(
        self, attempts: int = WARMUP_ATTEMPTS, interval_sec: float = WARMUP_INTERVAL_SEC
    ) -> bool:
        """モデルをメモリに読み込ませる（プロンプトを付けない /api/generate）。

        Ollama がまだ応答しなければ interval_sec ごとにやり直す。読み込めたら True。
        読み込めなくても例外は投げない（最初の文書の解析時に読み込まれる）。
        """
        model = settings.OLLAMA_MODEL
        payload: dict[str, Any] = {
            "model": model,
            "stream": False,
            "keep_alive": keep_alive_value(settings.OLLAMA_KEEP_ALIVE),
        }
        for attempt in range(1, attempts + 1):
            started = time.perf_counter()
            try:
                response = await self._post(payload)
                response.raise_for_status()
            except httpx.HTTPStatusError as exc:
                logger.warning(
                    "モデル %s を読み込めませんでした（試行%d/%d）: status=%s",
                    model,
                    attempt,
                    attempts,
                    exc.response.status_code,
                )
            except httpx.HTTPError as exc:
                logger.warning(
                    "モデル %s を読み込めませんでした（試行%d/%d）: %s",
                    model,
                    attempt,
                    attempts,
                    describe_http_error(exc),
                )
            else:
                logger.info("モデル %s を読み込みました: sec=%.2f", model, time.perf_counter() - started)
                return True
            if attempt < attempts:
                await asyncio.sleep(interval_sec)
        logger.error("モデル %s を起動時に読み込めませんでした。最初の文書の解析時に読み込みます。", model)
        return False

    @staticmethod
    def _parse_json_object(raw: str) -> dict[str, Any]:
        """JSON文字列を辞書化する。前後にゴミがあれば最初の {...} を切り出して再試行する。"""
        text = raw.strip()
        if not text:
            return {}

        if text.startswith("```"):
            text = text.strip("`")
            if text.lower().startswith("json"):
                text = text[4:]
            text = text.strip()

        try:
            parsed = json.loads(text)
        except json.JSONDecodeError:
            start = text.find("{")
            end = text.rfind("}")
            if start == -1 or end == -1 or end <= start:
                logger.error("SLM応答からJSONオブジェクトを見つけられませんでした。")
                return {}
            try:
                parsed = json.loads(text[start : end + 1])
            except json.JSONDecodeError:
                logger.error("SLM応答のJSONパースに失敗しました。")
                return {}

        if not isinstance(parsed, dict):
            logger.error("SLM応答がJSONオブジェクトではありません: %s", type(parsed).__name__)
            return {}
        return parsed

    @staticmethod
    def _normalize(parsed: dict[str, Any]) -> dict[str, Optional[str]]:
        """期待キーだけを残し、値を文字列または None に揃える。"""
        normalized: dict[str, Optional[str]] = {}
        for key in EXPECTED_KEYS:
            value = parsed.get(key)
            if value is None:
                normalized[key] = None
                continue
            if isinstance(value, (list, dict)):
                normalized[key] = None
                continue
            text = str(value).strip()
            normalized[key] = text if text and text.lower() not in {"null", "none", "不明", "なし"} else None
        return normalized

    @staticmethod
    def _is_insufficient(result: dict[str, Optional[str]]) -> bool:
        """空辞書、または必須項目（SLM_FIELDS_MODE ごとに決まる）がいずれも None なら不十分。

        rules では document_type、full では document_type と issue_date が必須項目。
        """
        if not result:
            return True
        required = REQUIRED_BY_MODE[settings.SLM_FIELDS_MODE]
        return all(result.get(key) is None for key in required)

    async def _request_once(self, payload: dict[str, Any]) -> dict[str, Optional[str]]:
        """Ollama に1回問い合わせ、正規化済み辞書を返す。失敗時は空辞書。"""
        try:
            response = await self._post(payload)
            response.raise_for_status()
        except httpx.HTTPStatusError as exc:
            logger.error(
                "Ollama がエラー応答を返しました: status=%s body=%s",
                exc.response.status_code,
                exc.response.text[:500],
            )
            return {}
        except httpx.HTTPError as exc:
            logger.error(
                "Ollama への接続に失敗しました（待ち時間 %.0f 秒）: %s", self._timeout, describe_http_error(exc)
            )
            return {}

        try:
            body = response.json()
        except ValueError:
            logger.error("Ollama 応答本文がJSONではありません。")
            return {}

        raw_output = body.get("response") if isinstance(body, dict) else None
        if not isinstance(raw_output, str):
            logger.error("Ollama 応答に response フィールドがありません。")
            return {}

        parsed = self._parse_json_object(raw_output)
        if not parsed:
            return {}

        return self._normalize(parsed)

    async def extract_metadata(self, ocr_text: str) -> dict:
        """OCRテキストからメタデータ辞書を抽出する（extract の結果のうち項目だけを返す）。"""
        return (await self.extract(ocr_text)).fields

    async def extract(self, ocr_text: str) -> SlmExtraction:
        """OCRテキストからメタデータを抽出し、問い合わせ回数と一緒に返す。

        1回目の結果が空辞書、または必須項目がいずれも取れていない場合は
        自動で1回だけリトライする（最大 MAX_ATTEMPTS 回）。それでも駄目なら
        得られた中で最も情報量の多い結果（無ければ空辞書）を返す。例外は送出しない。
        """
        if not ocr_text or not ocr_text.strip():
            logger.warning("OCRテキストが空のためSLM解析をスキップします。")
            return SlmExtraction(fields={}, attempts=0)

        best_result: dict[str, Optional[str]] = {}

        for attempt in range(1, MAX_ATTEMPTS + 1):
            payload = self._build_payload(ocr_text, is_retry=attempt > 1)
            result = await self._request_once(payload)

            if not self._is_insufficient(result):
                logger.info(
                    "SLM抽出完了(試行%d/%d): %s",
                    attempt,
                    MAX_ATTEMPTS,
                    {k: (v is not None) for k, v in result.items()},
                )
                return SlmExtraction(fields=result, attempts=attempt)

            if self._count_filled(result) > self._count_filled(best_result):
                best_result = result

            if attempt < MAX_ATTEMPTS:
                logger.warning(
                    "SLM抽出が不十分でした(試行%d/%d, 空=%s)。リトライします。",
                    attempt,
                    MAX_ATTEMPTS,
                    not result,
                )

        logger.error(
            "SLM抽出が %d 回とも不十分でした。部分結果=%s",
            MAX_ATTEMPTS,
            {k: (v is not None) for k, v in best_result.items()},
        )
        return SlmExtraction(fields=best_result, attempts=MAX_ATTEMPTS)

    @staticmethod
    def _count_filled(result: dict[str, Optional[str]]) -> int:
        return sum(1 for value in result.values() if value is not None)
