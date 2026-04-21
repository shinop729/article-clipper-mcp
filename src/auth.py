"""
認証ミドルウェア

Bearer Token認証によるAPIアクセス制御。
環境変数 MCP_API_KEY でAPIキーを設定。
"""

import os
import secrets
from typing import Optional

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse, Response


class HostHeaderMiddleware:
    """
    Hostヘッダー正規化ミドルウェア（Pure ASGI）

    Fly.ioなどのリバースプロキシ環境でHostヘッダーを正規化。
    MCPライブラリのHost検証エラー（421 Misdirected Request）を回避。
    """

    def __init__(self, app, expected_host: Optional[str] = None):
        self.app = app
        self.expected_host = expected_host or os.getenv("FLY_APP_NAME", "")
        if self.expected_host and not self.expected_host.endswith(".fly.dev"):
            self.expected_host = f"{self.expected_host}.fly.dev"

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and self.expected_host:
            new_headers = []
            host_found = False
            for name, value in scope.get("headers", []):
                if name == b"host":
                    new_headers.append((b"host", self.expected_host.encode()))
                    host_found = True
                else:
                    new_headers.append((name, value))

            if not host_found:
                new_headers.append((b"host", self.expected_host.encode()))

            scope = dict(scope)
            scope["headers"] = new_headers

        await self.app(scope, receive, send)


class BearerAuthMiddleware(BaseHTTPMiddleware):
    """
    Bearer Token認証ミドルウェア

    Authorization: Bearer <token> ヘッダーを検証する。
    """

    EXEMPT_PATHS = {"/health", "/healthz"}
    EXEMPT_PREFIXES = ("/web/", "/web")

    def __init__(self, app, api_key: Optional[str] = None, enabled: bool = True):
        super().__init__(app)
        self.api_key = api_key
        self.enabled = enabled and bool(api_key)

    async def dispatch(self, request: Request, call_next) -> Response:
        if not self.enabled:
            return await call_next(request)

        path = request.url.path
        if path in self.EXEMPT_PATHS:
            return await call_next(request)
        if path == "/web" or path.startswith("/web/"):
            return await call_next(request)

        auth_header = request.headers.get("Authorization")

        if not auth_header:
            return JSONResponse(
                status_code=401,
                content={
                    "error": "Unauthorized",
                    "message": "Missing Authorization header",
                    "hint": "Use 'Authorization: Bearer <token>' header",
                },
            )

        parts = auth_header.split(" ")
        if len(parts) != 2 or parts[0].lower() != "bearer":
            return JSONResponse(
                status_code=401,
                content={
                    "error": "Unauthorized",
                    "message": "Invalid Authorization header format",
                    "hint": "Use 'Authorization: Bearer <token>' format",
                },
            )

        token = parts[1]

        if not secrets.compare_digest(token, self.api_key):
            return JSONResponse(
                status_code=401,
                content={
                    "error": "Unauthorized",
                    "message": "Invalid API key",
                },
            )

        return await call_next(request)


def generate_api_key(length: int = 32) -> str:
    """安全なAPIキーを生成"""
    return secrets.token_urlsafe(length)


def get_api_key_from_env() -> Optional[str]:
    """環境変数からAPIキーを取得"""
    return os.getenv("MCP_API_KEY")
