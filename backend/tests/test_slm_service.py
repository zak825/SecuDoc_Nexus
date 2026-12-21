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
    DOCUMENT_TYPES,
    MAX_ATTEMPTS,
    OMISSION_MARKER,
    RETRY_INSTRUCTION,
    RETRY_TEMPERATURE,
    SLMService,
    SlmExtraction,
    trim_ocr_text,
)

OCR_TEXT = "市総第12号\n令和8年4月1日\n△△株式会社 代表取締役 様\n○○市長\n通知書"

GOOD_OUTPUT = {
    "document_type": "通知書",
    "issue_date": "2026-04-01",
    "document_number": "市総第12号",
    "sender": "○○市長",
    "recipient": "△△株式会社 代表取締役",
}



@pytest.fixture(autouse=True)
def _full_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    """既存のリトライのテストは5項目すべてを SLM に出させる full モードで行う（rules モードは下で個別に確認）。"""
    monkeypatch.setattr(slm_service.settings, "SLM_FIELDS_MODE", "full")
    monkeypatch.setattr(slm_service.settings, "OLLAMA_OUTPUT_FORMAT", "schema")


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
    assert first["format"]["required"] == list(GOOD_OUTPUT)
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
    # 補足指示は OCR テキストの直前に入れ、文書テキストはプロンプトの末尾のままにする。
    assert second["prompt"].index(RETRY_INSTRUCTION) < second["prompt"].index(OCR_TEXT)
    assert second["prompt"].endswith("=== OCRテキスト終了 ===")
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


def test_long_ocr_text_is_trimmed_to_head_and_tail_in_both_attempts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(slm_service.settings, "OCR_HEAD_CHARS", 600)
    monkeypatch.setattr(slm_service.settings, "OCR_TAIL_CHARS", 300)
    long_text = "あ" * 600 + "■" * 2000 + "う" * 300
    _, fake = run_extract(["", ""], ocr_text=long_text)

    for payload in fake.payloads:
        assert "あ" * 600 + OMISSION_MARKER + "う" * 300 in payload["prompt"]
        assert "■" not in payload["prompt"]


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
    # 最大2回試行（NFR-02）。トリミングは冒頭600文字＋末尾300文字が既定（P2-02）。
    from app.core.config import Settings

    assert slm_service.MAX_ATTEMPTS == 2
    assert Settings.model_fields["OCR_HEAD_CHARS"].default == 600
    assert Settings.model_fields["OCR_TAIL_CHARS"].default == 300
    assert Settings.model_fields["SLM_FIELDS_MODE"].default == "rules"
    assert Settings.model_fields["OLLAMA_OUTPUT_FORMAT"].default == "schema"


def test_default_ollama_model_is_quantized_qwen() -> None:
    from app.core.config import Settings

    assert Settings.model_fields["OLLAMA_MODEL"].default == "qwen2.5:7b-instruct-q4_K_M"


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
    assert Settings.model_fields["OLLAMA_KEEP_ALIVE"].default == "-1"
    assert Settings.model_fields["OLLAMA_TIMEOUT_SEC"].default == 180
    assert Settings.model_fields["OLLAMA_WARMUP_ON_STARTUP"].default is True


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


# --- P2-02：冒頭＋末尾のトリミング・プロンプトの順序・structured outputs・rules モード ---


def test_trim_ocr_text_keeps_short_text_and_joins_head_and_tail() -> None:
    assert trim_ocr_text("短い文書", 600, 300) == "短い文書"
    assert trim_ocr_text("あ" * 900, 600, 300) == "あ" * 900
    text = "頭" * 10 + "中" * 5 + "尾" * 3
    assert trim_ocr_text(text, 10, 3) == "頭" * 10 + OMISSION_MARKER + "尾" * 3
    assert trim_ocr_text(text, 10, 0) == "頭" * 10


def test_contract_tail_reaches_slm() -> None:
    """契約書の末尾（締結日と当事者）が SLM に渡る。"""
    contract = "業務委託契約書\n" + "第1条 本文。" * 300 + "\n令和8年4月1日\n甲 みなと市\n乙 株式会社ミナトデータサービス"
    _, fake = run_extract([json.dumps(GOOD_OUTPUT, ensure_ascii=False)], ocr_text=contract)
    assert "乙 株式会社ミナトデータサービス" in fake.payloads[0]["prompt"]
    assert "令和8年4月1日" in fake.payloads[0]["prompt"]


def test_fixed_instructions_come_first_and_document_text_last() -> None:
    """2つの文書で system とプロンプトの先頭が同じ（プレフィックスキャッシュが効く）。"""
    _, fake_a = run_extract([json.dumps(GOOD_OUTPUT, ensure_ascii=False)], ocr_text="文書A")
    _, fake_b = run_extract([json.dumps(GOOD_OUTPUT, ensure_ascii=False)], ocr_text="文書B")
    a, b = fake_a.payloads[0], fake_b.payloads[0]
    assert a["system"] == b["system"]
    prefix = a["prompt"][: a["prompt"].index("文書A")]
    assert b["prompt"].startswith(prefix)
    assert a["prompt"].endswith("文書A\n=== OCRテキスト終了 ===")


def test_schema_format_constrains_document_type_enum() -> None:
    _, fake = run_extract([json.dumps(GOOD_OUTPUT, ensure_ascii=False)])
    schema = fake.payloads[0]["format"]
    assert schema["type"] == "object"
    assert schema["properties"]["document_type"]["enum"] == list(DOCUMENT_TYPES)
    assert {"type": "null"} in schema["properties"]["sender"]["anyOf"]


def test_json_format_can_be_selected_for_comparison(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(slm_service.settings, "OLLAMA_OUTPUT_FORMAT", "json")
    _, fake = run_extract([json.dumps(GOOD_OUTPUT, ensure_ascii=False)])
    assert fake.payloads[0]["format"] == "json"


def test_system_prompt_states_party_definition() -> None:
    _, fake = run_extract([json.dumps(GOOD_OUTPUT, ensure_ascii=False)])
    system = fake.payloads[0]["system"]
    assert "組織名と部署名まで" in system
    assert "甲を差出人、乙を宛先" in system


def test_rules_mode_asks_only_three_fields(monkeypatch: pytest.MonkeyPatch) -> None:
    """rules モードでは文書種別・差出人・宛先の3項目だけを SLM に出させる。"""
    monkeypatch.setattr(slm_service.settings, "SLM_FIELDS_MODE", "rules")
    output = {"document_type": "通知書", "sender": "○○市", "recipient": "△△株式会社"}
    result, fake = run_extract([json.dumps(output, ensure_ascii=False)])

    payload = fake.payloads[0]
    assert payload["format"]["required"] == ["document_type", "sender", "recipient"]
    assert "issue_date" not in payload["system"]
    assert "document_number" not in payload["system"]
    assert fake.call_count == 1
    assert result["document_type"] == "通知書"
    assert result["issue_date"] is None


def test_rules_mode_retries_only_when_document_type_is_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(slm_service.settings, "SLM_FIELDS_MODE", "rules")
    missing_type = {"document_type": None, "sender": "○○市", "recipient": None}
    good = {"document_type": "通知書", "sender": "○○市", "recipient": None}
    result, fake = run_extract(
        [json.dumps(missing_type, ensure_ascii=False), json.dumps(good, ensure_ascii=False)]
    )
    assert fake.call_count == 2
    assert result["document_type"] == "通知書"


def _run_extract_full(responses: list[ResponseSpec], ocr_text: str = OCR_TEXT) -> SlmExtraction:
    fake = FakeOllama(responses)

    async def _run() -> SlmExtraction:
        async with httpx.AsyncClient(transport=httpx.MockTransport(fake.handler)) as client:
            return await SLMService(client=client).extract(ocr_text)

    return asyncio.run(_run())


def test_extract_reports_number_of_attempts() -> None:
    assert _run_extract_full([json.dumps(GOOD_OUTPUT, ensure_ascii=False)]).attempts == 1
    assert _run_extract_full(["壊れた", json.dumps(GOOD_OUTPUT, ensure_ascii=False)]).attempts == 2
    assert _run_extract_full(["壊れた", "まだ壊れた"]).attempts == 2
    assert _run_extract_full([], ocr_text=" ").attempts == 0


# --- Ollama の待ち時間と、起動時のモデル読み込み（V-06 の実測を受けて追加） ---


def test_request_uses_ollama_timeout_setting(monkeypatch: pytest.MonkeyPatch) -> None:
    # 待ち時間は固定値ではなく OLLAMA_TIMEOUT_SEC を使う（モデルの読み込みで120秒を超えたため）。
    monkeypatch.setattr(slm_service.settings, "OLLAMA_TIMEOUT_SEC", 222.0)
    timeouts: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        timeouts.append(request.extensions["timeout"])
        return httpx.Response(200, json={"response": json.dumps(GOOD_OUTPUT, ensure_ascii=False)})

    async def _run() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            await SLMService(client=client).extract_metadata(OCR_TEXT)

    asyncio.run(_run())
    assert timeouts and all(value["read"] == 222.0 for value in timeouts)


def test_timeout_error_is_logged_with_its_type(caplog: pytest.LogCaptureFixture) -> None:
    # ReadTimeout は内容が空のことがあるため、例外の種類をログに出す。
    with caplog.at_level("ERROR", logger="app.services.slm_service"):
        result, fake = run_extract([httpx.ReadTimeout(""), httpx.ReadTimeout("")])

    assert result == {} or all(value is None for value in result.values())
    assert fake.call_count == MAX_ATTEMPTS
    assert "ReadTimeout" in caplog.text


def test_describe_http_error_includes_type_and_detail() -> None:
    assert slm_service.describe_http_error(httpx.ReadTimeout("")) == "ReadTimeout"
    assert slm_service.describe_http_error(httpx.ConnectError("refused")) == "ConnectError: refused"


def run_warm_up(responses: list[ResponseSpec], attempts: int = 3) -> tuple[bool, FakeOllama]:
    """偽 Ollama でモデルの読み込みを実行する（やり直しの間隔は 0 秒）。"""
    fake = FakeOllama(responses)

    async def _run() -> bool:
        async with httpx.AsyncClient(transport=httpx.MockTransport(fake.handler)) as client:
            return await SLMService(client=client).warm_up(attempts=attempts, interval_sec=0)

    return asyncio.run(_run()), fake


def test_warm_up_loads_model_without_prompt(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(slm_service.settings, "OLLAMA_MODEL", "qwen2.5:7b-instruct-q4_K_M")
    monkeypatch.setattr(slm_service.settings, "OLLAMA_KEEP_ALIVE", "-1")
    loaded, fake = run_warm_up([httpx.Response(200, json={"done": True, "done_reason": "load"})])

    assert loaded is True
    assert fake.payloads == [{"model": "qwen2.5:7b-instruct-q4_K_M", "stream": False, "keep_alive": -1}]


def test_warm_up_retries_until_ollama_answers() -> None:
    loaded, fake = run_warm_up(
        [
            httpx.ConnectError("refused"),
            httpx.Response(503, json={"error": "starting"}),
            httpx.Response(200, json={"done": True}),
        ]
    )

    assert loaded is True
    assert fake.call_count == 3


def test_warm_up_gives_up_without_raising(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level("WARNING", logger="app.services.slm_service"):
        loaded, fake = run_warm_up([httpx.ConnectError("refused")] * 2, attempts=2)

    assert loaded is False
    assert fake.call_count == 2
    assert "ConnectError" in caplog.text
    assert "最初の文書の解析時に読み込みます" in caplog.text
