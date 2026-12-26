"""Temporary unauthenticated HTTP/WebSocket reverse proxies for local ports.

Exposes ``127.0.0.1:{port}`` under ``{base_path}/p/{port}-{key}/`` until it
expires or is stopped. Requests strip the proxy prefix and ``xun_web_token``
cookies; responses rewrite root-relative ``Location`` and ``Set-Cookie`` paths.
"""

from __future__ import annotations

import asyncio
import secrets
import time
from contextlib import suppress
from dataclasses import dataclass, field
from typing import Any, AsyncIterator, Callable, Optional

from aiohttp import ClientError, ClientSession, ClientTimeout, WSMsgType
from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import RedirectResponse, StreamingResponse
from pydantic import BaseModel, Field
from starlette.types import Scope

from .proxy import filter_request_headers, filter_response_headers
from .web_auth import COOKIE_NAME

MIN_PROXY_TTL_SECONDS = 60
DEFAULT_PROXY_TTL_SECONDS = 1800
MAX_PROXY_TTL_SECONDS = 3600
MAX_PROXY_PORTS = 16

_HTTP_METHODS = ["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"]


class ProxyStartRequest(BaseModel):
    port: int = Field(ge=1, le=65535)
    ttl: int = Field(default=DEFAULT_PROXY_TTL_SECONDS, ge=MIN_PROXY_TTL_SECONDS, le=MAX_PROXY_TTL_SECONDS)


class ProxyRenewRequest(BaseModel):
    ttl: Optional[int] = Field(default=None, ge=MIN_PROXY_TTL_SECONDS, le=MAX_PROXY_TTL_SECONDS)


@dataclass
class _ProxyEntry:
    id: str
    port: int
    ttl: int
    expires_at: float
    timer: asyncio.TimerHandle
    websockets: set[WebSocket] = field(default_factory=set)


class PortProxyManager:
    """Manages short-lived local port reverse proxies on a WebDisplayService."""

    def __init__(
        self,
        *,
        base_path: str = "",
        forbidden_port: Callable[[], int] = lambda: 0,
        max_proxies: int = MAX_PROXY_PORTS,
        websocket_heartbeat: float = 20.0,
    ) -> None:
        self._proxy_path = f"{base_path.rstrip('/')}/p"
        self._forbidden_port = forbidden_port
        self._max_proxies = max_proxies
        self._websocket_heartbeat = websocket_heartbeat
        self._entries: dict[str, _ProxyEntry] = {}
        self._by_port: dict[int, str] = {}
        self._client: ClientSession | None = None

    @property
    def proxy_path(self) -> str:
        return self._proxy_path

    async def open(self) -> None:
        if self._client is None or self._client.closed:
            self._client = ClientSession(
                auto_decompress=False,
                timeout=ClientTimeout(total=None),
            )

    async def close(self) -> None:
        sockets: list[WebSocket] = []
        for entry in list(self._entries.values()):
            entry.timer.cancel()
            sockets.extend(entry.websockets)
            entry.websockets.clear()
        self._entries.clear()
        self._by_port.clear()
        await self._close_websockets(sockets)
        if self._client is not None and not self._client.closed:
            await self._client.close()
        self._client = None

    async def _ensure_client(self) -> ClientSession:
        await self.open()
        assert self._client is not None
        return self._client

    def start(self, port: int, ttl: int = DEFAULT_PROXY_TTL_SECONDS) -> dict[str, Any]:
        self._sweep()
        if not (1 <= port <= 65535):
            raise HTTPException(422, "Port must be between 1 and 65535")
        if port == self._forbidden_port():
            raise HTTPException(400, "Cannot proxy the web service's own port")
        if not (MIN_PROXY_TTL_SECONDS <= ttl <= MAX_PROXY_TTL_SECONDS):
            raise HTTPException(422, f"TTL must be between {MIN_PROXY_TTL_SECONDS} and {MAX_PROXY_TTL_SECONDS} seconds")
        if port in self._by_port:
            raise HTTPException(409, f"Port {port} is already proxied")
        if len(self._entries) >= self._max_proxies:
            raise HTTPException(429, "Too many active port proxies; stop one first")

        entry_id = f"{port}-{secrets.token_urlsafe(8)}"
        timer = asyncio.get_running_loop().call_later(ttl, self.stop, entry_id)
        entry = _ProxyEntry(
            id=entry_id,
            port=port,
            ttl=ttl,
            expires_at=time.time() + ttl,
            timer=timer,
        )
        self._entries[entry_id] = entry
        self._by_port[port] = entry_id
        return self._info(entry)

    def renew(self, entry_id: str, ttl: int | None = None) -> dict[str, Any]:
        self._sweep()
        entry = self._entries.get(entry_id)
        if entry is None:
            raise HTTPException(404, "Port proxy not found")
        new_ttl = entry.ttl if ttl is None else ttl
        if not (MIN_PROXY_TTL_SECONDS <= new_ttl <= MAX_PROXY_TTL_SECONDS):
            raise HTTPException(422, f"TTL must be between {MIN_PROXY_TTL_SECONDS} and {MAX_PROXY_TTL_SECONDS} seconds")
        entry.timer.cancel()
        entry.ttl = new_ttl
        entry.expires_at = time.time() + new_ttl
        entry.timer = asyncio.get_running_loop().call_later(new_ttl, self.stop, entry_id)
        return self._info(entry)

    def stop(self, entry_id: str) -> bool:
        entry = self._entries.pop(entry_id, None)
        if entry is None:
            return False
        if self._by_port.get(entry.port) == entry_id:
            del self._by_port[entry.port]
        entry.timer.cancel()
        sockets = list(entry.websockets)
        entry.websockets.clear()
        if sockets:
            with suppress(RuntimeError):
                asyncio.get_running_loop().create_task(self._close_websockets(sockets))
        return True

    def list(self) -> list[dict[str, Any]]:
        self._sweep()
        return [self._info(entry) for entry in sorted(self._entries.values(), key=lambda e: e.port)]

    def get(self, entry_id: str) -> _ProxyEntry | None:
        self._sweep()
        return self._entries.get(entry_id)

    def _sweep(self) -> None:
        now = time.time()
        expired = [entry_id for entry_id, entry in self._entries.items() if entry.expires_at <= now]
        for entry_id in expired:
            self.stop(entry_id)

    def _info(self, entry: _ProxyEntry) -> dict[str, Any]:
        return {
            "id": entry.id,
            "port": entry.port,
            "url": f"{self._proxy_path}/{entry.id}/",
            "expires_at": entry.expires_at,
            "ttl": entry.ttl,
        }

    @staticmethod
    async def _close_websockets(sockets: list[WebSocket]) -> None:
        for ws in sockets:
            with suppress(Exception):
                await ws.close(code=1001)

    def _split_target(self, scope: Scope, entry: _ProxyEntry, subpath: str) -> tuple[str, str, str]:
        """Return (public_prefix, upstream_tail, query_suffix)."""
        root_path = scope.get("root_path", "").rstrip("/")
        route_prefix = f"{self._proxy_path}/{entry.id}"
        public_prefix = f"{root_path}{route_prefix}"
        raw_path = scope.get("raw_path")
        raw_str = raw_path.decode("latin-1") if isinstance(raw_path, bytes) else scope.get("path", "")
        if raw_str.startswith(public_prefix):
            tail = raw_str[len(public_prefix):]
        elif raw_str.startswith(route_prefix):
            tail = raw_str[len(route_prefix):]
        else:
            tail = f"/{subpath}" if subpath else ""
        raw_query = scope.get("query_string", b"")
        query_suffix = f"?{raw_query.decode('latin-1')}" if raw_query else ""
        return public_prefix, tail, query_suffix

    async def proxy_http(self, request: Request, entry_id: str, subpath: str = "") -> Any:
        entry = self.get(entry_id)
        if entry is None:
            raise HTTPException(404, "Port proxy not found")

        public_prefix, tail, query_suffix = self._split_target(request.scope, entry, subpath)
        if tail == "":
            return RedirectResponse(f"{public_prefix}/{query_suffix}", status_code=307)

        target = f"http://127.0.0.1:{entry.port}{tail}{query_suffix}"
        req_headers = filter_request_headers(
            request.headers.items(),
            host=request.headers.get("host", ""),
            scheme=request.url.scheme,
            remote=request.client.host if request.client else None,
            prefix=public_prefix,
            strip_cookies=(COOKIE_NAME,),
        )
        has_body = (
            request.method not in {"GET", "HEAD", "OPTIONS"}
            or "content-length" in request.headers
            or "transfer-encoding" in request.headers
        )
        body = request.stream() if has_body else None

        client = await self._ensure_client()
        try:
            upstream = await client.request(
                request.method,
                target,
                headers=req_headers,
                data=body,
                allow_redirects=False,
            )
        except (ClientError, OSError) as error:
            raise HTTPException(502, f"Upstream unavailable: {error}") from error

        resp_headers = filter_response_headers(upstream.headers.items(), prefix=public_prefix)

        async def stream() -> AsyncIterator[bytes]:
            completed = False
            try:
                async for chunk in upstream.content.iter_any():
                    yield chunk
                completed = True
            finally:
                if completed:
                    upstream.release()
                else:
                    upstream.close()

        response = StreamingResponse(stream(), status_code=upstream.status, media_type=None)
        for key, value in resp_headers:
            response.headers.append(key, value)
        return response

    async def proxy_websocket(self, websocket: WebSocket, entry_id: str, subpath: str = "") -> None:
        entry = self.get(entry_id)
        if entry is None:
            await websocket.close(code=1008)
            return

        public_prefix, tail, query_suffix = self._split_target(websocket.scope, entry, subpath)
        upstream_path = tail or "/"
        target = f"ws://127.0.0.1:{entry.port}{upstream_path}{query_suffix}"
        protocols = [
            p.strip()
            for p in websocket.headers.get("sec-websocket-protocol", "").split(",")
            if p.strip()
        ]
        req_headers = filter_request_headers(
            websocket.headers.items(),
            host=websocket.headers.get("host", ""),
            scheme="https" if websocket.url.scheme == "wss" else "http",
            remote=websocket.client.host if websocket.client else None,
            prefix=public_prefix,
            websocket=True,
            strip_cookies=(COOKIE_NAME,),
        )

        client = await self._ensure_client()
        try:
            upstream = await client.ws_connect(
                target,
                headers=req_headers,
                protocols=protocols,
                autoclose=True,
                autoping=True,
                heartbeat=self._websocket_heartbeat,
            )
        except (ClientError, OSError):
            await websocket.close(code=1011)
            return

        await websocket.accept(subprotocol=upstream.protocol)
        entry.websockets.add(websocket)

        async def down_to_up() -> None:
            try:
                while True:
                    message = await websocket.receive()
                    msg_type = message.get("type")
                    if msg_type == "websocket.disconnect":
                        break
                    if (text := message.get("text")) is not None:
                        await upstream.send_str(text)
                    elif (data := message.get("bytes")) is not None:
                        await upstream.send_bytes(data)
            except WebSocketDisconnect:
                pass

        async def up_to_down() -> None:
            async for message in upstream:
                if message.type == WSMsgType.TEXT:
                    await websocket.send_text(message.data)
                elif message.type == WSMsgType.BINARY:
                    await websocket.send_bytes(message.data)
                elif message.type in {WSMsgType.CLOSE, WSMsgType.CLOSED, WSMsgType.ERROR}:
                    break

        tasks = {
            asyncio.create_task(down_to_up()),
            asyncio.create_task(up_to_down()),
        }
        try:
            done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for task in pending:
                task.cancel()
            await asyncio.gather(*pending, return_exceptions=True)
            for task in done:
                with suppress(Exception):
                    task.result()
        finally:
            entry.websockets.discard(websocket)
            with suppress(Exception):
                await upstream.close()
            with suppress(Exception):
                await websocket.close()


def install_port_proxy(app: FastAPI, manager: PortProxyManager, *, api_path: str) -> None:
    """Register authenticated management APIs and unauthenticated /p/{id}/ proxy routes."""

    @app.get(api_path)
    async def list_proxies() -> dict[str, list[dict[str, Any]]]:
        return {"proxies": manager.list()}

    @app.post(f"{api_path}/start", status_code=201)
    async def start_proxy(request: ProxyStartRequest) -> dict[str, Any]:
        return manager.start(request.port, request.ttl)

    @app.post(f"{api_path}/{{entry_id}}/renew")
    async def renew_proxy(entry_id: str, request: Optional[ProxyRenewRequest] = None) -> dict[str, Any]:
        return manager.renew(entry_id, request.ttl if request is not None else None)

    @app.post(f"{api_path}/{{entry_id}}/stop")
    async def stop_proxy(entry_id: str) -> dict[str, bool]:
        if not manager.stop(entry_id):
            raise HTTPException(404, "Port proxy not found")
        return {"stopped": True}

    @app.api_route(f"{manager.proxy_path}/{{entry_id}}", methods=_HTTP_METHODS, include_in_schema=False)
    async def proxy_root(request: Request, entry_id: str) -> Any:
        return await manager.proxy_http(request, entry_id, "")

    @app.api_route(f"{manager.proxy_path}/{{entry_id}}/{{subpath:path}}", methods=_HTTP_METHODS, include_in_schema=False)
    async def proxy_subpath(request: Request, entry_id: str, subpath: str) -> Any:
        return await manager.proxy_http(request, entry_id, subpath)

    @app.websocket(f"{manager.proxy_path}/{{entry_id}}")
    async def proxy_ws_root(websocket: WebSocket, entry_id: str) -> None:
        await manager.proxy_websocket(websocket, entry_id, "")

    @app.websocket(f"{manager.proxy_path}/{{entry_id}}/{{subpath:path}}")
    async def proxy_ws_subpath(websocket: WebSocket, entry_id: str, subpath: str) -> None:
        await manager.proxy_websocket(websocket, entry_id, subpath)
