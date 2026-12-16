"""SLMService の JSON 抽出と自動リトライのテスト。

Ollama への実通信は行わず、httpx.MockTransport で応答を差し替える。
"""

import asyncio
import json
from typing import Any, Union

import httpx
import pytest

from app.services import slm_service
from app.services.slm_service import (
    MAX_ATTEMPTS,
    MAX_OCR_CHARS,
    RETRY_INSTRUCTION,
    RETRY_TEMPERATURE,
    SLMService,
)

OCR_TEXT = "市総第12号\n令和8年4月1日\n△△株式会社 代表取締役 様\n○○市長\n通知書"

GOOD_OUTPUT = {
    "document_type": "通知書",
    "issue_date": "2026-04-01",
    "document_number": "市総第12号",
    "sender": "○○市長",
    "recipient": "△△株式会社 代表取締役",
}

# 1件の応答指定: 文字列なら Ollama の response フィールド、Exception なら送出、
# httpx.Response ならそのまま返す。
ResponseSpec = Union[str, Exception, httpx.Response]


class FakeOllama:
    """呼び出しごとに用意した応答を順に返す偽 Ollama。受け取ったペイロードを記録する。"""

    def __init__(self, responses: list[ResponseSpec]) -> None:
        self._responses = list(responses)
        self.payloads: list[dict[str, Any]] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        """httpx.MockTransport から呼ばれるハンドラ。"""
        self.payloads.append(json.loads(request.content))
        if not self._responses:
            raise AssertionError("想定より多く Ollama が呼ばれました。")
        spec = self._responses.pop(0)
        if isinstance(spec, Exception):
            raise spec
        if isinstance(spec, httpx.Response):
            return spec
        return httpx.Response(200, json={"model": "test", "response": spec, "done": True})

    @property
    def call_count(self) -> int:
        """Ollama が呼ばれた回数。"""
        return len(self.payloads)


def run_extract(responses: list[ResponseSpec], ocr_text: str = OCR_TEXT) -> tuple[dict, FakeOllama]:
    """偽 Ollama を使って extract_metadata を実行し、結果と偽 Ollama を返す。"""
    fake = FakeOllama(responses)

    async def _run() -> dict:
        async with httpx.AsyncClient(transport=httpx.MockTransport(fake.handler)) as client:
            service = SLMService(client=client)
            return await service.extract_metadata(ocr_text)

    return asyncio.run(_run()), fake


def test_success_on_first_attempt_does_not_retry() -> None:
    result, fake = run_extract([json.dumps(GOOD_OUTPUT, ensure_ascii=False)])

    assert result == GOOD_OUTPUT
    assert fake.call_count == 1
    first = fake.payloads[0]
    assert first["options"]["temperature"] == 0.0
    assert RETRY_INSTRUCTION not in first["prompt"]
    assert first["format"] == "json"
    assert first["stream"] is False


def test_retries_once_when_output_is_invalid_json() -> None:
    result, fake = run_extract(
        ["これはJSONではありません", json.dumps(GOOD_OUTPUT, ensure_ascii=False)]
    )

    assert result == GOOD_OUTPUT
    assert fake.call_count == 2


def test_retry_payload_adds_instruction_and_raises_temperature() -> None:
    _, fake = run_extract(["", json.dumps(GOOD_OUTPUT, ensure_ascii=False)])

    first, second = fake.payloads
    assert RETRY_INSTRUCTION not in first["prompt"]
    assert second["prompt"].endswith(RETRY_INSTRUCTION)
    assert second["options"]["temperature"] == RETRY_TEMPERATURE
    # OCR本文と system プロンプトは再試行でも同じものを送る。
    assert OCR_TEXT in second["prompt"]
    assert second["system"] == first["system"]


def test_retries_when_both_required_keys_are_none() -> None:
    missing_required = {**GOOD_OUTPUT, "document_type": None, "issue_date": None}
    result, fake = run_extract(
        [
            json.dumps(missing_required, ensure_ascii=False),
            json.dumps(GOOD_OUTPUT, ensure_ascii=False),
        ]
    )

    assert result == GOOD_OUTPUT
    assert fake.call_count == 2


def test_does_not_retry_when_only_one_required_key_is_missing() -> None:
    # 片方だけの欠損はリトライ対象外（検証層で NEEDS_REVIEW に回る）。
    partial = {**GOOD_OUTPUT, "issue_date": None}
    result, fake = run_extract([json.dumps(partial, ensure_ascii=False)])

    assert result == partial
    assert fake.call_count == 1


def test_null_like_strings_count_as_missing_and_trigger_retry() -> None:
    null_like = {**GOOD_OUTPUT, "document_type": "不明", "issue_date": "null"}
    result, fake = run_extract(
        [
            json.dumps(null_like, ensure_ascii=False),
            json.dumps(GOOD_OUTPUT, ensure_ascii=False),
        ]
    )

    assert result == GOOD_OUTPUT
    assert fake.call_count == 2


def test_stops_after_max_attempts_and_returns_empty_without_raising() -> None:
    result, fake = run_extract(["壊れた出力", "{まだ壊れている"])

    assert result == {}
    assert fake.call_count == MAX_ATTEMPTS == 2


def test_returns_best_partial_result_after_all_attempts_fail() -> None:
    only_sender = {key: None for key in GOOD_OUTPUT} | {"sender": "○○市長"}
    sender_and_number = only_sender | {"document_number": "市総第12号"}
    result, fake = run_extract(
        [
            json.dumps(sender_and_number, ensure_ascii=False),
            json.dumps(only_sender, ensure_ascii=False),
        ]
    )

    assert fake.call_count == 2
    assert result == sender_and_number


def test_retries_on_connection_error() -> None:
    result, fake = run_extract(
        [httpx.ConnectError("接続できません"), json.dumps(GOOD_OUTPUT, ensure_ascii=False)]
    )

    assert result == GOOD_OUTPUT
    assert fake.call_count == 2


def test_retries_on_http_error_status() -> None:
    result, fake = run_extract(
        [
            httpx.Response(500, text="internal error"),
            json.dumps(GOOD_OUTPUT, ensure_ascii=False),
        ]
    )

    assert result == GOOD_OUTPUT
    assert fake.call_count == 2


def test_json_wrapped_in_extra_text_is_extracted_without_retry() -> None:
    wrapped = "以下が結果です。\n```json\n" + json.dumps(GOOD_OUTPUT, ensure_ascii=False) + "\n```"
    result, fake = run_extract([wrapped])

    assert result == GOOD_OUTPUT
    assert fake.call_count == 1


def test_empty_ocr_text_skips_request() -> None:
    result, fake = run_extract([], ocr_text="   \n ")

    assert result == {}
    assert fake.call_count == 0


def test_long_ocr_text_is_trimmed_in_both_attempts() -> None:
    long_text = "あ" * (MAX_OCR_CHARS + 500)
    _, fake = run_extract(["", ""], ocr_text=long_text)

    for payload in fake.payloads:
        assert "あ" * MAX_OCR_CHARS in payload["prompt"]
        assert "あ" * (MAX_OCR_CHARS + 1) not in payload["prompt"]


@pytest.mark.parametrize(
    ("attempt_outputs", "expected_calls"),
    [
        (["{}"], 2),
        (["[]"], 2),
        (['{"unknown_key": "x"}'], 2),
    ],
)
def test_non_usable_objects_trigger_retry(attempt_outputs: list[str], expected_calls: int) -> None:
    responses: list[ResponseSpec] = attempt_outputs + [json.dumps(GOOD_OUTPUT, ensure_ascii=False)]
    result, fake = run_extract(responses)

    assert result == GOOD_OUTPUT
    assert fake.call_count == expected_calls


def test_module_constants_match_spec() -> None:
    # CLAUDE.md の仕様（最大2回試行・4,000文字トリミング）と一致していること。
    assert slm_service.MAX_ATTEMPTS == 2
    assert slm_service.MAX_OCR_CHARS == 4000


def test_default_ollama_model_is_quantized_llama3() -> None:
    from app.core.config import Settings

    assert Settings.model_fields["OLLAMA_MODEL"].default == "llama3:8b-instruct-q4_K_M"


def test_payload_always_sets_num_ctx_and_keep_alive(monkeypatch: pytest.MonkeyPatch) -> None:
    # P1-09 の実測：num_ctx を指定しないと長い入力が警告なしに切り捨てられる。リトライ時も同じ値を送る。
    monkeypatch.setattr(slm_service.settings, "OLLAMA_NUM_CTX", 8192)
    monkeypatch.setattr(slm_service.settings, "OLLAMA_KEEP_ALIVE", "45m")

    _, fake = run_extract(["not json", json.dumps(GOOD_OUTPUT, ensure_ascii=False)])

    assert fake.call_count == 2
    for payload in fake.payloads:
        assert payload["options"]["num_ctx"] == 8192
        assert payload["keep_alive"] == "45m"
        assert "num_thread" not in payload["options"]


@pytest.mark.parametrize(
    ("setting", "expected"),
    [("30m", "30m"), ("1h30m", "1h30m"), ("-1", -1), ("600", 600), (" 0 ", 0)],
)
def test_keep_alive_integer_strings_are_sent_as_seconds(setting: str, expected: object) -> None:
    # Ollama は文字列を時間表記として読むため、"-1" のような整数は数値で渡す。
    assert slm_service.keep_alive_value(setting) == expected


def test_default_num_ctx_and_keep_alive() -> None:
    from app.core.config import Settings

    assert Settings.model_fields["OLLAMA_NUM_CTX"].default == 4096
    assert Settings.model_fields["OLLAMA_KEEP_ALIVE"].default == "30m"


@pytest.mark.parametrize("value", ["30m", "1h30m", "-1", "600", "-1m", "1.5h", "500ms"])
def test_keep_alive_setting_accepts_ollama_formats(value: str) -> None:
    from app.core.config import Settings

    assert Settings(OLLAMA_KEEP_ALIVE=value, _env_file=None).OLLAMA_KEEP_ALIVE == value


@pytest.mark.parametrize("value", ["", "forever", "30 minutes", "m30", "1d"])
def test_keep_alive_setting_rejects_invalid_values(value: str) -> None:
    from pydantic import ValidationError

    from app.core.config import Settings

    with pytest.raises(ValidationError):
        Settings(OLLAMA_KEEP_ALIVE=value, _env_file=None)


@pytest.mark.parametrize("value", [256, 200000])
def test_num_ctx_setting_rejects_out_of_range(value: int) -> None:
    from pydantic import ValidationError

    from app.core.config import Settings

    with pytest.raises(ValidationError):
        Settings(OLLAMA_NUM_CTX=value, _env_file=None)
