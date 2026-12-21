"""非同期キュー（ワーカー・復旧・タイムアウト・同時実行数）と retry API のテスト。"""

import asyncio
import time
import uuid
from pathlib import Path
from typing import Awaitable, Callable, Iterator, Optional

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

import app.main as main_module
from app.core.security import CSRF_COOKIE, CSRF_HEADER
from app.main import app
from app.models.audit_log import AuditLog
from app.models.document import DocumentRecord
from app.models.user import UserRole
from app.schemas.document import DocumentStatus
from app.services.pipeline_service import (
    AnalysisResult,
    DocumentPipelineService,
    get_pipeline_service,
    save_to_quarantine,
)
from app.services.queue_service import (
    FILE_MISSING_MESSAGE,
    TIMEOUT_MESSAGE,
    UNEXPECTED_MESSAGE,
    DocumentQueue,
    content_type_for,
)
from app.services.validation_service import ValidationService
from tests.conftest import DEFAULT_PASSWORD, UserFactory, login
from tests.fakes import GOOD_RAW, PDF_BYTES, FakeOcr, FakeSlm


def make_pipeline(raw: Optional[dict] = None, ocr: Optional[FakeOcr] = None) -> DocumentPipelineService:
    return DocumentPipelineService(
        ocr_engine=ocr or FakeOcr(),
        slm_service=FakeSlm(GOOD_RAW if raw is None else raw),
        validation_service=ValidationService(confidence_threshold=0.85),
    )


def add_pending(session_factory: sessionmaker[Session], filename: str = "scan.pdf") -> str:
    """隔離領域にファイルを置き、PENDING のレコードを作って文書 ID を返す。"""
    document_id = str(uuid.uuid4())
    path = asyncio.run(save_to_quarantine(PDF_BYTES, filename, document_id))
    with session_factory() as db:
        db.add(DocumentRecord.new_pending(document_id, filename, path, None))
        db.commit()
    return document_id


def get_record(session_factory: sessionmaker[Session], document_id: str) -> DocumentRecord:
    with session_factory() as db:
        record = db.get(DocumentRecord, document_id)
        assert record is not None
        return record


def make_queue(
    session_factory: sessionmaker[Session],
    pipeline_factory: Callable[[], DocumentPipelineService],
    concurrency: int = 1,
    timeout_sec: float = 5,
) -> DocumentQueue:
    return DocumentQueue(session_factory, pipeline_factory, concurrency, timeout_sec)


class SlowPipeline(DocumentPipelineService):
    """解析に時間がかかる偽パイプライン。同時に解析している件数の最大値を記録する。"""

    def __init__(self, delay: float, tracker: dict[str, int]) -> None:
        super().__init__(ocr_engine=FakeOcr(), slm_service=FakeSlm(GOOD_RAW))
        self._delay = delay
        self._tracker = tracker

    async def analyze_document(self, file_bytes: bytes, content_type: str, document_id: str) -> AnalysisResult:
        self._tracker["running"] += 1
        self._tracker["max"] = max(self._tracker["max"], self._tracker["running"])
        try:
            await asyncio.sleep(self._delay)
            return await super().analyze_document(file_bytes, content_type, document_id)
        finally:
            self._tracker["running"] -= 1


@pytest.fixture(autouse=True)
def _use_storage(storage: Path) -> Path:
    return storage


# --- DocumentQueue ---


def test_worker_processes_pending_to_awaiting_approval(session_factory: sessionmaker[Session]) -> None:
    document_id = add_pending(session_factory)
    queue = make_queue(session_factory, make_pipeline)

    async def run() -> None:
        await queue.start()
        queue.enqueue(document_id)
        await queue.join()
        await queue.stop()

    asyncio.run(run())

    record = get_record(session_factory, document_id)
    assert record.status == "AWAITING_APPROVAL"
    assert record.ai_extracted is not None
    assert record.ai_extracted["document_type"] == "通知書"
    assert record.error_message is None
    # 項目ごとの自動判定（P2-02）も保存する。
    assert record.field_checks is not None
    assert record.field_checks["sender"]["suspicious"] is False


def test_low_confidence_becomes_needs_review(session_factory: sessionmaker[Session]) -> None:
    document_id = add_pending(session_factory)
    queue = make_queue(session_factory, lambda: make_pipeline({**GOOD_RAW, "document_type": None}))
    queue.enqueue(document_id)
    asyncio.run(queue.drain())
    assert get_record(session_factory, document_id).status == "NEEDS_REVIEW"


def test_start_requeues_documents_left_pending(session_factory: sessionmaker[Session]) -> None:
    """前回の起動中に処理しきれなかった PENDING を、起動時に積み直して処理する。"""
    first = add_pending(session_factory)
    second = add_pending(session_factory)
    queue = make_queue(session_factory, make_pipeline)

    async def run() -> None:
        await queue.start()
        await queue.join()
        await queue.stop()

    asyncio.run(run())

    assert get_record(session_factory, first).status == "AWAITING_APPROVAL"
    assert get_record(session_factory, second).status == "AWAITING_APPROVAL"


def test_timeout_marks_failed(session_factory: sessionmaker[Session]) -> None:
    document_id = add_pending(session_factory)
    tracker = {"running": 0, "max": 0}
    queue = make_queue(session_factory, lambda: SlowPipeline(1.0, tracker), timeout_sec=0.05)
    queue.enqueue(document_id)
    asyncio.run(queue.drain())

    record = get_record(session_factory, document_id)
    assert record.status == "FAILED"
    assert record.error_message == TIMEOUT_MESSAGE
    assert Path(record.destination_path).is_file()


def test_unexpected_error_marks_failed_without_details(session_factory: sessionmaker[Session]) -> None:
    class BrokenPipeline(DocumentPipelineService):
        async def analyze_document(self, file_bytes: bytes, content_type: str, document_id: str) -> AnalysisResult:
            raise RuntimeError("C:/internal/secret")

    document_id = add_pending(session_factory)
    queue = make_queue(session_factory, lambda: BrokenPipeline(ocr_engine=FakeOcr(), slm_service=FakeSlm({})))
    queue.enqueue(document_id)
    asyncio.run(queue.drain())

    record = get_record(session_factory, document_id)
    assert record.status == "FAILED"
    assert record.error_message == UNEXPECTED_MESSAGE


def test_missing_file_marks_failed(session_factory: sessionmaker[Session]) -> None:
    document_id = add_pending(session_factory)
    Path(get_record(session_factory, document_id).destination_path).unlink()
    queue = make_queue(session_factory, make_pipeline)
    queue.enqueue(document_id)
    asyncio.run(queue.drain())

    record = get_record(session_factory, document_id)
    assert record.status == "FAILED"
    assert record.error_message == FILE_MISSING_MESSAGE


def test_ocr_failure_marks_failed(session_factory: sessionmaker[Session]) -> None:
    document_id = add_pending(session_factory)
    queue = make_queue(session_factory, lambda: make_pipeline(ocr=FakeOcr(error=RuntimeError("down"))))
    queue.enqueue(document_id)
    asyncio.run(queue.drain())

    record = get_record(session_factory, document_id)
    assert record.status == "FAILED"
    assert record.ai_extracted is None
    assert record.to_response().metadata is None


def test_non_pending_document_is_skipped(session_factory: sessionmaker[Session]) -> None:
    document_id = add_pending(session_factory)
    with session_factory() as db:
        db.get(DocumentRecord, document_id).status = DocumentStatus.APPROVED.value
        db.commit()
    calls: list[int] = []

    def factory() -> DocumentPipelineService:
        calls.append(1)
        return make_pipeline()

    queue = make_queue(session_factory, factory)
    queue.enqueue(document_id)
    asyncio.run(queue.drain())

    assert calls == []
    assert get_record(session_factory, document_id).status == "APPROVED"


@pytest.mark.parametrize("concurrency", [1, 2])
def test_concurrency_limits_parallel_analyses(
    file_session_factory: sessionmaker[Session], concurrency: int
) -> None:
    session_factory = file_session_factory
    ids = [add_pending(session_factory) for _ in range(4)]
    tracker = {"running": 0, "max": 0}
    queue = make_queue(session_factory, lambda: SlowPipeline(0.05, tracker), concurrency=concurrency)

    async def run() -> None:
        await queue.start()
        await queue.join()
        await queue.stop()

    asyncio.run(run())

    assert tracker["max"] == concurrency
    assert all(get_record(session_factory, i).status == "AWAITING_APPROVAL" for i in ids)


def test_extraction_is_audited(session_factory: sessionmaker[Session]) -> None:
    document_id = add_pending(session_factory)
    queue = make_queue(session_factory, make_pipeline)
    queue.enqueue(document_id)
    asyncio.run(queue.drain())

    with session_factory() as db:
        log = db.scalars(select(AuditLog).where(AuditLog.document_id == document_id)).one()
        assert log.action == "EXTRACTED"
        assert log.actor_id is None
        assert log.detail["status"] == "AWAITING_APPROVAL"


@pytest.mark.parametrize(
    ("filename", "expected"),
    [("a.PDF", "application/pdf"), ("b.jpeg", "image/jpeg"), ("c.tif", "image/tiff"), ("d.png", "image/png")],
)
def test_content_type_for(filename: str, expected: str) -> None:
    assert content_type_for(filename) == expected


# --- API（upload は 202・retry） ---


@pytest.fixture()
def client(
    app_client: TestClient, make_user: UserFactory, run_queue: Callable[[], None]
) -> Iterator[TestClient]:
    make_user("registrar", UserRole.REGISTRAR)
    make_user("approver", UserRole.APPROVER)
    holder = {"pipeline": make_pipeline()}
    app.dependency_overrides[get_pipeline_service] = lambda: holder["pipeline"]
    app_client.holder = holder  # type: ignore[attr-defined]
    app_client.run_queue = run_queue  # type: ignore[attr-defined]
    login(app_client, "registrar")
    yield app_client


def post_upload(client: TestClient) -> dict:
    response = client.post(
        "/api/v1/documents/upload", files={"file": ("scan.pdf", PDF_BYTES, "application/pdf")}
    )
    assert response.status_code == 202
    return response.json()


def test_upload_returns_pending_then_worker_completes(client: TestClient, storage: Path) -> None:
    body = post_upload(client)

    assert body["status"] == "PENDING"
    assert body["metadata"] is None
    assert Path(body["destination_path"]).parent == storage / "QUARANTINE"
    assert client.get(f"/api/v1/documents/{body['document_id']}").json()["status"] == "PENDING"

    client.run_queue()  # type: ignore[attr-defined]

    fetched = client.get(f"/api/v1/documents/{body['document_id']}").json()
    assert fetched["status"] == "AWAITING_APPROVAL"
    assert fetched["metadata"]["document_type"] == "通知書"
    assert not (storage / "APPROVED").exists()


def test_retry_failed_document(client: TestClient, session_factory: sessionmaker[Session]) -> None:
    client.holder["pipeline"] = make_pipeline(ocr=FakeOcr(error=RuntimeError("down")))  # type: ignore[attr-defined]
    document_id = post_upload(client)["document_id"]
    client.run_queue()  # type: ignore[attr-defined]
    assert client.get(f"/api/v1/documents/{document_id}").json()["status"] == "FAILED"

    client.holder["pipeline"] = make_pipeline()  # type: ignore[attr-defined]
    retried = client.post(f"/api/v1/documents/{document_id}/retry")

    assert retried.status_code == 202
    assert retried.json()["status"] == "PENDING"
    assert retried.json()["error_message"] is None
    client.run_queue()  # type: ignore[attr-defined]
    assert client.get(f"/api/v1/documents/{document_id}").json()["status"] == "AWAITING_APPROVAL"

    with session_factory() as db:
        actions = db.scalars(
            select(AuditLog.action).where(AuditLog.document_id == document_id).order_by(AuditLog.id)
        ).all()
    assert actions == ["UPLOAD", "EXTRACTED", "RETRY", "EXTRACTED"]


def test_retry_rejects_non_failed_document(client: TestClient) -> None:
    document_id = post_upload(client)["document_id"]
    assert client.post(f"/api/v1/documents/{document_id}/retry").status_code == 409  # PENDING
    client.run_queue()  # type: ignore[attr-defined]
    assert client.post(f"/api/v1/documents/{document_id}/retry").status_code == 409  # AWAITING_APPROVAL
    assert client.post("/api/v1/documents/unknown/retry").status_code == 404


def test_only_registrar_can_retry(client: TestClient) -> None:
    client.holder["pipeline"] = make_pipeline(ocr=FakeOcr(error=RuntimeError("down")))  # type: ignore[attr-defined]
    document_id = post_upload(client)["document_id"]
    client.run_queue()  # type: ignore[attr-defined]

    login(client, "approver")
    assert client.post(f"/api/v1/documents/{document_id}/retry").status_code == 403


def test_pending_document_cannot_be_approved(client: TestClient) -> None:
    document_id = post_upload(client)["document_id"]
    login(client, "approver")
    payload = {**GOOD_RAW, "confidence_score": 0.9, "needs_review": False}
    assert client.post(f"/api/v1/documents/{document_id}/approve", json=payload).status_code == 409


# --- lifespan で起動した実ワーカーとの結合 ---


def test_lifespan_starts_workers_and_processes_upload(
    file_session_factory: sessionmaker[Session],
    storage: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.core.database import get_db
    from app.services import user_service

    session_factory = file_session_factory
    with session_factory() as db:
        user_service.create_user(
            db, "registrar", "registrar", UserRole.REGISTRAR, DEFAULT_PASSWORD, must_change_password=False
        )
    monkeypatch.setattr(main_module, "init_db", lambda: None)
    monkeypatch.setattr(main_module, "SessionLocal", session_factory)
    monkeypatch.setattr(main_module, "get_pipeline_service", make_pipeline)
    # 起動時のモデル読み込みは別のテストで確かめる（ここでは実際の Ollama に接続しない）。
    monkeypatch.setattr(main_module.settings, "OLLAMA_WARMUP_ON_STARTUP", False)

    def override_db() -> Iterator[Session]:
        with session_factory() as db:
            yield db

    app.dependency_overrides[get_db] = override_db
    try:
        with TestClient(app, base_url="https://testserver") as client:
            response = client.post(
                "/api/v1/auth/login", json={"username": "registrar", "password": DEFAULT_PASSWORD}
            )
            assert response.status_code == 200
            client.headers[CSRF_HEADER] = client.cookies.get(CSRF_COOKIE)
            uploaded = client.post(
                "/api/v1/documents/upload", files={"file": ("scan.pdf", PDF_BYTES, "application/pdf")}
            )
            assert uploaded.status_code == 202

            deadline = time.monotonic() + 5
            status = "PENDING"
            while status == "PENDING" and time.monotonic() < deadline:
                time.sleep(0.05)
                status = client.get(f"/api/v1/documents/{uploaded.json()['document_id']}").json()["status"]
            assert status == "AWAITING_APPROVAL"
    finally:
        app.dependency_overrides.clear()


# --- 起動時のモデル読み込み ---


class _IdleQueue:
    """lifespan の確認用に、何もしない解析キュー。"""

    def __init__(self, **_: object) -> None:
        self.started = False
        self.stopped = False

    async def start(self) -> None:
        self.started = True

    async def stop(self) -> None:
        self.stopped = True


def _patch_lifespan(monkeypatch: pytest.MonkeyPatch, warm_up: Callable[[], Awaitable[bool]]) -> None:
    monkeypatch.setattr(main_module, "init_db", lambda: None)
    monkeypatch.setattr(main_module, "DocumentQueue", _IdleQueue)

    class _FakeSlm:
        async def warm_up(self) -> bool:
            return await warm_up()

    monkeypatch.setattr(main_module, "SLMService", _FakeSlm)


def test_lifespan_warms_up_model_in_background(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []

    async def warm_up() -> bool:
        calls.append("warm_up")
        return True

    _patch_lifespan(monkeypatch, warm_up)
    monkeypatch.setattr(main_module.settings, "OLLAMA_WARMUP_ON_STARTUP", True)
    with TestClient(app, base_url="https://testserver") as client:
        assert client.get("/health").status_code == 200
        task = app.state.warmup_task
        deadline = time.monotonic() + 5
        while not task.done() and time.monotonic() < deadline:
            time.sleep(0.01)
        assert task.done()
    assert calls == ["warm_up"]


def test_lifespan_skips_warm_up_when_disabled(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []

    async def warm_up() -> bool:
        calls.append("warm_up")
        return True

    _patch_lifespan(monkeypatch, warm_up)
    monkeypatch.setattr(main_module.settings, "OLLAMA_WARMUP_ON_STARTUP", False)
    with TestClient(app, base_url="https://testserver"):
        assert app.state.warmup_task is None
    assert calls == []


def test_lifespan_cancels_unfinished_warm_up_on_shutdown(monkeypatch: pytest.MonkeyPatch) -> None:
    # Ollama の応答を待っている途中で止めても、終了処理が止まらない（アプリの起動・終了を妨げない）。
    events: list[str] = []

    async def warm_up() -> bool:
        events.append("started")
        try:
            await asyncio.sleep(3600)
        except asyncio.CancelledError:
            events.append("cancelled")
            raise
        return True

    _patch_lifespan(monkeypatch, warm_up)
    monkeypatch.setattr(main_module.settings, "OLLAMA_WARMUP_ON_STARTUP", True)
    started = time.monotonic()
    with TestClient(app, base_url="https://testserver"):
        deadline = time.monotonic() + 5
        while not events and time.monotonic() < deadline:
            time.sleep(0.01)
    assert events == ["started", "cancelled"]
    assert time.monotonic() - started < 5


def test_warm_up_model_logs_unexpected_errors(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    async def warm_up() -> bool:
        raise RuntimeError("boom")

    _patch_lifespan(monkeypatch, warm_up)
    with caplog.at_level("ERROR", logger="app.main"):
        asyncio.run(main_module.warm_up_model())
    assert "起動時のモデル読み込み" in caplog.text
