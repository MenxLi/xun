from __future__ import annotations

import hashlib
import secrets
import shlex
import shutil
import socket
import subprocess
import sys
import tarfile
import threading
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from tempfile import SpooledTemporaryFile, TemporaryDirectory
from typing import Protocol, cast

import docker
from docker.client import DockerClient
from docker.errors import APIError, NotFound
from docker.models.containers import Container as DockerContainer
from rich.console import Console

from ..core.config import HOME_COPY_INCLUDE
from ..core.util import resolve_environment
from .users import User

_console = Console(stderr=True)


class _AttachStream(Protocol):
    def read(self, size: int) -> bytes: ...
    def close(self) -> None: ...


def copy_directory(source: str, container: DockerContainer, target: str, include: set[str] | None = None) -> None:
    with SpooledTemporaryFile() as archive:
        with tarfile.open(fileobj=archive, mode="w", dereference=True) as tar:
            for child in Path(source).iterdir():
                if include is not None and child.name not in include:
                    continue
                tar.add(child, arcname=child.name)
        archive.seek(0)
        container.put_archive(target, archive)


def sync_home(source: Path | None, target: Path) -> None:
    """Replace the supervisor-managed files of a mounted user home.
    Everything outside `HOME_COPY_INCLUDE` is user-owned and outlives every container."""
    target.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".sync-", dir=target) as tmp:
        staging = Path(tmp)
        if source is not None and source.is_dir():
            ignore = shutil.ignore_patterns("__pycache__", "*.pyc")
            for child in source.iterdir():
                if child.name not in HOME_COPY_INCLUDE:
                    continue
                if child.is_dir():
                    shutil.copytree(child, staging / child.name, ignore=ignore)  # copies through symlinks: the host extensions/ may be one
                else:
                    shutil.copy2(child, staging / child.name)
        for name in HOME_COPY_INCLUDE:
            managed = target / name
            staged = staging / name
            if staged.is_file():
                if managed.is_dir() and not managed.is_symlink():
                    shutil.rmtree(managed)
                staged.replace(managed)
            else:
                if managed.is_symlink() or managed.is_file():
                    managed.unlink(missing_ok=True)
                elif managed.is_dir():
                    shutil.rmtree(managed)
                if staged.exists():
                    staged.rename(managed)


def start_attached(container: DockerContainer, *, interactive: bool) -> None:
    if interactive:
        container_id = container.id
        if not isinstance(container_id, str):
            raise RuntimeError("Docker SDK returned a container without an ID")
        try:
            subprocess.run(["docker", "start", "-ai", container_id], check=True)
        except FileNotFoundError:
            raise RuntimeError("docker CLI not found on PATH") from None
        return

    stream = cast(_AttachStream, container.attach_socket(params={
        "stdin": False,
        "stdout": True,
        "stderr": True,
        "stream": True,
        "logs": True,
    }))
    try:
        container.start()
        while chunk := stream.read(8192):
            sys.stdout.buffer.write(chunk)
            sys.stdout.buffer.flush()
    finally:
        stream.close()


@dataclass(frozen=True)
class ManagedContainer:
    id: str
    port: int
    token: str
    generation: int = 0
    """The user generation this container was created for; used to detect `xunx upgrade`."""
    paused: bool = False


class ContainerManager(Protocol):
    def start(self, user: User) -> ManagedContainer: ...
    def adopt(self, user: User) -> ManagedContainer | None: ...
    def stop(self, container: ManagedContainer) -> None: ...
    def is_running(self, container: ManagedContainer) -> bool: ...
    def pause(self, container: ManagedContainer) -> None: ...
    def resume(self, container: ManagedContainer) -> None: ...
    def prune(self, keep_ids: set[str]) -> None: ...
    def close(self) -> None: ...


def container_name(instance: str, username: str) -> str:
    return f"xunx-{instance[:8]}-{username}"


class DockerManager:
    def __init__(
        self,
        *,
        image: str,
        port_range: range,
        instance: str,
        excluded_ports: set[int] | None = None,
        env_patterns: list[str] | None = None,
        env_set: dict[str, str] | None = None,
        copy_home_from: Path | str | None = None,
        homes_dir: Path | None = None,  # per-user homes mounted in the container as /xun; None keeps data in its layer
        client: DockerClient | None = None,
    ) -> None:
        self.image = image
        self.port_range = port_range
        self.instance = instance
        self.used_ports = set(excluded_ports or ())
        self.env_patterns = list(env_patterns or ())
        self.env_set = dict(env_set or {})
        self.copy_home_from = Path(copy_home_from) if copy_home_from else None
        self.homes_dir = homes_dir
        self.client = client or docker.from_env()

    @property
    def label(self) -> str:
        return f"xunx.instance={self.instance}"

    def container_name(self, user: User) -> str:
        return container_name(self.instance, user.name)

    def _port_available(self, port: int) -> bool:
        if port in self.used_ports:
            return False
        with socket.socket() as probe:
            try:
                probe.bind(("127.0.0.1", port))
            except OSError:
                return False
        return True

    def _allocate_port(self) -> int:
        available = [port for port in self.port_range if self._port_available(port)]
        if not available:
            raise RuntimeError("no available ports in the configured range")
        port = secrets.choice(available)
        self.used_ports.add(port)
        return port

    def _stream_logs(self, container: DockerContainer, name: str) -> None:
        def forward() -> None:
            buffer = b""
            try:
                for chunk in container.logs(follow=True, stream=True):
                    buffer += chunk
                    while b"\n" in buffer:
                        line, buffer = buffer.split(b"\n", 1)
                        _console.print(f"[cyan]{name}[/cyan] [dim]|[/dim] {line.decode(errors='replace')}")
            except Exception:
                pass
            finally:
                if buffer:
                    _console.print(f"[cyan]{name}[/cyan] [dim]|[/dim] {buffer.decode(errors='replace')}")

        threading.Thread(target=forward, daemon=True).start()

    def start(self, user: User) -> ManagedContainer:
        port = self._allocate_port()
        name = self.container_name(user)
        container: DockerContainer | None = None
        container_env = resolve_environment(self.env_patterns, self.env_set, exclude={"XUN_HOME", "_XUN_USERNAME"})
        container_env["_XUN_USERNAME"] = user.name
        home = self.homes_dir / user.name if self.homes_dir is not None else None
        try:
            if home is not None:
                sync_home(self.copy_home_from, home)
            container = self.client.containers.create(
                image=self.image,
                command=[
                    "xuns", "", "--host", "0.0.0.0", "--port", str(port),
                    f"--token={user.token}", "--base-path", user.base_path,
                ],
                name=name,
                ports={f"{port}/tcp": ("127.0.0.1", port)},
                volumes={str(home): {"bind": "/xun", "mode": "rw"}} if home is not None else None,
                environment=container_env,
                labels={
                    "xunx.managed": "true",
                    "xunx.instance": self.instance,
                    "xunx.gen": str(user.generation),
                    "xunx.token": user.token,
                },
            )
            container.start()
            if user.paused:
                container.pause()
            self._stream_logs(container, name)
            if not isinstance(container.id, str):
                raise RuntimeError("Docker SDK returned a container without an ID")
            return ManagedContainer(
                id=container.id,
                port=port,
                token=user.token,
                generation=user.generation,
                paused=user.paused,
            )
        except BaseException:
            self.used_ports.discard(port)
            if container is not None:
                with suppress(NotFound):
                    container.remove(force=True)
            raise

    def adopt(self, user: User) -> ManagedContainer | None:
        """Take over a still-running container left behind by a previous supervisor run."""
        try:
            container = self.client.containers.get(self.container_name(user))
        except NotFound:
            return None
        attrs = container.attrs
        status = attrs.get("State", {}).get("Status")
        if status not in {"running", "paused"}:
            with suppress(NotFound):
                container.remove(force=True)
            return None
        port = _published_port(attrs)
        container_id = attrs.get("Id")
        if port is None or not isinstance(container_id, str):
            return None
        # the token recorded here is the one the container was created with,
        # so a rotated token (user re-added while the supervisor was down)
        # shows up as a mismatch for reconcile to recreate against
        labels = (attrs.get("Config") or {}).get("Labels") or {}
        generation = int(labels.get("xunx.gen", 0))
        self.used_ports.add(port)
        return ManagedContainer(
            id=container_id,
            port=port,
            token=labels.get("xunx.token", ""),
            generation=generation,
            paused=status == "paused",
        )

    def stop(self, container: ManagedContainer) -> None:
        with suppress(NotFound):
            target = self.client.containers.get(container.id)
            if not container.paused:
                with suppress(APIError):
                    target.stop(timeout=5)
            target.remove(force=True)
        self.used_ports.discard(container.port)

    def is_running(self, container: ManagedContainer) -> bool:
        try:
            target = self.client.containers.get(container.id)
            target.reload()
            return target.status in {"running", "paused"}
        except NotFound:
            return False

    def pause(self, container: ManagedContainer) -> None:
        self.client.containers.get(container.id).pause()

    def resume(self, container: ManagedContainer) -> None:
        self.client.containers.get(container.id).unpause()

    def prune(self, keep_ids: set[str]) -> None:
        """Remove managed containers of this instance that were not adopted."""
        for container in self.client.containers.list(
            all=True,
            filters={"label": self.label},
            sparse=True,
            ignore_removed=True,
        ):
            if container.id in keep_ids:
                continue
            with suppress(NotFound):
                container.remove(force=True)

    def close(self) -> None:
        self.client.close()


def _published_port(attrs: dict) -> int | None:
    for binding in (attrs.get("NetworkSettings", {}).get("Ports") or {}).values():
        if binding:
            return int(binding[0]["HostPort"])
    return None


def instance_id(path: Path) -> str:
    return hashlib.sha256(str(path.resolve()).encode()).hexdigest()[:16]


def _docker(*args: str) -> str:
    """Run the docker CLI; stdout trimmed, stderr raises."""
    try:
        result = subprocess.run(["docker", *args], capture_output=True, text=True)
    except FileNotFoundError:
        raise RuntimeError("docker CLI not found on PATH") from None
    if result.returncode != 0:
        raise RuntimeError((result.stderr or result.stdout).strip() or "docker failed")
    return result.stdout.strip()


def start_shell(instance: str, username: str, exec_cmd: str = "bash", cwd: str | None = None) -> int:
    """Interactive exec in the container's default workdir (or `cwd`); returns its exit code."""
    name = container_name(instance, username)
    try:
        status = _docker("inspect", "-f", "{{.State.Status}}", name)
    except RuntimeError as error:
        raise RuntimeError(f"no container {name}; is `xunx serve` running?") from error
    if status != "running":
        # a paused container would hang `exec`, so it must be refused explicitly
        hint = "; run `xunx resume` first" if status == "paused" else ""
        raise RuntimeError(f"{name} is {status}{hint}")
    argv = ["docker", "exec", "-it"]
    if cwd is not None:
        argv += ["--workdir", cwd]
    return subprocess.call([*argv, name, *shlex.split(exec_cmd)])