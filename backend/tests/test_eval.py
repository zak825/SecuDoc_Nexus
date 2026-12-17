"""精度評価（eval/）の文書セット・正解データ・評価スクリプトのテスト。"""

import asyncio
import csv
import io
import json
import unicodedata
from pathlib import Path

import pytest
from pypdf import PdfReader

from app.services.pipeline_service import DocumentPipelineService
from app.services.validation_service import ValidationService
from eval import run as eval_run
from eval.dataset import DOCUMENT_TYPES, DOCUMENTS, build_expected
from eval.run import (
    EvalCase,
    StaticTextOcrEngine,
    compare_fields,
    evaluate,
    load_cases,
    normalize_value,
    summarize,
)
from tests.fakes import FakeOcr, FakeSlm

EVAL_DIR = Path(eval_run.__file__).resolve().parent
DOCUMENTS_DIR = EVAL_DIR / "documents"
EXPECTED_PATH = EVAL_DIR / "expected.json"
MAGIC = {".pdf": b"%PDF-", ".png": b"\x89PNG\r\n\x1a\n", ".jpg": b"\xff\xd8\xff"}


def _compact(text: str) -> str:
    return "".join(unicodedata.normalize("NFKC", text).split())


# --- 文書セットと正解データ ---


def test_expected_json_matches_dataset_definition() -> None:
    """expected.json は dataset.py から生成したものと一致する（手で書き換えて食い違わない）。"""
    committed = json.loads(EXPECTED_PATH.read_text(encoding="utf-8"))
    assert committed == build_expected()


def test_dataset_covers_required_variations() -> None:
    """20〜30件・4種別＋その他・和暦と西暦・スキャン風を含み、先頭3件は P1-09 のダミー文書。"""
    assert 20 <= len(DOCUMENTS) <= 30
    assert {spec.document_type for spec in DOCUMENTS} == set(DOCUMENT_TYPES)
    assert [spec.filename for spec in DOCUMENTS[:3]] == [
        "dummy_01_notice.pdf",
        "dummy_02_invoice.pdf",
        "dummy_03_contract.pdf",
    ]
    tags = {tag for spec in DOCUMENTS for tag in spec.tags}
    assert {"和暦", "西暦"} <= tags
    assert any(spec.scan for spec in DOCUMENTS)
    assert {Path(spec.filename).suffix for spec in DOCUMENTS} == {".pdf", ".png", ".jpg"}
    assert len({spec.doc_id for spec in DOCUMENTS}) == len(DOCUMENTS)


@pytest.mark.parametrize("spec", DOCUMENTS, ids=lambda spec: spec.filename)
def test_expected_values_are_consistent_with_text(spec) -> None:  # type: ignore[no-untyped-def]
    """正解の文書種別は5種のいずれか、文書番号・差出人・宛先は本文中に（空白を除いて）現れる。"""
    assert spec.document_type in DOCUMENT_TYPES
    year, month, day = (int(part) for part in spec.issue_date.split("-"))
    assert 1989 <= year <= 2027 and 1 <= month <= 12 and 1 <= day <= 31
    text = _compact(spec.plain_text())
    for value in (spec.document_number, spec.sender, spec.recipient):
        if value is not None:
            assert _compact(value) in text


@pytest.mark.parametrize("spec", DOCUMENTS, ids=lambda spec: spec.filename)
def test_generated_documents_exist_and_pass_upload_checks(spec) -> None:  # type: ignore[no-untyped-def]
    """生成済みの文書と全文テキストがあり、アップロード検証（マジックバイト・PDF の読み込み）を通る。"""
    path = DOCUMENTS_DIR / spec.filename
    data = path.read_bytes()
    assert data.startswith(MAGIC[path.suffix])
    if path.suffix == ".pdf":
        reader = PdfReader(io.BytesIO(data))
        assert not reader.is_encrypted and len(reader.pages) == 1
    sidecar = path.with_suffix(".txt").read_text(encoding="utf-8")
    assert sidecar.strip() == spec.plain_text().strip()


# --- 比較と集計 ---


def test_normalize_value_ignores_width_and_spaces() -> None:
    assert normalize_value("ＫＦ－２６０９　０７") == "KF-260907"
    assert normalize_value("  ") is None
    assert normalize_value(None) is None


def test_compare_fields_treats_null_expected_as_correct_only_when_actual_is_null() -> None:
    expected = {"document_type": "申請書", "issue_date": "2026-01-01", "document_number": None,
                "sender": "青葉県", "recipient": "かもめ町"}
    assert all(compare_fields(expected, dict(expected)).values())
    result = compare_fields(expected, {**expected, "document_number": "第1号", "sender": "青葉県 "})
    assert result["document_number"] is False
    assert result["sender"] is True


def test_load_cases_filters_and_rejects_unknown_names() -> None:
    cases = load_cases(EXPECTED_PATH, ["dummy_02_invoice.pdf"])
    assert [case.filename for case in cases] == ["dummy_02_invoice.pdf"]
    assert cases[0].expected["recipient"] == "みなと市総務部情報政策課"
    with pytest.raises(ValueError):
        load_cases(EXPECTED_PATH, ["missing.pdf"])


def _factory_with_answers(overrides: dict[str, dict]) -> eval_run.PipelineFactory:
    """正解（overrides で一部を差し替え）を返す偽 SLM と、全文テキストの OCR でパイプラインを作る。"""

    def factory(case: EvalCase, documents_dir: Path) -> DocumentPipelineService:
        text = (documents_dir / case.filename).with_suffix(".txt").read_text(encoding="utf-8")
        answer = {**case.expected, **overrides.get(case.filename, {})}
        return DocumentPipelineService(
            ocr_engine=StaticTextOcrEngine(text),
            slm_service=FakeSlm(answer),
            validation_service=ValidationService(confidence_threshold=0.85),
        )

    return factory


def test_evaluate_and_summarize_counts_accuracy_routing_and_time() -> None:
    names = ["dummy_01_notice.pdf", "dummy_02_invoice.pdf", "dummy_03_contract.pdf"]
    cases = load_cases(EXPECTED_PATH, names)
    # 請求書の宛先を部署名なし（P1-09 で起きた誤り）にし、OCR に無い値なので要確認に回ることを確かめる。
    overrides = {"dummy_02_invoice.pdf": {"recipient": "みなと市役所"}}

    rows = asyncio.run(evaluate(cases, DOCUMENTS_DIR, _factory_with_answers(overrides)))
    summary = summarize(rows)

    assert summary["documents"] == 3
    assert summary["accuracy_document_type"] == 1.0
    assert summary["accuracy_recipient"] == pytest.approx(2 / 3, abs=1e-4)
    assert summary["accuracy_all_fields"] == pytest.approx(2 / 3, abs=1e-4)
    assert summary["error_docs"] == 1
    assert summary["error_docs_sent_to_review"] == 1.0
    assert summary["correct_docs_sent_to_review"] == 0.0
    assert summary["status_AWAITING_APPROVAL"] == 2
    assert summary["status_NEEDS_REVIEW"] == 1
    for row in rows:
        assert row.ocr_sec is not None and row.slm_sec is not None and row.total_sec is not None
        assert row.total_sec >= row.ocr_sec
    assert summary["total_sec_mean"] is not None
    # P2-02 の指標：誤りのある文書のうち確信度が閾値未満になった割合と、SLM のリトライ率。
    assert summary["error_docs_below_threshold"] == 1.0
    assert summary["slm_retry_rate"] == 0.0
    assert rows[1].extra["suspicious_fields"] == "recipient"


def test_failed_ocr_counts_as_incorrect_and_review() -> None:
    cases = load_cases(EXPECTED_PATH, ["notice_04.png"])

    def failing(case: EvalCase, documents_dir: Path) -> DocumentPipelineService:
        return DocumentPipelineService(
            ocr_engine=FakeOcr(error=RuntimeError("down")), slm_service=FakeSlm({})
        )

    rows = asyncio.run(evaluate(cases, DOCUMENTS_DIR, failing))
    summary = summarize(rows)

    assert rows[0].status == "FAILED"
    assert summary["accuracy_document_type"] == 0.0
    assert summary["error_docs_sent_to_review"] == 1.0
    assert rows[0].slm_sec == 0.0


def test_main_writes_details_and_summary_csv(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """CLI は詳細と集計の CSV（BOM 付き UTF-8）を出力先に書く。"""
    monkeypatch.setattr(eval_run, "make_pipeline_factory", lambda mode: _factory_with_answers({}))

    exit_code = eval_run.main(
        ["--ocr", "text", "--output-dir", str(tmp_path), "--label", "test",
         "--only", "dummy_01_notice.pdf", "invoice_05.jpg"]
    )

    assert exit_code == 0
    details = next(tmp_path.glob("*_test_details.csv"))
    summary = next(tmp_path.glob("*_test_summary.csv"))
    raw = details.read_bytes()
    assert raw.startswith(b"\xef\xbb\xbf")
    rows = list(csv.DictReader(io.StringIO(raw.decode("utf-8-sig"))))
    assert [row["filename"] for row in rows] == ["dummy_01_notice.pdf", "invoice_05.jpg"]
    assert {"ocr_sec", "slm_sec", "total_sec", "sender_expected", "sender_actual"} <= set(rows[0])
    metrics = dict(csv.reader(io.StringIO(summary.read_text(encoding="utf-8-sig"))))
    assert metrics["ocr_mode"] == "text"
    assert float(metrics["accuracy_all_fields"]) == 1.0
