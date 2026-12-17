"""抽出精度の評価スクリプト（P2-01）。

使い方（backend/ で実行。.env の OCR・Ollama 設定を使う）:
    python -m eval.run                      # OCR_ENGINE の OCR と Ollama で全件を評価
    python -m eval.run --ocr text           # OCR を使わず、文書の全文テキスト（.txt）を SLM に渡す
    python -m eval.run --model qwen2.5:7b-instruct-q4_K_M --label qwen
    python -m eval.run --only dummy_01_notice.pdf dummy_03_contract.pdf

出力（既定は eval/results/）:
    <日時>_<ラベル>_details.csv  … 1件ごとの正解・抽出値・正誤・振り分け・所要時間（ocr_sec・slm_sec・total_sec）
    <日時>_<ラベル>_summary.csv  … 項目別の正答率・振り分け結果・1件あたりの処理時間
CSV は Excel で開けるよう BOM 付き UTF-8 で書く。DB と storage には触れない。
"""

import argparse
import asyncio
import csv
import json
import logging
import statistics
import unicodedata
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Callable, Optional, Sequence

from app.core.config import settings
from app.schemas.document import DocumentStatus
from app.services.ocr_service import OcrEngine, get_ocr_engine
from app.services.pipeline_service import AnalysisResult, DocumentPipelineService
from app.services.queue_service import content_type_for
from app.services.slm_service import SLMService

logger = logging.getLogger(__name__)

EVAL_DIR = Path(__file__).resolve().parent
DEFAULT_EXPECTED = EVAL_DIR / "expected.json"
DEFAULT_DOCUMENTS_DIR = EVAL_DIR / "documents"
DEFAULT_OUTPUT_DIR = EVAL_DIR / "results"

FIELDS = ("document_type", "issue_date", "document_number", "sender", "recipient")
# 人の確認に回る（AI の結果をそのまま承認待ちにしない）ステータス。
REVIEW_STATUSES = frozenset({DocumentStatus.NEEDS_REVIEW.value, DocumentStatus.FAILED.value})


@dataclass(frozen=True)
class EvalCase:
    """評価する文書1件と、その正解。"""

    filename: str
    doc_id: str
    expected: dict[str, Optional[str]]
    note: str = ""


@dataclass
class EvalRow:
    """1件の評価結果。"""

    case: EvalCase
    status: str
    confidence: Optional[float]
    actual: dict[str, Optional[str]]
    correct: dict[str, bool]
    ocr_sec: Optional[float]
    slm_sec: Optional[float]
    total_sec: Optional[float]
    error_message: Optional[str] = None
    extra: dict[str, str] = field(default_factory=dict)

    @property
    def all_correct(self) -> bool:
        """5項目すべてが正解なら True。"""
        return all(self.correct.values())

    @property
    def sent_to_review(self) -> bool:
        """人の確認（NEEDS_REVIEW・FAILED）に回ったら True。"""
        return self.status in REVIEW_STATUSES


class StaticTextOcrEngine(OcrEngine):
    """決まったテキストを返す OCR（--ocr text で、文書の全文テキストを SLM に渡すために使う）。"""

    name = "eval-text"

    def __init__(self, text: str) -> None:
        self._text = text

    async def extract_text(self, file_bytes: bytes, content_type: str) -> str:
        """ファイルの中身にかかわらず、渡されたテキストを返す。"""
        return self._text


def load_cases(expected_path: Path, only: Optional[Sequence[str]] = None) -> list[EvalCase]:
    """expected.json を読み、評価する文書の一覧を返す。only を渡すとそのファイル名だけに絞る。"""
    data = json.loads(expected_path.read_text(encoding="utf-8"))
    cases = [
        EvalCase(
            filename=filename,
            doc_id=str(entry.get("doc_id", "")),
            expected={name: entry["expected"].get(name) for name in FIELDS},
            note=str(entry.get("note", "")),
        )
        for filename, entry in data.items()
    ]
    if only:
        wanted = set(only)
        unknown = wanted - {case.filename for case in cases}
        if unknown:
            raise ValueError(f"expected.json にないファイル名です: {', '.join(sorted(unknown))}")
        cases = [case for case in cases if case.filename in wanted]
    return cases


def normalize_value(value: Optional[str]) -> Optional[str]:
    """比較用に正規化する（NFKC・空白の除去）。空文字は None とみなす。"""
    if value is None:
        return None
    text = "".join(unicodedata.normalize("NFKC", str(value)).split())
    return text or None


def compare_fields(
    expected: dict[str, Optional[str]], actual: dict[str, Optional[str]]
) -> dict[str, bool]:
    """項目ごとに正規化した値が一致するかを返す（正解が null なら、抽出も null で正解）。"""
    return {
        name: normalize_value(expected.get(name)) == normalize_value(actual.get(name))
        for name in FIELDS
    }


def build_row(case: EvalCase, result: AnalysisResult) -> EvalRow:
    """解析結果を正解と突き合わせて EvalRow にする。"""
    metadata = result.metadata
    actual: dict[str, Optional[str]] = {
        name: (getattr(metadata, name) if metadata is not None else None) for name in FIELDS
    }
    timings = result.timings
    extra: dict[str, str] = {
        "slm_attempts": "" if result.slm_attempts is None else str(result.slm_attempts),
        "suspicious_fields": " ".join(
            name for name, check in (result.field_checks or {}).items() if check.suspicious
        ),
    }
    return EvalRow(
        case=case,
        status=result.status.value,
        confidence=metadata.confidence_score if metadata is not None else None,
        actual=actual,
        correct=compare_fields(case.expected, actual),
        ocr_sec=timings.ocr_sec if timings else None,
        slm_sec=timings.slm_sec if timings else None,
        total_sec=timings.total_sec if timings else None,
        error_message=result.error_message,
        extra=extra,
    )


PipelineFactory = Callable[[EvalCase, Path], DocumentPipelineService]


async def evaluate(
    cases: Sequence[EvalCase],
    documents_dir: Path,
    pipeline_factory: PipelineFactory,
) -> list[EvalRow]:
    """文書を1件ずつ（本番のキューと同じく順番に）解析して評価する。"""
    rows: list[EvalRow] = []
    for index, case in enumerate(cases, start=1):
        path = documents_dir / case.filename
        file_bytes = await asyncio.to_thread(path.read_bytes)
        pipeline = pipeline_factory(case, documents_dir)
        result = await pipeline.analyze_document(
            file_bytes, content_type_for(case.filename), str(uuid.uuid4())
        )
        row = build_row(case, result)
        rows.append(row)
        logger.info(
            "[%d/%d] %s status=%s 正解=%d/5 total_sec=%s",
            index,
            len(cases),
            case.filename,
            row.status,
            sum(row.correct.values()),
            f"{row.total_sec:.1f}" if row.total_sec is not None else "-",
        )
    return rows


def _rate(numerator: int, denominator: int) -> Optional[float]:
    return round(numerator / denominator, 4) if denominator else None


def _time_stats(values: list[float], prefix: str) -> dict[str, Optional[float]]:
    if not values:
        return {f"{prefix}_mean": None, f"{prefix}_median": None, f"{prefix}_max": None}
    return {
        f"{prefix}_mean": round(statistics.fmean(values), 2),
        f"{prefix}_median": round(statistics.median(values), 2),
        f"{prefix}_max": round(max(values), 2),
    }


def summarize(
    rows: Sequence[EvalRow], threshold: Optional[float] = None
) -> dict[str, Optional[float]]:
    """項目別の正答率・振り分け結果・処理時間をまとめる。

    - accuracy_<項目>: その項目の正答率（FAILED の文書は不正解として数える）。
    - review_rate: 人の確認（NEEDS_REVIEW・FAILED）に回った割合。
    - error_docs_sent_to_review: 誤りを含む文書のうち、人の確認に回った割合（高いほど安全）。
    - correct_docs_sent_to_review: 全項目が正しい文書のうち、人の確認に回った割合（低いほど手間が少ない）。
    - error_docs_below_threshold: 誤りを含む文書のうち、確信度が閾値未満になった割合（P2-02 の完了条件）。
    - slm_retry_rate: SLM に2回以上問い合わせた（リトライした）文書の割合。
    """
    limit = settings.CONFIDENCE_THRESHOLD if threshold is None else threshold
    total = len(rows)
    summary: dict[str, Optional[float]] = {"documents": float(total)}
    for name in FIELDS:
        summary[f"accuracy_{name}"] = _rate(sum(row.correct[name] for row in rows), total)
    summary["accuracy_all_fields"] = _rate(sum(row.all_correct for row in rows), total)
    summary["field_accuracy_overall"] = _rate(
        sum(sum(row.correct.values()) for row in rows), total * len(FIELDS)
    )

    for status in DocumentStatus:
        count = sum(row.status == status.value for row in rows)
        if count or status.value in REVIEW_STATUSES or status is DocumentStatus.AWAITING_APPROVAL:
            summary[f"status_{status.value}"] = float(count)
    summary["review_rate"] = _rate(sum(row.sent_to_review for row in rows), total)

    error_rows = [row for row in rows if not row.all_correct]
    correct_rows = [row for row in rows if row.all_correct]
    summary["error_docs"] = float(len(error_rows))
    summary["error_docs_sent_to_review"] = _rate(
        sum(row.sent_to_review for row in error_rows), len(error_rows)
    )
    summary["correct_docs_sent_to_review"] = _rate(
        sum(row.sent_to_review for row in correct_rows), len(correct_rows)
    )
    summary["error_docs_below_threshold"] = _rate(
        sum(row.confidence is None or row.confidence < limit for row in error_rows),
        len(error_rows),
    )
    attempts = [int(row.extra["slm_attempts"]) for row in rows if row.extra.get("slm_attempts")]
    summary["slm_retry_rate"] = _rate(sum(count > 1 for count in attempts), len(attempts))

    for prefix, values in (
        ("ocr_sec", [row.ocr_sec for row in rows if row.ocr_sec is not None]),
        ("slm_sec", [row.slm_sec for row in rows if row.slm_sec is not None]),
        ("total_sec", [row.total_sec for row in rows if row.total_sec is not None]),
    ):
        summary.update(_time_stats(values, prefix))
    return summary


def _format_float(value: Optional[float], digits: int = 2) -> str:
    return "" if value is None else f"{value:.{digits}f}"


def write_details_csv(rows: Sequence[EvalRow], path: Path) -> None:
    """1件ごとの結果を CSV（BOM 付き UTF-8）に書く。"""
    extra_columns = sorted({key for row in rows for key in row.extra})
    header = ["doc_id", "filename", "status", "confidence", "all_correct", "correct_count"]
    for name in FIELDS:
        header += [f"{name}_expected", f"{name}_actual", f"{name}_ok"]
    header += ["ocr_sec", "slm_sec", "total_sec", *extra_columns, "error_message", "note"]

    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(header)
        for row in rows:
            record: list[object] = [
                row.case.doc_id,
                row.case.filename,
                row.status,
                _format_float(row.confidence, 4),
                int(row.all_correct),
                sum(row.correct.values()),
            ]
            for name in FIELDS:
                record += [
                    row.case.expected.get(name) or "",
                    row.actual.get(name) or "",
                    int(row.correct[name]),
                ]
            record += [
                _format_float(row.ocr_sec),
                _format_float(row.slm_sec),
                _format_float(row.total_sec),
                *(row.extra.get(column, "") for column in extra_columns),
                row.error_message or "",
                row.case.note,
            ]
            writer.writerow(record)


def write_summary_csv(summary: dict[str, Optional[float]], meta: dict[str, str], path: Path) -> None:
    """集計結果と実行条件を CSV（BOM 付き UTF-8）に書く。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(["metric", "value"])
        for key, value in meta.items():
            writer.writerow([key, value])
        for key, value in summary.items():
            writer.writerow([key, "" if value is None else value])


def make_pipeline_factory(ocr_mode: str) -> PipelineFactory:
    """OCR の使い方（engine / text）に応じたパイプラインの作り方を返す。SLM は全件で共有する。"""
    slm = SLMService()
    if ocr_mode == "text":

        def text_factory(case: EvalCase, documents_dir: Path) -> DocumentPipelineService:
            text_path = (documents_dir / case.filename).with_suffix(".txt")
            text = text_path.read_text(encoding="utf-8")
            return DocumentPipelineService(ocr_engine=StaticTextOcrEngine(text), slm_service=slm)

        return text_factory

    shared = DocumentPipelineService(ocr_engine=get_ocr_engine(), slm_service=slm)
    return lambda case, documents_dir: shared


def run_meta(ocr_mode: str, label: str) -> dict[str, str]:
    """集計 CSV の先頭に書く実行条件。"""
    return {
        "label": label,
        "executed_at": datetime.now().isoformat(timespec="seconds"),
        "ocr_mode": ocr_mode,
        "ocr_engine": settings.OCR_ENGINE if ocr_mode == "engine" else "text（全文テキスト）",
        "ollama_model": settings.OLLAMA_MODEL,
        "output_format": settings.OLLAMA_OUTPUT_FORMAT,
        "slm_fields_mode": settings.SLM_FIELDS_MODE,
        "ocr_head_chars": str(settings.OCR_HEAD_CHARS),
        "ocr_tail_chars": str(settings.OCR_TAIL_CHARS),
        "confidence_threshold": str(settings.CONFIDENCE_THRESHOLD),
    }


def print_summary(summary: dict[str, Optional[float]]) -> None:
    """集計結果を画面に出す。"""
    print("---- 評価結果 ----")
    for key, value in summary.items():
        print(f"{key:32s} {'' if value is None else value}")


def main(argv: Optional[list[str]] = None) -> int:
    """コマンドラインから評価を実行する。"""
    parser = argparse.ArgumentParser(description="抽出精度を評価し、結果を CSV に出す。")
    parser.add_argument(
        "--ocr",
        choices=("engine", "text"),
        default="engine",
        help="engine: OCR_ENGINE の OCR を使う（既定） / text: 文書の全文テキストを SLM に渡す",
    )
    parser.add_argument("--expected", type=Path, default=DEFAULT_EXPECTED)
    parser.add_argument("--documents-dir", type=Path, default=DEFAULT_DOCUMENTS_DIR)
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_OUTPUT_DIR)
    parser.add_argument("--only", nargs="+", help="評価するファイル名（expected.json のキー）")
    parser.add_argument("--model", help="OLLAMA_MODEL を一時的に上書きする（モデル比較用）")
    parser.add_argument("--label", default="", help="出力ファイル名に付けるラベル")
    parser.add_argument(
        "--output-format", choices=("schema", "json"), help="OLLAMA_OUTPUT_FORMAT を一時的に上書きする"
    )
    parser.add_argument(
        "--fields-mode", choices=("rules", "full"), help="SLM_FIELDS_MODE を一時的に上書きする"
    )
    parser.add_argument("--head-chars", type=int, help="OCR_HEAD_CHARS を一時的に上書きする")
    parser.add_argument("--tail-chars", type=int, help="OCR_TAIL_CHARS を一時的に上書きする")
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    if args.model:
        settings.OLLAMA_MODEL = args.model
    if args.output_format:
        settings.OLLAMA_OUTPUT_FORMAT = args.output_format
    if args.fields_mode:
        settings.SLM_FIELDS_MODE = args.fields_mode
    if args.head_chars is not None:
        settings.OCR_HEAD_CHARS = args.head_chars
    if args.tail_chars is not None:
        settings.OCR_TAIL_CHARS = args.tail_chars
    label = args.label or settings.OLLAMA_MODEL.replace(":", "-").replace("/", "-")

    cases = load_cases(args.expected, args.only)
    rows = asyncio.run(evaluate(cases, args.documents_dir, make_pipeline_factory(args.ocr)))
    summary = summarize(rows)

    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    details_path = args.output_dir / f"{stamp}_{label}_details.csv"
    summary_path = args.output_dir / f"{stamp}_{label}_summary.csv"
    write_details_csv(rows, details_path)
    write_summary_csv(summary, run_meta(args.ocr, label), summary_path)

    print_summary(summary)
    print(f"詳細: {details_path}")
    print(f"集計: {summary_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
