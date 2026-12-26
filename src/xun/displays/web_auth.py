"""Cookie/JWT authentication middleware and login routes for the web service."""

from __future__ import annotations

import base64
import hmac
import json
import re
import time
from functools import cache
from http.cookies import SimpleCookie
from typing import Any
from urllib.parse import urlencode, urlsplit

import jinja2
from fastapi import FastAPI, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from starlette.requests import HTTPConnection
from starlette.responses import JSONResponse, Response
from starlette.types import Message

from ..core.config import ASSET_DIR

COOKIE_NAME = "xun_web_token"
COOKIE_TTL_SECONDS = 7 * 24 * 60 * 60
COOKIE_REFRESH_WINDOW_SECONDS = 5 * 24 * 60 * 60


def _b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


_JWT_HEADER = _b64url_encode(b'{"alg":"HS256","typ":"JWT"}')


@cache
def _login_template() -> jinja2.Template:
    return jinja2.Environment(autoescape=True).from_string(
        (ASSET_DIR / "login.template.html").read_text(encoding="utf-8")
    )


def _tokens_match(value: str, expected: str) -> bool:
    return bool(value) and hmac.compare_digest(value.encode("utf-8"), expected.encode("utf-8"))


def _cookie_signing_key(token: str) -> bytes:
    return hmac.digest(token.encode("utf-8"), b"xun-web-cookie-v1", "sha256")


def _issue_cookie_jwt(signing_key: bytes, *, now: float | None = None) -> str:
    exp = int((time.time() if now is None else now) + COOKIE_TTL_SECONDS)
    payload = _b64url_encode(json.dumps({"exp": exp}, separators=(",", ":")).encode("utf-8"))
    signature = _b64url_encode(hmac.digest(signing_key, f"{_JWT_HEADER}.{payload}".encode("ascii"), "sha256"))
    return f"{_JWT_HEADER}.{payload}.{signature}"


def _verify_cookie_jwt(value: str, signing_key: bytes, *, now: float | None = None) -> int | None:
    if not value.isascii():
        return None
    parts = value.split(".")
    if len(parts) != 3 or parts[0] != _JWT_HEADER:
        return None
    header, payload, signature = parts
    expected = _b64url_encode(
        hmac.digest(signing_key, f"{header}.{payload}".encode("ascii"), "sha256")
    )
    if not hmac.compare_digest(signature, expected):
        return None
    try:
        claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    except (ValueError, TypeError):
        return None
    if not isinstance(claims, dict):
        return None
    exp = claims.get("exp")
    if not isinstance(exp, int) or isinstance(exp, bool):
        return None
    return exp if exp > (time.time() if now is None else now) else None


def _is_https(connection: HTTPConnection) -> bool:
    forwarded = connection.headers.get("x-forwarded-proto", "").split(",", 1)[0].strip().lower()
    return connection.url.scheme == "https" or forwarded == "https"


def install_auth(
    app: FastAPI,
    *,
    token: str,
    base_path: str,
    session_path: str,
    docs_path: str,
    proxy_path: str = "",
) -> None:
    signing_key = _cookie_signing_key(token)
    chat_path = f"{base_path}/chat"
    login_path = f"{base_path}/login"
    logout_path = f"{base_path}/logout"
    # '<session>/srv/<key>/...' urls are self-authenticating: the key is the
    # credential and its mount vanishes on stop or expiry, so the prefix is
    # safe to open as long as sessions may not be named 'srv' (see mount()).
    serve_prefix = re.compile(rf"^{re.escape(session_path)}(?:/.*)?/srv/")

    def cookie_header(connection: HTTPConnection, *, now: float | None = None) -> str:
        root_path = connection.scope.get("root_path", "").rstrip("/")
        cookie = SimpleCookie()
        cookie[COOKIE_NAME] = _issue_cookie_jwt(signing_key, now=now)
        morsel = cookie[COOKIE_NAME]
        morsel["max-age"] = str(COOKIE_TTL_SECONDS)
        morsel["path"] = f"{root_path}{base_path}/"
        morsel["httponly"] = True
        morsel["samesite"] = "strict"
        if _is_https(connection):
            morsel["secure"] = True
        return morsel.OutputString()

    def login_target(value: str) -> str:
        parsed = urlsplit(value)
        if (
            parsed.scheme
            or parsed.netloc
            or not parsed.path.startswith("/")
            or parsed.path.startswith("//")
            or parsed.path.rstrip("/") != chat_path
        ):
            return f"{chat_path}/"
        return parsed.path + (f"?{parsed.query}" if parsed.query else "")

    def login_response(
        request: Request,
        next_path: str,
        *,
        error: str = "",
        status_code: int = 200,
    ) -> HTMLResponse:
        root_path = request.scope.get("root_path", "").rstrip("/")
        return HTMLResponse(
            _login_template().render(
                action=f"{root_path}{login_path}",
                target=login_target(next_path),
                error=error,
            ),
            status_code=status_code,
        )

    @app.get(login_path, response_class=HTMLResponse)
    async def login_page(request: Request, next: str = "/") -> HTMLResponse:
        return login_response(request, next)

    @app.post(login_path)
    async def login(
        request: Request,
        submitted: str = Form(..., alias="token"),
        next: str = Form("/"),
    ) -> Response:
        target = login_target(next)
        if not _tokens_match(submitted.strip(), token):
            return login_response(request, target, error="Invalid access token", status_code=401)
        root_path = request.scope.get("root_path", "").rstrip("/")
        response = RedirectResponse(f"{root_path}{target}" if root_path else target, status_code=303)
        response.headers.append("set-cookie", cookie_header(request))
        return response

    @app.post(logout_path)
    async def logout(request: Request) -> RedirectResponse:
        root_path = request.scope.get("root_path", "").rstrip("/")
        response = RedirectResponse(f"{root_path}{login_path}", status_code=303)
        response.delete_cookie(
            COOKIE_NAME,
            path=f"{root_path}{base_path}/",
            httponly=True,
            samesite="strict",
            secure=_is_https(request),
        )
        return response

    def auth_middleware(app: Any) -> Any:
        async def middleware(scope: dict[str, Any], receive: Any, send: Any) -> None:
            if scope["type"] not in {"http", "websocket"}:
                await app(scope, receive, send)
                return

            async def log_non_success_response(message: Message) -> None:
                if message["type"] == "http.response.start" and not 200 <= message["status"] < 300:
                    print(f"{scope.get('method', '')} {scope.get('path', '')} -> {message['status']}")
                await send(message)

            connection = HTTPConnection(scope)
            root_path = scope.get("root_path", "").rstrip("/")
            request_path = connection.url.path
            if root_path and request_path.startswith(root_path):
                request_path = request_path[len(root_path):] or "/"
            mount_path = request_path.rstrip("/")
            if (
                proxy_path
                and ".." not in request_path.split("/")
                and (request_path == proxy_path or request_path.startswith(f"{proxy_path}/"))
            ):
                # Port proxies are intentionally unauthenticated (and must never emit
                # xun_web_token cookie refreshes onto upstream responses).
                await app(scope, receive, log_non_success_response)
                return

            is_get_head = scope["type"] == "http" and scope.get("method") in {"GET", "HEAD"}
            if is_get_head and mount_path == base_path:
                query = f"?{connection.url.query}" if connection.url.query else ""
                response = RedirectResponse(f"{root_path}{chat_path}/{query}")
                await response(scope, receive, log_non_success_response)
                return

            bearer = connection.headers.get("authorization", "")
            header_token = bearer[7:] if bearer.lower().startswith("bearer ") else ""
            if _tokens_match(header_token, token):
                await app(scope, receive, log_non_success_response)
                return

            now = time.time()
            cookie_exp = _verify_cookie_jwt(connection.cookies.get(COOKIE_NAME, ""), signing_key, now=now)
            if cookie_exp is not None:
                send_response = log_non_success_response
                if (
                    scope["type"] == "http"
                    and request_path not in {login_path, logout_path}
                    and cookie_exp - now < COOKIE_REFRESH_WINDOW_SECONDS
                ):
                    refreshed = cookie_header(connection, now=now).encode("latin-1")

                    async def send_with_refresh(message: Message) -> None:
                        if message["type"] == "http.response.start":
                            headers = list(message.get("headers", []))
                            headers.append((b"set-cookie", refreshed))
                            message = {**message, "headers": headers}
                        await log_non_success_response(message)

                    send_response = send_with_refresh
                await app(scope, receive, send_response)
                return

            if is_get_head and (
                serve_prefix.match(request_path)
                or request_path == docs_path
                or request_path.startswith(f"{docs_path}/")
            ):
                await app(scope, receive, log_non_success_response)
                return

            if request_path in {login_path, logout_path}:
                await app(scope, receive, log_non_success_response)
                return

            query_token = connection.query_params.get("token")
            if scope["type"] == "http" and mount_path == chat_path and _tokens_match(query_token or "", token):
                query = urlencode([
                    (key, value)
                    for key, value in connection.query_params.multi_items()
                    if key != "token"
                ])
                response = RedirectResponse(
                    f"{root_path}{chat_path}/?{query}" if query else f"{root_path}{chat_path}/",
                    status_code=303,
                )
                response.headers.append("set-cookie", cookie_header(connection))
                await response(scope, receive, log_non_success_response)
            elif scope["type"] == "websocket":
                await send({"type": "websocket.close", "code": 1008})
            elif is_get_head and mount_path == chat_path:
                target = f"{request_path}?{connection.url.query}" if connection.url.query else request_path
                response = RedirectResponse(f"{root_path}{login_path}?{urlencode({'next': target})}", status_code=303)
                await response(scope, receive, log_non_success_response)
            else:
                response = JSONResponse({"detail": "Not authenticated"}, status_code=401)
                await response(scope, receive, log_non_success_response)

        return middleware

    app.add_middleware(auth_middleware)
