"""ローカル OCR サービスのテスト（実際の YomiToku・Tesseract の代わりに偽のエンジンを使う）。"""

import asyncio
import io
import sys
import types
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterator

import numpy as np
import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app import engines
from app.config import settings
from app.main import app, get_backend, get_lock
from app.render import UnsupportedDocumentError, iter_pages

EVAL_PDF = Path(__file__).resolve().parents[2] / "backend" / "eval" / "documents" / "dummy_01_notice.pdf"


class FakeBackend:
    """呼ばれたページの大きさを記録し、ページ番号入りのテキストを返す。"""

    name = "fake"

    def __init__(self) -> None:
        self.sizes: list[tuple[int, int]] = []

    def recognize(self, image: Image.Image) -> str:
        self.sizes.append(image.size)
        return f"ページ{len(self.sizes)}の本文"


@pytest.fixture()
def backend() -> FakeBackend:
    return FakeBackend()


@pytest.fixture()
def client(backend: FakeBackend) -> Iterator[TestClient]:
    """モデルを読み込まず（lifespan を動かさず）、偽のエンジンを差し込んだ TestClient。"""
    lock = asyncio.Lock()
    app.dependency_overrides[get_backend] = lambda: backend
    app.dependency_overrides[get_lock] = lambda: lock
    app.state.backend = backend
    yield TestClient(app)
    app.dependency_overrides.clear()
    app.state.backend = None


def png_bytes(size: tuple[int, int] = (200, 100)) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", size, "white").save(buffer, "PNG")
    return buffer.getvalue()


def tiff_bytes(pages: int) -> bytes:
    frames = [Image.new("RGB", (120, 80 + index), "white") for index in range(pages)]
    buffer = io.BytesIO()
    frames[0].save(buffer, "TIFF", save_all=True, append_images=frames[1:])
    return buffer.getvalue()


# --- 画像化 ---


def test_pdf_is_rendered_with_configured_dpi() -> None:
    pages = list(iter_pages(EVAL_PDF.read_bytes(), "application/pdf", dpi=100, max_pages=5))
    assert len(pages) == 1
    # A4（595 x 842 pt）を 100dpi で描画すると約 827 x 1169 ピクセル。
    width, height = pages[0].size
    assert abs(width - 827) <= 2 and abs(height - 1169) <= 2
    assert pages[0].mode == "RGB"


def test_multi_page_tiff_respects_max_pages() -> None:
    pages = list(iter_pages(tiff_bytes(3), "image/tiff", dpi=200, max_pages=2))
    assert [page.size for page in pages] == [(120, 80), (120, 81)]


@pytest.mark.parametrize(
    ("data", "content_type"),
    [(b"not a pdf", "application/pdf"), (b"not an image", "image/png"), (png_bytes(), "text/plain")],
)
def test_unreadable_or_unsupported_documents_are_rejected(data: bytes, content_type: str) -> None:
    with pytest.raises(UnsupportedDocumentError):
        list(iter_pages(data, content_type, dpi=200, max_pages=5))


# --- API ---


def test_ocr_returns_text_pages_and_engine(client: TestClient, backend: FakeBackend) -> None:
    response = client.post("/ocr", files={"file": ("scan.tif", tiff_bytes(2), "image/tiff")})

    assert response.status_code == 200
    body = response.json()
    assert body["text"] == "ページ1の本文\n\nページ2の本文"
    assert body["pages"] == 2
    assert body["engine"] == "fake"
    assert body["elapsed_sec"] >= 0


def test_ocr_infers_type_from_extension(client: TestClient) -> None:
    response = client.post("/ocr", files={"file": ("scan.pdf", EVAL_PDF.read_bytes(), "application/octet-stream")})
    assert response.status_code == 200
    assert response.json()["pages"] == 1


def test_ocr_rejects_empty_unsupported_and_oversized(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    assert client.post("/ocr", files={"file": ("a.png", b"", "image/png")}).status_code == 400
    assert client.post("/ocr", files={"file": ("a.txt", b"x", "text/plain")}).status_code == 400
    assert client.post("/ocr", files={"file": ("a.pdf", b"%PDF broken", "application/pdf")}).status_code == 400
    monkeypatch.setattr(settings, "MAX_UPLOAD_MB", 1)
    big = b"\x89PNG" + b"\0" * (1024 * 1024)
    assert client.post("/ocr", files={"file": ("a.png", big, "image/png")}).status_code == 413


def test_engine_failure_returns_generic_message(client: TestClient, backend: FakeBackend, monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(image: Image.Image) -> str:
        raise RuntimeError("CUDA out of memory at /opt/models/secret")

    monkeypatch.setattr(backend, "recognize", broken)
    response = client.post("/ocr", files={"file": ("a.png", png_bytes(), "image/png")})

    assert response.status_code == 500
    assert response.json() == {"detail": "OCR に失敗しました。"}


def test_health_reports_engine(client: TestClient) -> None:
    assert client.get("/health").json() == {"status": "ok", "engine": settings.ENGINE}


# --- YomiToku の結果の組み立て（偽の yomitoku モジュールで確かめる） ---


@dataclass
class Block:
    contents: str
    order: int
    box: list[int] = field(default_factory=lambda: [0, 0, 10, 10])


@dataclass
class Cell:
    contents: str
    row: int
    col: int


@dataclass
class Table:
    order: int
    cells: list[Cell]
    box: list[int] = field(default_factory=lambda: [0, 0, 10, 10])


@dataclass
class Results:
    paragraphs: list[Any]
    tables: list[Any]


def install_fake_yomitoku(monkeypatch: pytest.MonkeyPatch, received: dict[str, Any]) -> None:
    """P2-09 で実際の YomiToku が返した並びを再現する偽の yomitoku モジュールを入れる。

    YomiToku は左の列を読み終えてから右の列に移るため、右寄せで冒頭に書かれた文書番号・日付が
    order の後ろの方になる（請求書 dummy_02 で確認）。
    """

    class FakeAnalyzer:
        def __init__(self, configs: dict[str, Any], visualize: bool, device: str) -> None:
            received["device"] = device
            received["configs"] = configs

        def __call__(self, array: np.ndarray) -> tuple[Results, None, None]:
            received["shape"] = array.shape
            received["first_pixel"] = tuple(array[0, 0])
            return (
                Results(
                    paragraphs=[
                        Block("みなと市 総務部情報政策課 御中", order=0, box=[160, 482, 529, 568]),
                        Block("お支払期限 2026年12月25日", order=1, box=[170, 933, 607, 973]),
                        Block("", order=4, box=[0, 2000, 10, 2010]),
                        Block("請求書", order=3, box=[675, 185, 944, 245]),
                        Block("請求番号:MDS-2026-1130", order=4, box=[1071, 308, 1466, 350]),
                        Block("株式会社ミナトデータサービス", order=5, box=[1000, 612, 1470, 655]),
                    ],
                    tables=[Table(order=2, cells=[Cell("金額", 0, 1), Cell("品目", 0, 0)], box=[169, 1024, 1044, 1074])],
                ),
                None,
                None,
            )

    module = types.ModuleType("yomitoku")
    module.DocumentAnalyzer = FakeAnalyzer  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "yomitoku", module)


def test_yomitoku_backend_orders_blocks_top_to_bottom(monkeypatch: pytest.MonkeyPatch) -> None:
    """既定では上から下に並べ、右寄せの冒頭（題名・文書番号）を先頭に出す。表はセルを行・列の順に出す。"""
    received: dict[str, Any] = {}
    install_fake_yomitoku(monkeypatch, received)

    backend = engines.create_backend("yomitoku", "cpu", "jpn")
    text = backend.recognize(Image.new("RGB", (4, 3), (255, 0, 0)))

    assert text.splitlines() == [
        "請求書",
        "請求番号:MDS-2026-1130",
        "みなと市 総務部情報政策課 御中",
        "株式会社ミナトデータサービス",
        "お支払期限 2026年12月25日",
        "品目",
        "金額",
    ]
    assert received["device"] == "cpu"
    assert received["shape"] == (3, 4, 3)
    # RGB の赤が BGR（OpenCV の並び）に変換されて渡る。
    assert received["first_pixel"] == (0, 0, 255)


def test_yomitoku_reading_order_can_be_selected(monkeypatch: pytest.MonkeyPatch) -> None:
    install_fake_yomitoku(monkeypatch, {})

    backend = engines.create_backend("yomitoku", "cpu", "jpn", reading_order="yomitoku")
    lines = backend.recognize(Image.new("RGB", (4, 3))).splitlines()

    assert lines[0] == "みなと市 総務部情報政策課 御中"
    assert lines[-1] == "株式会社ミナトデータサービス"


def test_local_model_dir_points_every_module_to_saved_weights(tmp_path: Path) -> None:
    """ビルド時に保存した重み（モジュールごとの設定）を、DocumentAnalyzer の configs に渡す形にする。"""
    for module in engines.YOMITOKU_MODULES:
        (tmp_path / module).mkdir()
        (tmp_path / module / engines.MODULE_CONFIG_NAME).write_text("hf_hub_repo: x\n", encoding="utf-8")

    configs = engines.yomitoku_local_configs(str(tmp_path))

    assert configs["ocr"]["text_detector"]["path_cfg"].endswith("module-config.yaml")
    assert set(configs["ocr"]) == {"text_detector", "text_recognizer"}
    assert set(configs["layout_analyzer"]) == {"layout_parser", "table_structure_recognizer"}
    assert engines.yomitoku_local_configs("") == {}


def test_missing_saved_weights_fail_loudly(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        engines.yomitoku_local_configs(str(tmp_path))


def test_unknown_engine_is_rejected() -> None:
    with pytest.raises(ValueError):
        engines.create_backend("unknown", "cpu", "jpn")
