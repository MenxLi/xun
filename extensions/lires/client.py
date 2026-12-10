"""Sync client for a Lires server: credentials, core API and misc-file endpoints."""
from __future__ import annotations

import aiohttp
import asyncio
import hashlib
import json
import os
from collections.abc import Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Coroutine, Literal, TypeVar

from lires.api.server import Connector, ServerConn  # type: ignore[import-untyped]

T = TypeVar("T")

SearchBy = Literal["title", "author", "year", "note", "publication", "uuid", "feature"]
SortBy = Literal["title", "year", "time_import", "time_modify", "last_read"]

TEXT_EXTS = {".txt", ".md", ".csv", ".tsv", ".json", ".tex", ".bib", ".yaml", ".yml"}


def token_of(username: str, password: str) -> str:
    # inlined instead of lires.user.encrypt, whose package import drags in undeclared deps
    return hashlib.sha256((username + hashlib.sha256(password.encode()).hexdigest()).encode()).hexdigest()


@dataclass
class Account:
    endpoint: str
    username: str
    token: str
    verify_ssl: bool = True


def env_verify_ssl() -> bool:
    return os.environ.get("LIRES_VERIFY_SSL", "").strip().lower() not in ("false", "0", "no")


def load_account(data_dir: Path) -> Account | None:
    """Saved login first, then Lires environment variables."""
    config_file = data_dir / "config.json"
    if config_file.exists():
        try:
            data = json.loads(config_file.read_text())
            if data.get("endpoint") and data.get("token"):
                return Account(data["endpoint"], data.get("username", ""), data["token"],
                               bool(data.get("verify_ssl", True)))
        except (json.JSONDecodeError, OSError):
            pass

    endpoint = os.environ.get("LIRES_ENDPOINT", "")
    token = os.environ.get("LIRES_KEY", "")
    username = os.environ.get("LIRES_USERNAME", "")
    if not token and (password := os.environ.get("LIRES_PASSWORD", "")):
        token = token_of(username, password)
    if endpoint and token:
        return Account(endpoint.rstrip("/"), username, token, env_verify_ssl())
    return None


def save_account(data_dir: Path, account: Account) -> None:
    data_dir.mkdir(parents=True, exist_ok=True)
    config_file = data_dir / "config.json"
    config_file.write_text(json.dumps(
        {"endpoint": account.endpoint, "username": account.username, "token": account.token,
         "verify_ssl": account.verify_ssl}, indent=1))
    os.chmod(config_file, 0o600)


def run_sync(coro: Coroutine[Any, Any, T]) -> T:
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)
    with ThreadPoolExecutor(1) as pool:
        return pool.submit(asyncio.run, coro).result()


def brief(summary: dict[str, Any]) -> dict[str, Any]:
    return {k: summary.get(k) for k in
            ("uuid", "title", "authors", "year", "publication", "tags", "has_file", "file_type", "url",
             "note_linecount", "has_abstract")}


class Lires:
    """Thin synchronous facade; every call is one HTTP round trip."""

    def __init__(self, account: Account):
        self._endpoint = account.endpoint
        self._token = account.token
        self._verify_ssl = account.verify_ssl
        self._core = ServerConn(account.endpoint, account.token, verify_ssl=account.verify_ssl)
        self._raw = Connector(account.endpoint, account.token, verify_ssl=account.verify_ssl)

    async def _get_bytes(self, path: str, params: dict[str, str]) -> bytes:
        headers = {"Authorization": f"Bearer {self._token}"}
        async with aiohttp.ClientSession() as session:
            async with session.get(self._endpoint + path, params=params, headers=headers,
                                   ssl=self._verify_ssl) as res:
                self._raw.ensure_res(res)
                return await res.read()

    def authorize(self) -> Mapping[str, Any]:
        return run_sync(self._core.authorize())

    def tags(self) -> list[str]:
        return run_sync(self._core.get_all_tags())

    def search(self, tags: list[str], search_by: SearchBy, query: str,
               sort_by: SortBy, max_results: int) -> Mapping[str, Any]:
        return run_sync(self._core.query(
            tags=tags, search_by=search_by, search_content=query,
            max_results=max_results, sort_by=sort_by))

    def summaries(self, uuids: list[str]) -> list[dict[str, Any]]:
        return [s.json() for s in run_sync(self._core.get_datapoint_summaries(uuids))]

    def summary(self, uuid: str) -> dict[str, Any]:
        return run_sync(self._core.get_datapoint_summary(uuid)).json()

    def note(self, uuid: str) -> str:
        return run_sync(self._core.get_datapoint_note(uuid))

    def set_note(self, uuid: str, content: str) -> None:
        run_sync(self._core.set_datapoint_note(uuid, content))

    def abstract(self, uuid: str) -> str:
        return run_sync(self._core.get_datapoint_abstract(uuid))

    def set_abstract(self, uuid: str, content: str) -> None:
        run_sync(self._core.set_datapoint_abstract(uuid, content))

    def set_entry(self, uuid: str | None, bibtex: str | None,
                  tags: list[str] | None, url: str | None) -> dict[str, Any]:
        return run_sync(self._core.set_datapoint(uuid, bibtex=bibtex, tags=tags, url=url)).json()

    def delete_entry(self, uuid: str) -> None:
        run_sync(self._core.delete_datapoint(uuid))

    def upload_document(self, uuid: str, file_path: str, replace: bool = False) -> dict[str, Any]:
        path = Path(file_path).expanduser()
        if not path.is_file():
            raise ValueError(f"File not found: {path}")
        if replace:
            run_sync(self._core.delete_document(uuid))
        return run_sync(self._core.upload_document(uuid, str(path))).json()

    def delete_document(self, uuid: str) -> dict[str, Any]:
        return run_sync(self._core.delete_document(uuid)).json()

    def document_bytes(self, uuid: str) -> bytes:
        return run_sync(self._get_bytes(f"/doc/{uuid}", {}))

    def misc_list(self, uuid: str) -> list[str]:
        return run_sync(self._raw.get(f"/api/misc-list/{uuid}"))

    def misc_read(self, uuid: str, fname: str) -> str:
        if not fname.lower().endswith(tuple(TEXT_EXTS)):
            raise ValueError(f"'{fname}' is not a text file; only text-like misc files can be read")
        return run_sync(self._raw.get(f"/misc/{uuid}", {"fname": fname}, return_type="text"))

    def misc_bytes(self, uuid: str, fname: str) -> bytes:
        return run_sync(self._get_bytes(f"/misc/{uuid}", {"fname": fname}))

    def misc_upload(self, uuid: str, file_path: str) -> str:
        path = Path(file_path).expanduser()
        if not path.is_file():
            raise ValueError(f"File not found: {path}")
        result = run_sync(self._raw.put(f"/misc/{uuid}", path.read_bytes(), path.name))
        return result["file_name"]

    def misc_delete(self, uuid: str, fname: str) -> None:
        run_sync(self._raw.delete(f"/misc/{uuid}", {"fname": fname}, return_type="text"))


def connect(data_dir: Path) -> Lires:
    account = load_account(data_dir)
    if account is None:
        raise ValueError("Not logged in to Lires. Run /lires-login <endpoint> <username> <password> first.")
    return Lires(account)