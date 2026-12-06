"""Swagger UI（/docs）。CSRF トークンを自動でヘッダーに付けて送る。

GET 以外の API は Cookie の CSRF トークンと X-CSRF-Token ヘッダーの一致を求める（main.py の csrf_protect）。
標準の Swagger UI ではヘッダーを付けられないため、送信直前に Cookie を読んで付ける requestInterceptor を足す。
"""

import json

from fastapi import APIRouter
from fastapi.responses import HTMLResponse

from app.core.security import CSRF_COOKIE, CSRF_HEADER

SWAGGER_JS_URL = "https://cdn.jsdelivr.net/npm/swagger-ui-dist@5/swagger-ui-bundle.js"
SWAGGER_CSS_URL = "https://cdn.jsdelivr.net/npm/swagger-ui-dist@5/swagger-ui.css"


def build_swagger_ui_html(openapi_url: str, title: str) -> str:
    """CSRF ヘッダーを自動で付ける Swagger UI の HTML を返す。"""
    config = json.dumps(
        {"openapiUrl": openapi_url, "cookieName": CSRF_COOKIE, "headerName": CSRF_HEADER}
    )
    page_title = json.dumps(title)[1:-1].replace("<", "\\u003c")
    return f"""<!DOCTYPE html>
<html lang="ja">
<head>
<meta charset="utf-8">
<title>{page_title} - Swagger UI</title>
<link rel="stylesheet" href="{SWAGGER_CSS_URL}">
</head>
<body>
<div id="swagger-ui"></div>
<script src="{SWAGGER_JS_URL}"></script>
<script>
const config = {config};
function readCookie(name) {{
  for (const part of document.cookie.split(";")) {{
    const [key, ...rest] = part.trim().split("=");
    if (key === name) return decodeURIComponent(rest.join("="));
  }}
  return null;
}}
SwaggerUIBundle({{
  url: config.openapiUrl,
  dom_id: "#swagger-ui",
  deepLinking: true,
  withCredentials: true,
  requestInterceptor: (request) => {{
    const token = readCookie(config.cookieName);
    if (token) request.headers[config.headerName] = token;
    return request;
  }},
}});
</script>
</body>
</html>
"""


def create_docs_router(openapi_url: str, title: str) -> APIRouter:
    """/docs を返すルーターを作る。"""
    router = APIRouter()
    html = build_swagger_ui_html(openapi_url, title)

    @router.get("/docs", include_in_schema=False)
    async def swagger_ui() -> HTMLResponse:
        return HTMLResponse(html)

    return router
