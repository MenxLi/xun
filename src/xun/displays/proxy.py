"""Shared HTTP/WebSocket reverse-proxy header and path helpers."""

from __future__ import annotations

import re
from typing import Iterable

HOP_BY_HOP_HEADERS = frozenset({
    "connection",
    "keep-alive",
    "proxy-authenticate",
    "proxy-authorization",
    "te",
    "trailer",
    "transfer-encoding",
    "upgrade",
})

WEBSOCKET_HEADERS = frozenset({
    "sec-websocket-accept",
    "sec-websocket-extensions",
    "sec-websocket-key",
    "sec-websocket-protocol",
    "sec-websocket-version",
})

_COOKIE_PATH_RE = re.compile(r"(;\s*path\s*=\s*)([^;]*)", re.IGNORECASE)


def _strip_cookies(cookie_header: str, names: set[str]) -> str:
    kept = []
    for part in cookie_header.split(";"):
        stripped = part.strip()
        if not stripped:
            continue
        name = stripped.split("=", 1)[0].strip()
        if name not in names:
            kept.append(stripped)
    return "; ".join(kept)


def _connection_tokens(headers: Iterable[tuple[str, str]]) -> set[str]:
    tokens: set[str] = set()
    for key, value in headers:
        if key.lower() == "connection":
            tokens.update(part.strip().lower() for part in value.split(",") if part.strip())
    return tokens


def filter_request_headers(
    headers: Iterable[tuple[str, str]],
    *,
    host: str,
    scheme: str,
    remote: str | None = None,
    prefix: str | None = None,
    websocket: bool = False,
    strip_cookies: Iterable[str] = (),
) -> list[tuple[str, str]]:
    """Strip hop-by-hop headers (and optional auth cookies) and add X-Forwarded-* headers."""
    header_list = list(headers)
    blocked = set(HOP_BY_HOP_HEADERS) | _connection_tokens(header_list) | {"host"}
    if websocket:
        blocked |= WEBSOCKET_HEADERS
    cookie_names = set(strip_cookies)

    result: list[tuple[str, str]] = []
    has_fwd_host = False
    has_fwd_proto = False
    fwd_for: list[str] = []
    for key, value in header_list:
        lower = key.lower()
        if lower in blocked:
            continue
        if lower == "x-forwarded-host":
            has_fwd_host = True
        elif lower == "x-forwarded-proto":
            has_fwd_proto = True
        elif lower == "x-forwarded-for":
            fwd_for.append(value)
            continue
        elif lower == "x-forwarded-prefix" and prefix:
            continue
        elif lower == "cookie" and cookie_names:
            filtered = _strip_cookies(value, cookie_names)
            if filtered:
                result.append((key, filtered))
            continue
        result.append((key, value))

    if host and not has_fwd_host:
        result.append(("X-Forwarded-Host", host))
    if scheme and not has_fwd_proto:
        result.append(("X-Forwarded-Proto", scheme))
    if remote:
        last = fwd_for[-1].rsplit(",", 1)[-1].strip() if fwd_for else ""
        if last != remote:
            fwd_for.append(remote)
    if fwd_for:
        result.append(("X-Forwarded-For", ", ".join(fwd_for)))
    if prefix:
        result.append(("X-Forwarded-Prefix", prefix))
    return result


def rewrite_location(location: str, prefix: str) -> str:
    """Prefix root-relative redirect targets so they stay under the proxy mount."""
    if not prefix or not location.startswith("/") or location.startswith("//"):
        return location
    if location == prefix or location.startswith(f"{prefix}/"):
        return location
    return f"{prefix}{location}"


def rewrite_set_cookie(header: str, prefix: str) -> str:
    """Scope root-relative Set-Cookie Path attributes under the proxy prefix."""
    if not prefix:
        return header

    def _replace(match: re.Match[str]) -> str:
        lead, raw_path = match.group(1), match.group(2).strip()
        if not raw_path.startswith("/"):
            return match.group(0)
        if raw_path == prefix or raw_path.startswith(f"{prefix}/"):
            return match.group(0)
        return f"{lead}{prefix}{raw_path}"

    return _COOKIE_PATH_RE.sub(_replace, header)


def filter_response_headers(
    headers: Iterable[tuple[str, str]],
    *,
    prefix: str | None = None,
) -> list[tuple[str, str]]:
    """Strip hop-by-hop response headers and optionally rewrite Location / Set-Cookie paths."""
    header_list = list(headers)
    blocked = set(HOP_BY_HOP_HEADERS) | _connection_tokens(header_list)
    result: list[tuple[str, str]] = []
    for key, value in header_list:
        lower = key.lower()
        if lower in blocked:
            continue
        if prefix:
            if lower == "location":
                value = rewrite_location(value, prefix)
            elif lower == "set-cookie":
                value = rewrite_set_cookie(value, prefix)
        result.append((key, value))
    return result
