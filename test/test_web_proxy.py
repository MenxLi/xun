import asyncio
import unittest

import aiohttp
from aiohttp import WSMsgType, web

from xun.displays.web_auth import COOKIE_NAME
from xun.displays.web_display import WebDisplay
from xun.displays.web_service import SimpleSession, WebDisplayService


async def _start_upstream() -> tuple[web.AppRunner, int]:
    app = web.Application()

    async def echo(request: web.Request) -> web.Response:
        body = await request.text()
        return web.json_response({
            "method": request.method,
            "path": request.path,
            "raw_path": request.raw_path,
            "body": body,
            "auth": request.headers.get("Authorization", ""),
            "cookie": request.headers.get("Cookie", ""),
            "prefix": request.headers.get("X-Forwarded-Prefix", ""),
            "fwd_host": request.headers.getall("X-Forwarded-Host", []),
            "fwd_proto": request.headers.getall("X-Forwarded-Proto", []),
            "fwd_for": request.headers.getall("X-Forwarded-For", []),
        })

    async def redirect_handler(_: web.Request) -> web.Response:
        return web.Response(
            status=302,
            headers=[
                ("Location", "/login"),
                ("Set-Cookie", "sid=abc; Path=/; HttpOnly"),
                ("Set-Cookie", "prefs=1; Path=/app"),
            ],
        )

    async def ws_handler(request: web.Request) -> web.WebSocketResponse:
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        await ws.send_json({
            "path": request.path,
            "cookie": request.headers.get("Cookie", ""),
            "prefix": request.headers.get("X-Forwarded-Prefix", ""),
        })
        async for message in ws:
            if message.type == WSMsgType.TEXT:
                await ws.send_str(f"echo:{message.data}")
            elif message.type == WSMsgType.BINARY:
                await ws.send_bytes(b"bin:" + message.data)
        return ws

    app.router.add_route("*", "/redirect", redirect_handler)
    app.router.add_get("/ws", ws_handler)
    app.router.add_route("*", "/{tail:.*}", echo)

    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    sockets = site._server.sockets  # type: ignore[union-attr]
    port = sockets[0].getsockname()[1]
    return runner, port


class WebPortProxyTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.upstream_runner, self.upstream_port = await _start_upstream()
        self.token = "secret-test-token"
        self.service = WebDisplayService(
            host="127.0.0.1",
            port=0,
            token=self.token,
            base_path="/alice",
        )
        self.service.mount(SimpleSession("/", WebDisplay(expose_files=False)))
        self.service.start(blocking=False)
        self.base_url = f"http://127.0.0.1:{self.service.port}/alice"
        self.auth_headers = {"Authorization": f"Bearer {self.token}"}

    async def asyncTearDown(self) -> None:
        self.service.stop()
        await self.upstream_runner.cleanup()

    async def test_management_auth_and_validation(self) -> None:
        async with aiohttp.ClientSession() as client:
            async with client.get(f"{self.base_url}/api/proxies") as resp:
                self.assertEqual(resp.status, 401)

            async with client.post(
                f"{self.base_url}/api/proxies/start",
                headers=self.auth_headers,
                json={"port": self.service.port, "ttl": 600},
            ) as resp:
                self.assertEqual(resp.status, 400)

            async with client.post(
                f"{self.base_url}/api/proxies/start",
                headers=self.auth_headers,
                json={"port": self.upstream_port, "ttl": 7200},
            ) as resp:
                self.assertEqual(resp.status, 422)

            async with client.post(
                f"{self.base_url}/api/proxies/start",
                headers=self.auth_headers,
                json={"port": self.upstream_port, "ttl": 600},
            ) as resp:
                self.assertEqual(resp.status, 201)
                created = await resp.json()
                self.assertEqual(created["port"], self.upstream_port)
                self.assertTrue(created["id"].startswith(f"{self.upstream_port}-"))
                self.assertEqual(created["url"], f"/alice/p/{created['id']}/")

            # Duplicate port is rejected
            async with client.post(
                f"{self.base_url}/api/proxies/start",
                headers=self.auth_headers,
                json={"port": self.upstream_port, "ttl": 600},
            ) as resp:
                self.assertEqual(resp.status, 409)

            # Renew extends expiration
            old_expires = created["expires_at"]
            async with client.post(
                f"{self.base_url}/api/proxies/{created['id']}/renew",
                headers=self.auth_headers,
                json={"ttl": 3600},
            ) as resp:
                self.assertEqual(resp.status, 200)
                renewed = await resp.json()
                self.assertGreater(renewed["expires_at"], old_expires + 2000)

            # Stop removes proxy
            async with client.post(
                f"{self.base_url}/api/proxies/{created['id']}/stop",
                headers=self.auth_headers,
            ) as resp:
                self.assertEqual(resp.status, 200)

            async with client.get(f"{self.base_url}/api/proxies", headers=self.auth_headers) as resp:
                self.assertEqual((await resp.json())["proxies"], [])

    async def test_http_proxy_path_headers_cookies_and_redirects(self) -> None:
        async with aiohttp.ClientSession() as client:
            async with client.post(
                f"{self.base_url}/api/proxies/start",
                headers=self.auth_headers,
                json={"port": self.upstream_port, "ttl": 600},
            ) as resp:
                proxy = await resp.json()

            entry_id = proxy["id"]
            prefix = f"/alice/p/{entry_id}"

            # Plain port path without random suffix is rejected
            async with client.get(f"{self.base_url}/p/{self.upstream_port}/") as resp:
                self.assertEqual(resp.status, 404)

            # Missing trailing slash redirects to trailing slash preserving query
            async with client.get(f"{self.base_url}/p/{entry_id}?a=1", allow_redirects=False) as resp:
                self.assertEqual(resp.status, 307)
                self.assertEqual(resp.headers["Location"], f"{prefix}/?a=1")

            # Unauthenticated POST passes custom Authorization, strips xun_web_token cookie, strips prefix
            # and preserves outer proxy's X-Forwarded-Host/Proto without duplicating them
            async with client.post(
                f"{self.base_url}/p/{entry_id}/items/42?q=ok",
                headers={
                    "Authorization": "Bearer upstream-token",
                    "Cookie": f"{COOKIE_NAME}=secret-jwt; app_sid=xyz",
                    "X-Forwarded-Host": "public.example.com",
                    "X-Forwarded-Proto": "https",
                    "X-Forwarded-For": "203.0.113.5",
                },
                data="hello-upstream",
            ) as resp:
                self.assertEqual(resp.status, 200)
                data = await resp.json()
                self.assertEqual(data["method"], "POST")
                self.assertEqual(data["path"], "/items/42")
                self.assertEqual(data["raw_path"], "/items/42?q=ok")
                self.assertEqual(data["body"], "hello-upstream")
                self.assertEqual(data["auth"], "Bearer upstream-token")
                self.assertEqual(data["cookie"], "app_sid=xyz")
                self.assertEqual(data["prefix"], prefix)
                self.assertEqual(data["fwd_host"], ["public.example.com"])
                self.assertEqual(data["fwd_proto"], ["https"])
                self.assertEqual(data["fwd_for"], ["203.0.113.5"])

            # Redirect Location and Set-Cookie Path are scoped under proxy prefix
            async with client.get(f"{self.base_url}/p/{entry_id}/redirect", allow_redirects=False) as resp:
                self.assertEqual(resp.status, 302)
                self.assertEqual(resp.headers["Location"], f"{prefix}/login")
                cookies = resp.headers.getall("Set-Cookie")
                self.assertEqual(len(cookies), 2)
                self.assertIn(f"Path={prefix}/", cookies[0])
                self.assertIn(f"Path={prefix}/app", cookies[1])

    async def test_websocket_proxy_and_close_on_stop(self) -> None:
        async with aiohttp.ClientSession() as client:
            async with client.post(
                f"{self.base_url}/api/proxies/start",
                headers=self.auth_headers,
                json={"port": self.upstream_port, "ttl": 600},
            ) as resp:
                proxy = await resp.json()

            entry_id = proxy["id"]
            ws_url = f"ws://127.0.0.1:{self.service.port}/alice/p/{entry_id}/ws"
            async with client.ws_connect(
                ws_url,
                headers={"Cookie": f"{COOKIE_NAME}=secret-jwt; ws_sid=1"},
            ) as ws:
                hello = await ws.receive_json()
                self.assertEqual(hello["path"], "/ws")
                self.assertEqual(hello["cookie"], "ws_sid=1")
                self.assertEqual(hello["prefix"], f"/alice/p/{entry_id}")

                await ws.send_str("ping")
                self.assertEqual(await ws.receive_str(), "echo:ping")

                await ws.send_bytes(b"raw")
                self.assertEqual(await ws.receive_bytes(), b"bin:raw")

                # Stopping the proxy closes the live WebSocket
                async with client.post(
                    f"{self.base_url}/api/proxies/{entry_id}/stop",
                    headers=self.auth_headers,
                ) as stop_resp:
                    self.assertEqual(stop_resp.status, 200)

                msg = await asyncio.wait_for(ws.receive(), timeout=2)
                self.assertIn(msg.type, {WSMsgType.CLOSE, WSMsgType.CLOSED, WSMsgType.CLOSING})


if __name__ == "__main__":
    unittest.main()
