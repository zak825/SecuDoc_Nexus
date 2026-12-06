"""Swagger UI（/docs）が CSRF ヘッダーを自動で付ける設定になっているかのテスト。"""

from fastapi.testclient import TestClient

from app.api.docs import build_swagger_ui_html
from app.core.security import CSRF_COOKIE, CSRF_HEADER


def test_docs_page_attaches_csrf_header(app_client: TestClient) -> None:
    response = app_client.get("/docs")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    body = response.text
    assert "requestInterceptor" in body
    assert f'"cookieName": "{CSRF_COOKIE}"' in body
    assert f'"headerName": "{CSRF_HEADER}"' in body
    assert '"openapiUrl": "/openapi.json"' in body


def test_docs_is_not_in_openapi_schema(app_client: TestClient) -> None:
    paths = app_client.get("/openapi.json").json()["paths"]

    assert "/docs" not in paths


def test_title_cannot_break_out_of_html() -> None:
    html = build_swagger_ui_html("/openapi.json", "</title><script>alert(1)</script>")

    assert "<script>alert(1)" not in html
