from __future__ import annotations

import os
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING

from fastapi import APIRouter

from .web_file import MAX_PREVIEW_TEXT_SIZE, resolve_path

if TYPE_CHECKING:
    from ..core.agent import Agent


def _run_git(cwd: Path, *args: str) -> bytes | None:
    try:
        proc = subprocess.run(["git", *args], cwd=cwd, capture_output=True, timeout=3)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return proc.stdout if proc.returncode == 0 else None


def _git_show(repo_root: Path, spec: str) -> str | None:
    raw = _run_git(repo_root, "show", spec)
    if raw is None or len(raw) > MAX_PREVIEW_TEXT_SIZE:
        return None
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return None


def _git_repo_root(cwd: Path) -> Path | None:
    raw = _run_git(cwd, "rev-parse", "--show-toplevel")
    return Path(raw.decode("utf-8", errors="replace").strip()).resolve() if raw else None


def _git_base(target: Path, fallback_cwd: Path) -> dict[str, object]:
    repo_root = _git_repo_root(target.parent if target.parent.is_dir() else fallback_cwd)
    if repo_root is None:
        return {"tracked": False, "head": None, "index": None}
    try:
        rel = target.resolve().relative_to(repo_root).as_posix()
    except ValueError:
        return {"tracked": False, "head": None, "index": None}
    index = _git_show(repo_root, f":{rel}")
    head = _git_show(repo_root, f"HEAD:{rel}")
    return {"tracked": index is not None or head is not None, "head": head, "index": index}


def _parse_branch_header(header: str, repo_root: Path) -> str | None:
    if header.startswith("HEAD "):
        short = _run_git(repo_root, "rev-parse", "--short", "HEAD")
        return short.decode("utf-8", errors="replace").strip() if short else "HEAD"
    if header.startswith("No commits yet on "):
        return header.removeprefix("No commits yet on ").strip() or None
    return header.split("...", 1)[0].strip() or None


def _git_status(base: Path, cwd: Path) -> dict[str, object]:
    repo_root = _git_repo_root(cwd)
    if not repo_root:
        return {"branch": None, "entries": {}}
    raw = _run_git(repo_root, "status", "--porcelain", "-b", "-uall", "--ignored=matching", "-z")
    if not raw:
        return {"branch": None, "entries": {}}
    branch: str | None = None
    result: dict[str, str] = {}
    tokens = raw.decode("utf-8", errors="replace").split("\0")
    i = 0
    while i < len(tokens):
        token = tokens[i]
        i += 1
        if token.startswith("## "):
            branch = _parse_branch_header(token[3:], repo_root)
            continue
        if len(token) < 4:
            continue
        code, raw_path = token[:2], token[3:]
        if code[0] in ("R", "C"):
            i += 1  # skip original path emitted by -z for renames/copies
        try:
            rel = Path(os.path.normpath(repo_root / raw_path)).relative_to(base).as_posix()
        except ValueError:
            continue
        result[rel] = code
    return {"branch": branch, "entries": result}


def build_git_router(agent_getter: Callable[[str], "Agent[Agent.T.Any]"]) -> APIRouter:
    """Create the git status / diff-base router for agent workspaces."""
    router = APIRouter()

    @router.get("/api/git/{agent_id}/base")
    def git_base(agent_id: str, path: str) -> dict:
        agent = agent_getter(agent_id)
        target = resolve_path(agent, path)
        return _git_base(target, agent.workspace.workdir.expanduser().resolve())

    @router.get("/api/git/{agent_id}/status")
    def git_status(agent_id: str, path: str = "") -> dict[str, object]:
        agent = agent_getter(agent_id)
        workdir = agent.workspace.workdir.expanduser().resolve()
        if not path:
            return _git_status(workdir, workdir)
        target = resolve_path(agent, path)
        if not target.is_dir():
            return {"branch": None, "entries": {}}
        return _git_status(workdir, target)

    return router
