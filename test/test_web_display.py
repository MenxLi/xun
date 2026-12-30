import base64
import shlex
import shutil
import subprocess
import threading
import time
import unittest
import zipfile
from contextlib import contextmanager
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import cast
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image
from starlette.websockets import WebSocketDisconnect

from xun.core.agent import Agent, T
from xun.core.agent_state import AgentState
from xun.core.tracing import SpanContext, SpanSnapshot
from xun.core.command import Command, CommandRegistry
from xun.core.config import AgentConfig, AutoCompactionConfig, ModelConfig, ProviderConfig
from xun.core.conversation import Conversation
from xun.core.display_abstract import (
    AgentDisplayMixin, AgentInfo, DisplayAbstract, UserCommandEvent, UserMessageEvent,
)
from xun.core.running_state import AgentRunningStateMixin, ChainedEvent
from xun.core.hooks import HookArgs, Hooks
from xun.displays import Residency, SimpleSession, WebDisplay, WebDisplayService
from xun.displays.web_serve import MAX_SERVE_SERVERS
from xun.displays.web_file import MAX_PREVIEW_DOCUMENT_SIZE
from xun.core.null_display import NullDisplay
from xun.core.types import CancelledError, ErrorInfo, Result
from xun.core.workspace import Workspace


class _Execution:
    def __init__(self, called: threading.Event, result: object = None) -> None:
        self.called = called
        self.result = result

    def execute(self) -> object:
        self.called.set()
        return self.result


class _Agent(AgentDisplayMixin, AgentRunningStateMixin):
    def __init__(self, workdir: Path, identifier: str = "agent-1", name: str = "Xun") -> None:
        self.identifier = identifier
        self.name = name
        self.workspace = Workspace(workdir=workdir)
        self._lifecycle = T.Init()  # test agents are bound in the initialized state
        self.command = CommandRegistry()
        self.conversation = Conversation()
        self.display: DisplayAbstract = NullDisplay()
        self.instruction_called = threading.Event()
        self.cancel_called = threading.Event()
        self._running = False
        self.cancel_event = ChainedEvent()
        self.span = SpanContext()
        self.hooks = Hooks()
        self.state = AgentState()
        self.instructions: list[str] = []
        self.images: list[list[str] | None] = []
        self.execution_result: object = None
        self.config = AgentConfig(
            auto_confirm=False,
            enable_extensions=False,
            load_project_instructions=False,
            auto_compact=AutoCompactionConfig(enabled=False, token_threshold=200_000),
            provider=ProviderConfig(openai_base_url="http://localhost", openai_api_key="test-key"),
            model=ModelConfig(name="test-model", capabilities={"vision"}),
        )

    def instruct(self, content: str, images: list[str] | None = None) -> _Execution:
        self.instructions.append(content)
        self.images.append(images)
        self.conversation.add_user_message(content, images)
        self.display_event(UserMessageEvent.from_inputs(content, images))
        return _Execution(self.instruction_called, self.execution_result)

    def execute(self) -> None:
        self.instruction_called.set()

    def cancel(self, *, force=False) -> bool:
        if not super().cancel(force=force):
            return False
        self.cancel_called.set()
        return True

    def execute_command(self, name: str, arguments: str | None = None) -> None:
        self.display_event(UserCommandEvent(name=name, arguments=arguments))
        command = self.command.get(name)
        if command is not None:
            command.invoke(cast("Agent[T.Init]", self), shlex.split(arguments or ""))


class WebDisplayTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tempdir = TemporaryDirectory()
        self.root = Path(self.tempdir.name)
        self.agent = _Agent(self.root)
        self.display = WebDisplay(expose_files=True)
        self.agent.display = self.display
        self.display.bind(cast("Agent[T.Alive]", self.agent))
        self.service = WebDisplayService(token="test-token").mount(SimpleSession("/", self.display))
        self.client = TestClient(self.service.app, base_url="http://testserver/session/")
        self.client.__enter__()
        self.client.headers["Authorization"] = "Bearer test-token"

    def tearDown(self) -> None:
        self.client.__exit__(None, None, None)
        self.service.stop()
        self.tempdir.cleanup()

    def test_lists_agents_commands_and_files(self) -> None:
        self.agent.command.register(Command(name="sample", description="Sample command.", handler=lambda _agent: None))
        (self.root / "folder").mkdir()
        (self.root / "note.md").write_text("# note", encoding="utf-8")

        agents = self.client.get("api/agents").json()
        commands = self.client.get("api/commands/agent-1").json()
        listing = self.client.get("api/files/agent-1").json()
        info = self.client.get("api/files/agent-1/info", params={"path": "note.md"}).json()

        self.assertEqual(agents[0]["identifier"], "agent-1")
        self.assertEqual(Path(agents[0]["workdir"]), self.root.resolve())
        self.assertEqual([command["name"] for command in commands], ["help", "sample"])
        self.assertEqual([entry["name"] for entry in listing["entries"]], ["folder", "note.md"])
        self.assertNotIn("size", listing["entries"][1])
        self.assertNotIn("media_type", listing["entries"][1])
        self.assertEqual(info["size"], 6)
        self.assertEqual(info["media_type"], "text/markdown")
        self.assertEqual(info["kind"], "file")
        self.assertTrue(info["is_text"])
        folder_info = self.client.get("api/files/agent-1/info", params={"path": "folder"}).json()
        self.assertFalse(folder_info["is_text"])

    def test_file_routes_are_opt_in(self) -> None:
        display = WebDisplay()
        display.bind(cast("Agent[T.Alive]", self.agent))
        service = WebDisplayService(token="test-token").mount(SimpleSession("/", display))

        with TestClient(service.app, headers={"Authorization": "Bearer test-token"}) as client:
            self.assertEqual(client.get("/session/api/config").json(), {
                "expose_files": False,
            })
            self.assertEqual(client.get("/session/api/files/agent-1").status_code, 404)
            self.assertEqual(client.post("/session/api/serve/agent-1/start", json={"path": ""}).status_code, 404)

        self.assertEqual(self.client.get("api/config").json(), {
            "expose_files": True,
        })

    def test_service_separates_chat_ui_from_session_apis(self) -> None:
        assets = self.root / "web"
        docs = self.root / "docs"
        assets.mkdir()
        docs.mkdir()
        (assets / "index.html").write_text("<main>Xun chat</main>", encoding="utf-8")
        (docs / "index.html").write_text("<main>Xun docs</main>", encoding="utf-8")
        service = WebDisplayService(token="test-token", assets_dir=assets, docs_dir=docs).mount(
            SimpleSession("/", WebDisplay())
        )

        with TestClient(service.app, headers={"Authorization": "Bearer test-token"}) as client:
            self.assertEqual(client.get("/", follow_redirects=False).headers["location"], "/chat/")
            self.assertIn("Xun chat", client.get("/chat/").text)
            self.assertEqual(client.get("/session/api/config").status_code, 200)
            self.assertEqual(client.get("/api/config").status_code, 404)

        with TestClient(service.app) as client:
            self.assertIn("Xun docs", client.get("/docs/").text)
            self.assertEqual(client.get("/chat/", follow_redirects=False).status_code, 303)

        with TestClient(service.app) as client:
            root = client.get("/?token=test-token", follow_redirects=False)
            self.assertEqual(root.headers["location"], "/chat/?token=test-token")
            bootstrap = client.get(
                "/chat/?session=%2F&token=test-token",
                follow_redirects=False,
            )
            self.assertEqual(bootstrap.status_code, 303)
            self.assertEqual(bootstrap.headers["location"], "/chat/?session=%2F")
            self.assertIn("Path=/", bootstrap.headers["set-cookie"])
            self.assertIn("Xun chat", client.get("/chat/").text)

    def test_upload_view_download_and_delete(self) -> None:
        response = self.client.post(
            "api/files/agent-1/upload",
            data={"path": ""},
            files=[("files", ("note.txt", b"hello web", "text/plain"))],
        )
        self.assertEqual(response.json(), {"uploaded": ["note.txt"]})

        preview = self.client.get("api/files/agent-1/content/note.txt")
        self.assertEqual(preview.text, "hello web")
        self.assertTrue(preview.headers["content-type"].startswith("text/plain"))
        self.assertEqual(preview.headers["x-content-type-options"], "nosniff")

        download = self.client.get(
            "api/files/agent-1/download",
            params={"path": "note.txt"},
        )
        self.assertEqual(download.content, b"hello web")

        deleted = self.client.post(
            "api/files/agent-1/delete",
            json={"path": "note.txt"},
        )
        self.assertEqual(deleted.json(), {"deleted": True})
        self.assertFalse((self.root / "note.txt").exists())

        target = self.root / "target.txt"
        target.write_text("keep", encoding="utf-8")
        link = self.root / "link.txt"
        link.symlink_to(target)
        self.client.post(
            "api/files/agent-1/delete",
            json={"path": "link.txt"},
        )
        self.assertFalse(link.exists())
        self.assertEqual(target.read_text(encoding="utf-8"), "keep")

    def test_create_directory_and_move_file(self) -> None:
        created = self.client.post(
            "api/files/agent-1/create-directory",
            json={"path": "notes"},
        )
        self.assertEqual(created.status_code, 200)
        self.assertEqual(created.json(), {"path": "notes"})
        self.assertTrue((self.root / "notes").is_dir())

        nested = self.client.post(
            "api/files/agent-1/create-directory",
            json={"path": ".agents/skills"},
        )
        self.assertEqual(nested.status_code, 200)
        self.assertEqual(nested.json(), {"path": ".agents/skills"})
        self.assertTrue((self.root / ".agents" / "skills").is_dir())

        source = self.root / "draft.txt"
        source.write_text("draft", encoding="utf-8")
        moved = self.client.post(
            "api/files/agent-1/move",
            json={"path": "draft.txt", "destination": "notes/final.txt"},
        )
        self.assertEqual(moved.status_code, 200)
        self.assertEqual(moved.json(), {"path": "notes/final.txt"})
        self.assertFalse(source.exists())
        self.assertEqual((self.root / "notes" / "final.txt").read_text(encoding="utf-8"), "draft")

        listing = self.client.get(
            "api/files/agent-1",
            params={"path": "notes"},
        ).json()
        self.assertEqual([entry["path"] for entry in listing["entries"]], ["notes/final.txt"])

    def test_file_mutations_reject_conflicts_and_invalid_moves(self) -> None:
        (self.root / "existing").mkdir()
        duplicate = self.client.post(
            "api/files/agent-1/create-directory",
            json={"path": "existing"},
        )
        self.assertEqual(duplicate.status_code, 409)

        (self.root / "occupied").write_text("file", encoding="utf-8")
        invalid_parent = self.client.post(
            "api/files/agent-1/create-directory",
            json={"path": "occupied/child"},
        )
        self.assertEqual(invalid_parent.status_code, 404)

        invalid = self.client.post(
            "api/files/agent-1/move",
            json={"path": "existing", "destination": "existing/child"},
        )
        self.assertEqual(invalid.status_code, 400)
        self.assertTrue((self.root / "existing").is_dir())

    def test_file_mutations_reject_symlinked_parent_escape(self) -> None:
        with TemporaryDirectory() as outside_dir:
            outside = Path(outside_dir)
            secret = outside / "secret.txt"
            secret.write_text("keep", encoding="utf-8")
            (self.root / "escape").symlink_to(outside, target_is_directory=True)
            source = self.root / "source.txt"
            source.write_text("keep", encoding="utf-8")

            moved = self.client.post(
                "api/files/agent-1/move",
                json={"path": "source.txt", "destination": "escape/moved.txt"},
            )
            created = self.client.post(
                "api/files/agent-1/create-directory",
                json={"path": "escape/new-folder/child"},
            )
            deleted = self.client.post(
                "api/files/agent-1/delete",
                json={"path": "escape/secret.txt"},
            )
            listing = self.client.get("api/files/agent-1").json()

            self.assertEqual(moved.status_code, 400)
            self.assertEqual(created.status_code, 400)
            self.assertEqual(deleted.status_code, 400)
            self.assertTrue(source.is_file())
            self.assertEqual(secret.read_text(encoding="utf-8"), "keep")
            self.assertNotIn("escape", [entry["name"] for entry in listing["entries"]])

    def test_write_text_saves_with_matching_base_and_keeps_mode(self) -> None:
        note = self.root / "note.txt"
        note.write_text("old", encoding="utf-8")
        note.chmod(0o640)

        saved = self.client.post(
            "api/files/agent-1/write",
            json={"path": "note.txt", "content": "新内容\n", "base_modified_at": note.stat().st_mtime},
        )

        self.assertEqual(saved.status_code, 200)
        self.assertEqual(saved.json()["path"], "note.txt")
        self.assertEqual(saved.json()["size"], note.stat().st_size)
        self.assertEqual(note.read_text(encoding="utf-8"), "新内容\n")
        self.assertEqual(note.stat().st_mode & 0o777, 0o640)
        self.assertEqual([entry.name for entry in self.root.iterdir()], ["note.txt"])

    def test_write_text_rejects_stale_base_and_writes_on_force(self) -> None:
        note = self.root / "note.txt"
        note.write_text("disk", encoding="utf-8")

        loaded = note.stat().st_mtime
        stale = self.client.post(
            "api/files/agent-1/write",
            json={"path": "note.txt", "content": "mine", "base_modified_at": loaded - 5},
        )

        self.assertEqual(stale.status_code, 409)
        self.assertEqual(stale.json()["detail"]["code"], "stale")
        self.assertEqual(stale.json()["detail"]["modified_at"], loaded)
        self.assertEqual(note.read_text(encoding="utf-8"), "disk")

        forced = self.client.post("api/files/agent-1/write", json={"path": "note.txt", "content": "mine"})

        self.assertEqual(forced.status_code, 200)
        self.assertEqual(note.read_text(encoding="utf-8"), "mine")

    def test_write_text_creates_absent_paths_and_respects_guards(self) -> None:
        (self.root / "docs").mkdir()
        (self.root / "taken.md").write_text("# taken", encoding="utf-8")
        (self.root / "pic.png").write_bytes(bytes.fromhex("89504e470d0a1a0a"))

        created = self.client.post(
            "api/files/agent-1/write",
            json={"path": "docs/new.md", "content": "# new\n", "base_modified_at": 0},
        )
        collision = self.client.post(
            "api/files/agent-1/write",
            json={"path": "taken.md", "content": "# mine", "base_modified_at": 0},
        )
        binary = self.client.post(
            "api/files/agent-1/write", json={"path": "pic.png", "content": "x", "base_modified_at": 0}
        )
        folder = self.client.post("api/files/agent-1/write", json={"path": "docs", "content": "x"})
        missing_parent = self.client.post(
            "api/files/agent-1/write", json={"path": "nowhere/file.txt", "content": "x", "base_modified_at": 0}
        )
        oversized = self.client.post(
            "api/files/agent-1/write",
            json={"path": "big.txt", "content": "x" * 1_000_001, "base_modified_at": 0},
        )

        self.assertEqual(created.status_code, 200)
        self.assertEqual((self.root / "docs/new.md").read_text(encoding="utf-8"), "# new\n")
        self.assertEqual((self.root / "docs/new.md").stat().st_mode & 0o777, 0o644)
        self.assertEqual(collision.status_code, 409)
        self.assertEqual(collision.json()["detail"]["code"], "exists")
        self.assertEqual((self.root / "taken.md").read_text(encoding="utf-8"), "# taken")
        self.assertEqual(binary.status_code, 415)
        self.assertEqual(folder.status_code, 400)
        self.assertEqual(missing_parent.status_code, 404)
        self.assertEqual(oversized.status_code, 413)
        self.assertFalse((self.root / "big.txt").exists())

    def test_write_text_does_not_follow_symlinks_out_of_the_workdir(self) -> None:
        with TemporaryDirectory() as outside_dir:
            secret = Path(outside_dir) / "secret.txt"
            secret.write_text("keep", encoding="utf-8")
            link = self.root / "link.txt"
            link.symlink_to(secret)

            saved = self.client.post(
                "api/files/agent-1/write", json={"path": "link.txt", "content": "mine", "base_modified_at": None}
            )

            self.assertEqual(saved.status_code, 200)
            self.assertEqual(secret.read_text(encoding="utf-8"), "keep")
            self.assertTrue(link.is_file())
            self.assertFalse(link.is_symlink())
            self.assertEqual(link.read_text(encoding="utf-8"), "mine")

    def test_content_preview_dispatches_on_media_type(self) -> None:
        png = bytes.fromhex("89504e470d0a1a0a")  # minimal bytes; content is streamed, not parsed
        pdf = b"%PDF-1.4\n%%EOF\n"
        (self.root / "pic.png").write_bytes(png)
        (self.root / "report.pdf").write_bytes(pdf)
        (self.root / "data.json").write_text('{"ok": true}', encoding="utf-8")
        (self.root / "blob.bin").write_bytes(b"\x00\x01\x02")
        (self.root / "Makefile").write_text("all:\n\techo hi\n", encoding="utf-8")

        media_types = {
            name: self.client.get("api/files/agent-1/info", params={"path": name}).json()["media_type"]
            for name in ("pic.png", "report.pdf", "data.json", "blob.bin", "Makefile")
        }
        self.assertEqual(media_types["pic.png"], "image/png")
        self.assertEqual(media_types["report.pdf"], "application/pdf")
        self.assertEqual(media_types["data.json"], "application/json")
        self.assertEqual(media_types["blob.bin"], "application/octet-stream")
        # extension-less files fall back to content sniffing
        self.assertEqual(media_types["Makefile"], "text/plain")

        # images stream inline with sandboxing headers
        image = self.client.get("api/files/agent-1/content/pic.png")
        self.assertEqual(image.status_code, 200)
        self.assertEqual(image.headers["content-type"], "image/png")
        self.assertEqual(image.content, png)
        self.assertEqual(image.headers["content-security-policy"], "default-src 'none'")

        pdf_preview = self.client.get("api/files/agent-1/content/report.pdf")
        self.assertEqual(pdf_preview.status_code, 200)
        self.assertEqual(pdf_preview.headers["content-type"], "application/pdf")
        self.assertEqual(pdf_preview.content, pdf)

        # html renders as a document: same-origin styles/images load, scripts stay banned
        (self.root / "page.html").write_text("<main>hi</main>", encoding="utf-8")
        html_preview = self.client.get("api/files/agent-1/content/page.html")
        self.assertEqual(html_preview.status_code, 200)
        self.assertEqual(html_preview.headers["content-type"], "text/html; charset=utf-8")
        self.assertIn("style-src 'self'", html_preview.headers["content-security-policy"])
        self.assertIn("script-src 'none'", html_preview.headers["content-security-policy"])

        # structured non-text/* formats still preview as text
        json_preview = self.client.get("api/files/agent-1/content/data.json")
        self.assertEqual(json_preview.status_code, 200)
        self.assertEqual(json_preview.text, '{"ok": true}')

        # unknown types are refused for preview but still downloadable
        refused = self.client.get("api/files/agent-1/content/blob.bin")
        self.assertEqual(refused.status_code, 415)
        download = self.client.get("api/files/agent-1/download", params={"path": "blob.bin"})
        self.assertEqual(download.status_code, 200)

        # audio/video stream inline with range support for player seeking
        (self.root / "clip.mp4").write_bytes(b"\x00\x01\x02" * 100)
        video = self.client.get("api/files/agent-1/content/clip.mp4")
        self.assertEqual(video.status_code, 200)
        self.assertEqual(video.headers["content-type"], "video/mp4")
        ranged = self.client.get("api/files/agent-1/content/clip.mp4", headers={"Range": "bytes=0-2"})
        self.assertEqual(ranged.status_code, 206)
        self.assertEqual(ranged.headers["content-range"], "bytes 0-2/300")

    def test_office_preview_serves_original_bytes_read_only(self) -> None:
        for extension, media_type in {
            "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            "pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
        }.items():
            with self.subTest(extension=extension):
                name = f"document.{extension}"
                payload = b"PK\x03\x04office bytes"
                (self.root / name).write_bytes(payload)
                info = self.client.get("api/files/agent-1/info", params={"path": name})
                self.assertEqual(info.json()["media_type"], media_type)
                self.assertFalse(info.json()["is_text"])
                response = self.client.get(f"api/files/agent-1/content/{name}")
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.content, payload)
                self.assertEqual(response.headers["content-type"], media_type)
                self.assertEqual(response.headers["x-content-type-options"], "nosniff")
                self.assertEqual(response.headers["content-security-policy"], "default-src 'none'")
                write = self.client.post("api/files/agent-1/write", json={"path": name, "content": "text"})
                self.assertEqual(write.status_code, 415)
                self.assertEqual((self.root / name).read_bytes(), payload)

    def test_office_preview_size_limit_and_legacy_files(self) -> None:
        for extension in ("docx", "xlsx", "pptx"):
            with self.subTest(extension=extension):
                name = f"large.{extension}"
                with (self.root / name).open("wb") as file:
                    file.truncate(MAX_PREVIEW_DOCUMENT_SIZE)
                accepted = self.client.get(
                    f"api/files/agent-1/content/{name}", headers={"Range": "bytes=0-0"}
                )
                self.assertEqual(accepted.status_code, 206)
                self.assertEqual(accepted.content, b"\x00")
                with (self.root / name).open("r+b") as file:
                    file.truncate(MAX_PREVIEW_DOCUMENT_SIZE + 1)
                response = self.client.get(f"api/files/agent-1/content/{name}")
                self.assertEqual(response.status_code, 413)
        for extension in ("doc", "xls", "ppt"):
            with self.subTest(extension=extension):
                name = f"old.{extension}"
                (self.root / name).write_bytes(b"legacy")
                response = self.client.get(f"api/files/agent-1/content/{name}")
                self.assertEqual(response.status_code, 415)

    def test_thumbnail_serves_webp_for_images_only(self) -> None:
        image = Image.new("RGB", (900, 600), "seagreen")
        buffer = BytesIO()
        image.save(buffer, "PNG")
        (self.root / "pic.png").write_bytes(buffer.getvalue())
        (self.root / "note.txt").write_text("not an image", encoding="utf-8")

        response = self.client.get("api/files/agent-1/thumb", params={"path": "pic.png"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["content-type"], "image/webp")
        self.assertEqual(response.headers["x-content-type-options"], "nosniff")
        self.assertIn("W/", response.headers["etag"])
        thumb = Image.open(BytesIO(response.content))
        self.assertEqual(thumb.format, "WEBP")
        self.assertLessEqual(max(thumb.size), 384)

        refused = self.client.get("api/files/agent-1/thumb", params={"path": "note.txt"})
        self.assertEqual(refused.status_code, 415)
        missing = self.client.get("api/files/agent-1/thumb", params={"path": "gone.png"})
        self.assertEqual(missing.status_code, 404)

    def test_download_folder_as_archive(self) -> None:
        folder = self.root / "assets" / "nested"
        folder.mkdir(parents=True)
        (self.root / "assets" / "readme.txt").write_text("top", encoding="utf-8")
        (folder / "deep.txt").write_text("deep", encoding="utf-8")
        (self.root / "assets" / "binary.bin").write_bytes(b"\x00\x01\x02")

        # folder archive: contains the folder name as root and all nested files
        response = self.client.get(
            "api/files/agent-1/archive",
            params={"path": "assets"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["content-type"], "application/zip")
        self.assertIn("attachment; filename=\"assets.zip\"", response.headers["content-disposition"])
        with zipfile.ZipFile(BytesIO(response.content)) as archive:
            self.assertEqual(sorted(archive.namelist()), ["assets/binary.bin", "assets/nested/deep.txt", "assets/readme.txt"])
            self.assertEqual(archive.read("assets/nested/deep.txt"), b"deep")

        # single file archive: zipped as "<name>.zip" containing the file itself
        response = self.client.get(
            "api/files/agent-1/archive",
            params={"path": "assets/readme.txt"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn("filename=\"readme.txt.zip\"", response.headers["content-disposition"])
        with zipfile.ZipFile(BytesIO(response.content)) as archive:
            self.assertEqual(archive.namelist(), ["readme.txt"])
            self.assertEqual(archive.read("readme.txt"), b"top")

        # missing path
        missing = self.client.get(
            "api/files/agent-1/archive",
            params={"path": "nope"},
        )
        self.assertEqual(missing.status_code, 404)

    def test_rejects_paths_outside_workdir(self) -> None:
        response = self.client.get("api/files/agent-1/content/%2E%2E/secret.txt")
        self.assertEqual(response.status_code, 400)

        missing = self.client.get("api/files/agent-1/content/missing.txt")
        self.assertEqual(missing.status_code, 404)

    def test_git_status_reports_nested_repositories(self) -> None:
        (self.root / "note.md").write_text("note", encoding="utf-8")
        subprocess.run(["git", "init", "-q"], cwd=self.root, check=True)
        subprocess.run(["git", "add", "."], cwd=self.root, check=True)
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "init"], cwd=self.root, check=True)
        subprocess.run(["git", "checkout", "-qb", "feature"], cwd=self.root, check=True)
        subprocess.run(["git", "init", "-q", "sub"], cwd=self.root, check=True)
        (self.root / "note.md").write_text("changed", encoding="utf-8")
        (self.root / "new.txt").write_text("new", encoding="utf-8")
        (self.root / "sub" / "inner.md").write_text("inner", encoding="utf-8")

        status = self.client.get("api/git/agent-1/status", params={"path": ""}).json()
        self.assertEqual(status["branch"], "feature")
        # porcelain collapses the nested repo into the untracked "sub" dir
        self.assertEqual(status["entries"], {"new.txt": "??", "note.md": " M", "sub": "??"})

        nested = self.client.get("api/git/agent-1/status", params={"path": "sub"}).json()
        self.assertEqual(nested["entries"], {"sub/inner.md": "??"})

        self.assertEqual(self.client.get("api/git/agent-1/status", params={"path": "../etc"}).status_code, 400)
        missing = self.client.get("api/git/agent-1/status", params={"path": "nope"})
        self.assertEqual(missing.status_code, 200)
        self.assertEqual(missing.json(), {"branch": None, "entries": {}})

    def test_serve_directory_as_temporary_website(self) -> None:
        site = self.root / "site"
        (site / "assets").mkdir(parents=True)
        (site / "index.html").write_text("<main>served</main>", encoding="utf-8")
        (site / "assets" / "app.css").write_text("body {}", encoding="utf-8")

        started = self.client.post("api/serve/agent-1/start", json={"path": "site"})
        self.assertEqual(started.status_code, 200)
        server = started.json()
        self.assertEqual(server["path"], "site")
        self.assertGreater(server["expires_at"], time.time())

        # the url is display-relative; resolve it against the session mount
        home = self.client.get(server["url"].lstrip("/"))
        self.assertEqual(home.status_code, 200)
        self.assertIn("served", home.text)
        asset = self.client.get(server["url"].lstrip("/") + "assets/app.css")
        self.assertEqual(asset.status_code, 200)
        self.assertTrue(asset.headers["content-type"].startswith("text/css"))

        # capability url: no token needed, so copied links open anywhere
        anonymous = self.client.get(server["url"].lstrip("/"), headers={"Authorization": ""})
        self.assertEqual(anonymous.status_code, 200)
        self.assertIn("served", anonymous.text)
        # the serve api itself still requires the token
        self.assertEqual(self.client.get("api/serve/agent-1", headers={"Authorization": ""}).status_code, 401)
        # an unknown key has no mount and simply does not exist
        self.assertEqual(self.client.get("srv/not-a-real-key/index.html", headers={"Authorization": ""}).status_code, 404)
        # the api underneath the serve prefix stays protected
        self.assertEqual(self.client.get("srv/api/serve/agent-1", headers={"Authorization": ""}).status_code, 404)

        listed = self.client.get("api/serve/agent-1").json()["servers"]
        self.assertEqual([entry["key"] for entry in listed], [server["key"]])

        stopped = self.client.post(f"api/serve/agent-1/{server['key']}/stop")
        self.assertEqual(stopped.json(), {"stopped": True})
        self.assertEqual(self.client.get(server["url"].lstrip("/")).status_code, 404)
        self.assertEqual(self.client.get("api/serve/agent-1").json()["servers"], [])
        self.assertEqual(self.client.post(f"api/serve/agent-1/{server['key']}/stop").status_code, 404)

    def test_serve_stops_when_directory_removed(self) -> None:
        site = self.root / "site"
        site.mkdir()
        (site / "index.html").write_text("<main>served</main>", encoding="utf-8")
        server = self.client.post("api/serve/agent-1/start", json={"path": "site"}).json()
        self.assertEqual(self.client.get(server["url"].lstrip("/")).status_code, 200)

        # removing the directory outside the serve API retires the server
        shutil.rmtree(site)
        self.assertEqual(self.client.get("api/serve/agent-1").json()["servers"], [])
        self.assertEqual(self.client.get(server["url"].lstrip("/")).status_code, 404)

    def test_serve_rejects_bad_paths_and_too_many_servers(self) -> None:
        (self.root / "site").mkdir()
        (self.root / "file.txt").write_text("x", encoding="utf-8")
        self.assertEqual(self.client.post("api/serve/agent-1/start", json={"path": "nope"}).status_code, 404)
        self.assertEqual(self.client.post("api/serve/agent-1/start", json={"path": "file.txt"}).status_code, 404)
        self.assertEqual(self.client.post("api/serve/agent-1/start", json={"path": "../etc"}).status_code, 400)

        keys = [self.client.post("api/serve/agent-1/start", json={"path": "site"}).json()["key"] for _ in range(MAX_SERVE_SERVERS)]
        self.assertEqual(self.client.post("api/serve/agent-1/start", json={"path": "site"}).status_code, 429)
        for key in keys:
            self.assertTrue(self.client.post(f"api/serve/agent-1/{key}/stop").json()["stopped"])

    def test_serve_workspace_root(self) -> None:
        (self.root / "index.html").write_text("<main>root site</main>", encoding="utf-8")
        (self.root / "sub").mkdir()
        (self.root / "sub" / "app.css").write_text("body {}", encoding="utf-8")

        started = self.client.post("api/serve/agent-1/start", json={"path": ""})
        self.assertEqual(started.status_code, 200)
        server = started.json()
        self.assertEqual(server["path"], "")

        home = self.client.get(server["url"].lstrip("/"))
        self.assertEqual(home.status_code, 200)
        self.assertIn("root site", home.text)
        asset = self.client.get(server["url"].lstrip("/") + "sub/app.css")
        self.assertEqual(asset.status_code, 200)

        self.assertEqual(
            [entry["key"] for entry in self.client.get("api/serve/agent-1").json()["servers"]],
            [server["key"]],
        )
        self.assertTrue(self.client.post(f"api/serve/agent-1/{server['key']}/stop").json()["stopped"])

    def test_websocket_dispatches_messages_and_commands_to_selected_agent(self) -> None:
        second_root = self.root / "second"
        second_root.mkdir()
        second_agent = _Agent(second_root, "agent-2", "Research")
        second_agent.display = self.display
        self.display.bind(cast("Agent[T.Alive]", second_agent))
        command_called = threading.Event()
        second_agent.command.register(Command(name="sample", description="Sample command.", handler=lambda _agent, _args: command_called.set()))

        with self.client.websocket_connect("/session/ws", headers={"Authorization": "Bearer test-token"}) as websocket:
            def receive_accepted(client_id: str) -> dict:
                while True:
                    payload = websocket.receive_json()
                    if payload.get("type") == "accepted" and payload.get("client_id") == client_id:
                        return payload

            websocket.send_json({"type": "message", "client_id": "message-1", "agent_id": "agent-2", "content": "hello"})
            self.assertEqual(receive_accepted("message-1"), {"type": "accepted", "client_id": "message-1"})
            websocket.send_json({"type": "message", "client_id": "message-1", "agent_id": "agent-2", "content": "hello"})
            self.assertEqual(receive_accepted("message-1"), {"type": "accepted", "client_id": "message-1"})
            websocket.send_json({"type": "command", "client_id": "command-1", "agent_id": "agent-2", "name": "sample", "arguments": "value"})
            self.assertEqual(receive_accepted("command-1"), {"type": "accepted", "client_id": "command-1"})

        self.assertTrue(second_agent.instruction_called.wait(1))
        self.assertTrue(command_called.wait(1))
        self.assertEqual(second_agent.instructions, ["hello"])
        self.assertEqual(self.agent.instructions, [])
        names = [event.name for event in self.display.events()]
        self.assertIn("UserMessageEvent", names)
        self.assertIn("UserCommandEvent", names)

    def test_message_execution_result_error_is_displayed(self) -> None:
        self.agent.execution_result = Result.Err(ErrorInfo(
            error="compact failed",
            details="RuntimeError('compact failed')",
        ))

        with self.client.websocket_connect("/session/ws", headers={"Authorization": "Bearer test-token"}) as websocket:
            websocket.send_json({"type": "message", "agent_id": "agent-1", "content": "hello"})

        self.assertTrue(self.agent.instruction_called.wait(1))
        self.assertTrue(self._wait_until(lambda: any(
            event.name == "ErrorEvent" and "compact failed" in event.payload.message
            for event in self.display.events()
        )))

    def test_websocket_dispatches_cancel_immediately(self) -> None:
        self.agent._running = True  # a running agent receives cancellation
        with self.client.websocket_connect("/session/ws", headers={"Authorization": "Bearer test-token"}) as websocket:
            websocket.send_json({"type": "cancel", "agent_id": "agent-1"})

        self.assertTrue(self.agent.cancel_called.wait(1))

    def test_idle_cancel_is_ignored(self) -> None:
        # an idle agent's cancel() must be a no-op: it cannot poison the next execution
        with self.client.websocket_connect("/session/ws", headers={"Authorization": "Bearer test-token"}) as websocket:
            websocket.send_json({"type": "cancel", "agent_id": "agent-1"})

        self.assertFalse(self.agent.cancel_called.wait(0.3))

    def test_steering_buffers_while_running_and_flushes_on_step(self) -> None:
        self.agent._running = True
        posted = self.client.post("api/steering/agent-1", json={"content": " turn left"})
        key = posted.json()["key"]
        self.assertIsNotNone(key)
        self.assertEqual(self.agent.instructions, [])  # buffered, not delivered yet

        listed = self.client.get("api/steering/agent-1").json()
        self.assertEqual([item["key"] for item in listed], [key])
        self.assertEqual(listed[0]["content"], "turn left")

        updated = self.client.put(f"api/steering/agent-1/{key}", json={"content": "turn right"})
        self.assertEqual(updated.json(), {"updated": True})

        after_args = HookArgs.AfterExecutionStepArgs(agent=cast("Agent[T.Init]", self.agent), should_continue=False)
        self.agent.hooks.after_execution_step.invoke(after_args)

        self.assertEqual(self.agent.instructions, ["turn right"])
        self.assertTrue(after_args.should_continue)  # the loop must keep running to answer the steering
        self.assertEqual(self.client.get("api/steering/agent-1").json(), [])
        self.assertEqual(
            self.client.put(f"api/steering/agent-1/{key}", json={"content": "stale"}).status_code, 409)
        self.assertEqual(
            self.client.delete(f"api/steering/agent-1/{key}").status_code, 409)

    def test_steering_removal_drops_the_buffered_instruction(self) -> None:
        self.agent._running = True
        key = self.client.post("api/steering/agent-1", json={"content": "ignore me"}).json()["key"]

        self.assertEqual(self.client.delete(f"api/steering/agent-1/{key}").json(), {"removed": True})
        self.assertEqual(self.client.get("api/steering/agent-1").json(), [])

        after_args = HookArgs.AfterExecutionStepArgs(agent=cast("Agent[T.Init]", self.agent), should_continue=False)
        self.agent.hooks.after_execution_step.invoke(after_args)
        self.assertEqual(self.agent.instructions, [])
        self.assertFalse(after_args.should_continue)  # an empty flush must not extend the loop

    def test_idle_steering_is_delivered_as_a_normal_message(self) -> None:
        posted = self.client.post("api/steering/agent-1", json={"content": "hello"})

        self.assertIsNone(posted.json()["key"])
        self.assertTrue(self.agent.instruction_called.wait(1))
        self.assertEqual(self.agent.instructions, ["hello"])

    def test_steering_rejects_empty_content(self) -> None:
        self.agent._running = True
        self.assertEqual(self.client.post("api/steering/agent-1", json={"content": "  "}).status_code, 422)

    def _wait_until(self, predicate, timeout: float = 1.0) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if predicate():
                return True
            time.sleep(0.02)
        return False

    def test_command_execution_is_tracked_and_cancellable(self) -> None:
        def slow_command(agent: "Agent[T.Init]", _args: list[str]) -> None:
            test_agent = cast("_Agent", agent)
            if not test_agent.cancel_called.wait(2):
                raise RuntimeError("cancel was never delivered")
            raise CancelledError()

        self.agent.command.register(Command(name="slow", description="Blocks until cancelled.", handler=slow_command))

        with self.client.websocket_connect("/session/ws", headers={"Authorization": "Bearer test-token"}) as websocket:
            def receive_event(name: str) -> None:
                while websocket.receive_json().get("name") != name:
                    pass

            websocket.send_json({"type": "command", "agent_id": "agent-1", "name": "slow"})
            receive_event("AgentRunningStartEvent")
            self.assertTrue(self._wait_until(lambda: "agent-1" in self.client.get("api/running").json()))
            websocket.send_json({"type": "cancel", "agent_id": "agent-1"})
            self.assertTrue(self.agent.cancel_called.wait(1))
            receive_event("AgentRunningEndEvent")

        self.assertTrue(self._wait_until(lambda: "agent-1" not in self.client.get("api/running").json()))
        names = [event.name for event in self.display.events()]
        self.assertIn("AgentRunningStartEvent", names)
        self.assertIn("AgentRunningEndEvent", names)

    def test_pending_prompts_are_restored_and_resolved_per_agent(self) -> None:
        second_agent = _Agent(self.root, "agent-2", "Research")
        results: dict[str, str] = {}

        def wait_for_choice(agent: _Agent) -> None:
            results[agent.identifier] = self.display.get_choice(
                DisplayAbstract.ChoiceRequest(
                    agent_info=AgentInfo.from_agent(agent),
                    prompt=f"Choose for {agent.name}", choices=["One", "Two"],
                )
            )

        waiting = [threading.Thread(target=wait_for_choice, args=(agent,)) for agent in (self.agent, second_agent)]
        for thread in waiting:
            thread.start()

        prompts = self.client.get("api/prompts").json()
        self.assertEqual({prompt["agent_id"] for prompt in prompts}, {"agent-1", "agent-2"})
        for prompt in prompts:
            response = self.client.post(
                f"api/prompts/{prompt['id']}/resolve",
                json={"type": "choice", "prompt_id": prompt["id"], "value": prompt["agent_id"]},
            )
            self.assertEqual(response.json(), {"resolved": True})
            duplicate = self.client.post(
                f"api/prompts/{prompt['id']}/resolve",
                json={"type": "choice", "prompt_id": prompt["id"], "value": "duplicate"},
            )
            self.assertEqual(duplicate.status_code, 409)

        for thread in waiting:
            thread.join(1)
        self.assertEqual(results, {"agent-1": "agent-1", "agent-2": "agent-2"})
        self.assertEqual(self.client.get("api/prompts").json(), [])

    def test_authentication_base_path_and_capabilities(self) -> None:
        display = WebDisplay()
        display.bind(cast("Agent[T.Alive]", self.agent))
        service = WebDisplayService(token="fixed-token").mount(SimpleSession("/agents/research", display))
        with TestClient(service.app) as client:
            self.assertEqual(client.get("/session/agents/research/api/agents").status_code, 401)
            page = client.get("/chat/?session=/agents/research", follow_redirects=False)
            self.assertEqual(page.status_code, 303)
            self.assertEqual(page.headers["location"], "/login?next=%2Fchat%2F%3Fsession%3D%2Fagents%2Fresearch")
            self.assertEqual(client.get("/outside", follow_redirects=False).status_code, 401)
            with self.assertRaises(WebSocketDisconnect):
                with client.websocket_connect("/session/agents/research/ws"):
                    pass

            login_page = client.get(page.headers["location"])
            self.assertEqual(login_page.status_code, 200)
            invalid = client.post(
                "/login",
                data={"token": "wrong-token", "next": "/chat/?session=/agents/research"},
            )
            self.assertEqual(invalid.status_code, 401)
            self.assertIn("Invalid access token", invalid.text)

            authenticated = client.post(
                "/login",
                data={"token": " fixed-token\n", "next": "/chat/?session=/agents/research"},
                follow_redirects=False,
            )
            self.assertEqual(authenticated.status_code, 303)
            self.assertEqual(authenticated.headers["location"], "/chat/?session=/agents/research")
            self.assertIn("Path=/", authenticated.headers["set-cookie"])
            self.assertEqual(client.get("/session/agents/research/api/agents").status_code, 200)

            bearer = client.get(
                "/session/agents/research/api/capabilities/agent-1",
                headers={"Authorization": "Bearer fixed-token"},
            )
            self.assertEqual(bearer.json(), {"model": "test-model", "capabilities": ["vision"]})

            client.cookies.clear()
            bootstrap = client.get(
                "/chat/?session=/agents/research&token=fixed-token",
                follow_redirects=False,
            )
            self.assertEqual(bootstrap.status_code, 303)
            self.assertEqual(bootstrap.headers["location"], "/chat/?session=%2Fagents%2Fresearch")
            self.assertIn("Path=/", bootstrap.headers["set-cookie"])
            self.assertEqual(client.get("/session/agents/research/api/agents").status_code, 200)
            with client.websocket_connect("/session/agents/research/ws"):
                pass

            logout = client.post("/logout", follow_redirects=False)
            self.assertEqual(logout.status_code, 303)
            self.assertEqual(logout.headers["location"], "/login")
            self.assertIn("xun_web_token=", logout.headers["set-cookie"])
            self.assertEqual(client.get("/session/agents/research/api/agents").status_code, 401)

        generated = WebDisplay()
        generated_service = WebDisplayService().mount(SimpleSession("/", generated))
        self.assertTrue(generated_service.token)
        self.assertIn("&token=", generated_service.access_url())

    def test_service_base_path_composes_with_outer_mount(self) -> None:
        docs = self.root / "docs"
        docs.mkdir()
        (docs / "index.html").write_text("<main>Xun docs</main>", encoding="utf-8")
        service = WebDisplayService(token="fixed-token", base_path="/alpha", docs_dir=docs).mount(
            SimpleSession("/", WebDisplay())
        )
        parent = FastAPI()
        parent.mount("/outer", service.app)

        with TestClient(parent) as client:
            root = client.get("/outer/alpha", follow_redirects=False)
            self.assertEqual(root.headers["location"], "/outer/alpha/chat/")
            docs_redirect = client.get("/outer/alpha/docs", follow_redirects=False)
            self.assertEqual(docs_redirect.headers["location"], "/outer/alpha/docs/")
            self.assertIn("Xun docs", client.get(docs_redirect.headers["location"]).text)
            page = client.get("/outer/alpha/chat/?session=/", follow_redirects=False)
            self.assertEqual(page.status_code, 303)
            self.assertEqual(
                page.headers["location"],
                "/outer/alpha/login?next=%2Falpha%2Fchat%2F%3Fsession%3D%2F",
            )
            login = client.post(
                "/outer/alpha/login",
                data={"token": "fixed-token", "next": "/alpha/chat/?session=/"},
                follow_redirects=False,
            )
            self.assertEqual(login.headers["location"], "/outer/alpha/chat/?session=/")
            self.assertIn("Path=/outer/alpha/", login.headers["set-cookie"])
            self.assertEqual(client.get("/outer/alpha/session/api/config").status_code, 200)
            self.assertEqual(client.get("/outer/alpha/api/sessions").status_code, 200)

        self.assertIn("/alpha/chat/?session=%2F", service.access_url())

    def test_auth_cookie_jwt_expiry_rotation_and_sliding_refresh(self) -> None:
        from xun.displays.web_auth import (
            COOKIE_REFRESH_WINDOW_SECONDS,
            COOKIE_TTL_SECONDS,
            _cookie_signing_key,
            _verify_cookie_jwt,
        )

        display = WebDisplay()
        display.bind(cast("Agent[T.Alive]", self.agent))
        service = WebDisplayService(token="fixed-token").mount(SimpleSession("/", display))
        t0 = 1_700_000_000.0

        with TestClient(service.app) as client:
            with patch("xun.displays.web_auth.time.time", return_value=t0):
                https_login = client.post(
                    "/login",
                    data={"token": "fixed-token", "next": "/chat/"},
                    headers={"X-Forwarded-Proto": "https"},
                    follow_redirects=False,
                )
            self.assertEqual(https_login.status_code, 303)
            self.assertIn("Secure", https_login.headers["set-cookie"])
            client.cookies.clear()

            with patch("xun.displays.web_auth.time.time", return_value=t0):
                login = client.post(
                    "/login",
                    data={"token": "fixed-token", "next": "/chat/"},
                    follow_redirects=False,
                )
            set_cookie = login.headers["set-cookie"]
            self.assertEqual(login.status_code, 303)
            self.assertIn(f"Max-Age={COOKIE_TTL_SECONDS}", set_cookie)
            self.assertNotIn("Secure", set_cookie)
            initial_jwt = client.cookies.get("xun_web_token")
            assert initial_jwt is not None
            self.assertNotEqual(initial_jwt, "fixed-token")
            self.assertEqual(len(initial_jwt.split(".")), 3)

            # Raw token and malformed non-ASCII cookies must be rejected cleanly
            with TestClient(service.app) as raw_client:
                raw_client.cookies.set("xun_web_token", "fixed-token")
                self.assertEqual(raw_client.get("/api/sessions").status_code, 401)
            self.assertIsNone(
                _verify_cookie_jwt(
                    "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.\xe9.\xe9",
                    _cookie_signing_key("fixed-token"),
                    now=t0,
                )
            )

            # Well before refresh window: no Set-Cookie re-issued
            with patch("xun.displays.web_auth.time.time", return_value=t0 + 60):
                fresh = client.get("/api/sessions")
            self.assertEqual(fresh.status_code, 200)
            self.assertNotIn("set-cookie", fresh.headers)

            # Inside refresh window (less than half TTL remaining): response refreshes cookie
            near_expiry = t0 + COOKIE_TTL_SECONDS - COOKIE_REFRESH_WINDOW_SECONDS + 10
            with patch("xun.displays.web_auth.time.time", return_value=near_expiry):
                refreshed = client.get("/api/sessions")
            self.assertEqual(refreshed.status_code, 200)
            self.assertIn("xun_web_token=", refreshed.headers.get("set-cookie", ""))
            self.assertIn(f"Max-Age={COOKIE_TTL_SECONDS}", refreshed.headers["set-cookie"])
            renewed_jwt = client.cookies.get("xun_web_token")
            self.assertNotEqual(renewed_jwt, initial_jwt)

            # Logout near expiry must clear cookie without refreshing it
            with patch("xun.displays.web_auth.time.time", return_value=near_expiry):
                client.cookies.set("xun_web_token", initial_jwt)
                logout = client.post("/logout", follow_redirects=False)
            self.assertEqual(logout.status_code, 303)
            self.assertEqual(len(logout.headers.get_list("set-cookie")), 1)
            self.assertIn("Max-Age=0", logout.headers["set-cookie"])

            # Expired JWT is rejected
            with patch("xun.displays.web_auth.time.time", return_value=t0 + COOKIE_TTL_SECONDS + 1):
                client.cookies.set("xun_web_token", initial_jwt)
                self.assertEqual(client.get("/api/sessions").status_code, 401)

        # Rotating the service token invalidates previously issued JWTs immediately
        rotated_service = WebDisplayService(token="rotated-token").mount(SimpleSession("/", display))
        with TestClient(rotated_service.app) as rotated_client:
            with patch("xun.displays.web_auth.time.time", return_value=t0 + 60):
                rotated_client.cookies.set("xun_web_token", initial_jwt)
                self.assertEqual(rotated_client.get("/api/sessions").status_code, 401)

    def test_image_message_dispatches_data_url(self) -> None:
        output = BytesIO()
        Image.new("RGB", (2, 2), "blue").save(output, format="PNG")
        image_url = f"data:image/png;base64,{base64.b64encode(output.getvalue()).decode('ascii')}"

        with self.client.websocket_connect("/session/ws", headers={"Authorization": "Bearer test-token"}) as websocket:
            websocket.send_json({
                "type": "message",
                "agent_id": "agent-1",
                "content": "inspect",
                "images": [{"kind": "base64", "value": image_url}],
            })

        self.assertTrue(self.agent.instruction_called.wait(1))
        self.assertEqual(self.agent.instructions, ["inspect"])
        self.assertEqual(self.agent.images, [[image_url]])
        event = next(event for event in reversed(self.display.events()) if event.name == "UserMessageEvent")
        self.assertEqual(event.name, "UserMessageEvent")
        self.assertEqual(event.payload.model_dump(), {
            "content": "inspect",
            "images": [{"kind": "base64", "value": image_url}],
        })

    def test_server_can_stop_and_restart(self) -> None:
        service = WebDisplayService(port=0).mount(SimpleSession("/", WebDisplay()))
        self.addCleanup(service.stop)
        service.start()
        first_port = service.port
        self.assertTrue(service._thread and service._thread.is_alive())
        service.stop()
        self.assertEqual(service.list_sessions(), [])  # stop owns and closes every mount
        service.mount(SimpleSession("/", WebDisplay()))
        service.start()
        self.assertGreater(first_port, 0)
        self.assertTrue(service._thread and service._thread.is_alive())

    def test_service_multiplexes_isolated_displays(self) -> None:
        coding_agent = _Agent(self.root, "coding-agent", "Coding")
        coding_display = WebDisplay()
        coding_agent.display = coding_display
        coding_display.bind(cast("Agent[T.Alive]", coding_agent))
        second_root = self.root / "second"
        second_root.mkdir()
        second_agent = _Agent(second_root, "agent-2", "Research")
        second_display = WebDisplay()
        second_agent.display = second_display
        second_display.bind(cast("Agent[T.Alive]", second_agent))
        service = WebDisplayService(token="service-token")
        service.mount(SimpleSession("/coding", coding_display))
        service.mount(SimpleSession("/research", second_display))

        with TestClient(service.app) as client:
            client.get("/chat/?token=service-token", follow_redirects=False)
            coding = client.get("/session/coding/api/agents")
            research = client.get("/session/research/api/agents")
            with client.websocket_connect("/session/research/ws"):
                pass

        self.assertEqual([agent["identifier"] for agent in coding.json()], ["coding-agent"])
        self.assertEqual([agent["identifier"] for agent in research.json()], ["agent-2"])

    def test_service_rejects_overlapping_mounts(self) -> None:
        service = WebDisplayService().mount(SimpleSession("/team", WebDisplay()))

        with self.assertRaisesRegex(ValueError, "cannot overlap"):
            service.mount(SimpleSession("/team/research", WebDisplay()))

    def test_service_manages_dynamic_sessions_and_reports_status(self) -> None:
        events: list[tuple[str, str]] = []
        fork_calls: list[tuple[str, str | None]] = []
        main_agent = _Agent(self.root, "main-agent", "Main")
        main_display = WebDisplay()
        main_agent.display = main_display
        main_display.bind(cast("Agent[T.Alive]", main_agent))

        class NewSession:
            def __init__(self) -> None:
                self.mount_path = "/sessions/new"
                self.display = WebDisplay()
                self.name = "new"

            def display_or_wake(self):
                return self.display

            def display_or_none(self):
                return self.display

            def offload(self):
                pass

            def rename(self, name):
                self.name = name

            def fork(self, name=None):
                fork_calls.append((self.mount_path, name))
                forked = NewSession()
                forked.mount_path = "/sessions/forked"
                forked.name = name or f"{self.name} (fork)"
                return forked

            def close(self) -> None:
                events.append((self.mount_path, "close"))

            def destroy(self) -> None:
                events.append((self.mount_path, "destroy"))

        main = NewSession()
        main.mount_path = "/sessions/main"
        main.display = main_display
        main.name = "Main session"
        service = WebDisplayService(token="service-token", session_factory=NewSession, can_fork=True)
        service.mount(main)

        with TestClient(service.app, headers={"Authorization": "Bearer service-token"}) as client:
            listing = client.get("/api/sessions").json()
            self.assertTrue(listing["can_manage"])
            self.assertTrue(listing["can_fork"])
            self.assertEqual(listing["sessions"], [{
                "path": "/sessions/main",
                "name": "Main session",
                "status": "idle",
            }])

            main_agent._running = True
            self.assertEqual(client.get("/api/sessions/sessions/main").json()["status"], "running")
            waiting_prompt = main_display._pending.set("main-agent", {"prompt": "Continue?", "choices": ["Yes"]}, SpanSnapshot().model_dump())
            self.assertEqual(client.get("/api/sessions/sessions/main").json()["status"], "waiting")

            created = client.post("/api/sessions/create", json={"name": "Research"})
            self.assertEqual(created.status_code, 201)
            self.assertEqual(created.json(), {
                "path": "/sessions/new",
                "name": "Research",
                "status": "idle",
            })
            config = client.get("/session/sessions/new/api/config")
            self.assertEqual(config.status_code, 200)
            self.assertEqual(config.json(), {"expose_files": False})

            renamed = client.post(
                "/api/sessions/rename",
                json={"path": "/sessions/new", "name": "  Investigation  "},
            )
            self.assertEqual(renamed.status_code, 200)
            self.assertEqual(renamed.json()["name"], "Investigation")
            self.assertEqual(client.get("/api/sessions").json()["sessions"][0]["name"], "Investigation")  # newest first
            reordered = client.post("/api/sessions/reorder", json={"paths": ["/sessions/main", "/sessions/new"]})
            self.assertEqual([s["path"] for s in reordered.json()], ["/sessions/main", "/sessions/new"])
            self.assertEqual(
                client.post(
                    "/api/sessions/rename",
                    json={"path": "/sessions/new", "name": "   "},
                ).status_code,
                422,
            )

            deleted = client.post("/api/sessions/remove", json={"path": "/sessions/new"})
            self.assertEqual(deleted.json(), {"removed": True})
            self.assertEqual(client.get("/session/sessions/new/api/config").status_code, 404)
            recreated = client.post("/api/sessions/create", json={"name": "Research again"})
            self.assertEqual(recreated.status_code, 201)
            self.assertEqual(client.post("/api/sessions/remove", json={"path": "/sessions/new"}).status_code, 200)

            main_agent._running = False
            main_display._pending.discard(waiting_prompt)
            forked = client.post("/api/sessions/fork", json={"path": "/sessions/main"})
            self.assertEqual(forked.status_code, 201)
            self.assertEqual(forked.json(), {"path": "/sessions/forked", "name": "Main session (fork)", "status": "idle"})
            self.assertEqual(fork_calls, [("/sessions/main", None)])
            self.assertEqual(client.get("/session/sessions/forked/api/config").status_code, 200)
            self.assertEqual(client.post("/api/sessions/fork", json={"path": "/nope"}).status_code, 404)
            main_agent._running = True
            self.assertEqual(client.post("/api/sessions/fork", json={"path": "/sessions/main"}).status_code, 409)
            main_agent._running = False
            self.assertEqual(client.post("/api/sessions/remove", json={"path": "/sessions/forked"}).status_code, 200)

            last = client.post("/api/sessions/remove", json={"path": "/sessions/main"})
            self.assertEqual(last.status_code, 409)

        self.assertEqual(events, [
            ("/sessions/new", "destroy"),
            ("/sessions/new", "destroy"),
            ("/sessions/forked", "destroy"),
            ("/sessions/main", "close"),  # the service closes every mount it served
        ])

    def test_service_closes_managed_session_contexts_on_shutdown(self) -> None:
        events: list[str] = []

        class ManagedSession:
            def __init__(self) -> None:
                self.mount_path = "/managed"
                self.display = WebDisplay()
                self.name = "managed"

            def display_or_wake(self):
                return self.display

            def display_or_none(self):
                return self.display

            def offload(self):
                pass

            def rename(self, name):
                self.name = name

            def fork(self, name=None):
                raise ValueError("managed sessions cannot be forked")

            def close(self) -> None:
                events.append("close")

            def destroy(self) -> None:
                events.append("destroy")

        service = WebDisplayService(token="service-token", session_factory=ManagedSession)
        service.mount(SimpleSession("/main", WebDisplay()))
        with TestClient(service.app, headers={"Authorization": "Bearer service-token"}) as client:
            self.assertEqual(client.post("/api/sessions/create", json={}).status_code, 201)
            self.assertEqual(events, [])

        self.assertEqual(events, ["close"])  # shutdown closes, never destroys
        self.assertEqual(service.list_sessions(), [])  # ... and unmounts everything it served

    def test_service_creates_managed_session_alongside_root_display(self) -> None:
        service = WebDisplayService(
            token="service-token", session_factory=lambda: SimpleSession("/sessions/new", WebDisplay())
        )
        service.mount(SimpleSession("/", WebDisplay()))

        with TestClient(service.app, headers={"Authorization": "Bearer service-token"}) as client:
            created = client.post("/api/sessions/create", json={"name": "New session"})

            self.assertEqual(created.status_code, 201)
            self.assertEqual(client.get("/session/sessions/new/api/config").status_code, 200)

    def test_service_adapts_legacy_context_manager_factory(self) -> None:
        exits: list[str] = []

        @contextmanager
        def new_session():
            try:
                yield "/legacy", WebDisplay()
            finally:
                exits.append("exit")

        service = WebDisplayService(token="service-token", session_factory=new_session)
        service.mount(SimpleSession("/main", WebDisplay()))
        with TestClient(service.app, headers={"Authorization": "Bearer service-token"}) as client:
            created = client.post("/api/sessions/create", json={})
            self.assertEqual(created.json()["path"], "/legacy")
            self.assertEqual(client.post("/api/sessions/remove", json={"path": "/legacy"}).status_code, 200)
            self.assertEqual(exits, ["exit"])  # remove exits the context manager

        self.assertEqual(exits, ["exit"])  # shutdown re-exits nothing already unmounted

    def test_service_rejects_forking_an_unforkable_session(self) -> None:
        service = WebDisplayService(token="service-token", can_fork=True)
        service.mount(SimpleSession("/", WebDisplay()))

        with TestClient(service.app, headers={"Authorization": "Bearer service-token"}) as client:
            response = client.post("/api/sessions/fork", json={"path": "/"})
            self.assertEqual(response.status_code, 409)
            self.assertIn("forked", response.json()["detail"])

    def test_service_offloads_idle_sessions_beyond_the_residency_cap(self) -> None:
        from xun.session import DurableSession

        def bare_factory(events, stores=[]):
            return WebDisplay(event_store=events), []

        with TemporaryDirectory() as home:
            sessions = [DurableSession.new(f"s{i}", home_dir=Path(home), factory=bare_factory) for i in range(3)]
            service = WebDisplayService(token="service-token", residency=Residency(max_awake=2, idle_timeout=float("inf")))
            for session in sessions:
                service.mount(session)
            awake = lambda: [s.display_or_none() is not None for s in sessions]  # noqa: E731
            try:
                with TestClient(service.app, headers={"Authorization": "Bearer service-token"}) as client:
                    for i in range(3):
                        self.assertEqual(client.get(f"/session/s{i}/api/config").status_code, 200)
                    self.assertEqual(awake(), [True, True, True])

                    listed = client.get("/api/sessions").json()["sessions"]  # the sweep runs here
                    self.assertEqual([s["status"] for s in listed], ["idle", "idle", "asleep"])  # newest first; listing never wakes
                    self.assertEqual(awake(), [False, True, True])  # least recently served sleeps

                    self.assertEqual(client.get("/session/s0/api/config").status_code, 200)
                    self.assertEqual(awake(), [True, True, True])  # a request wakes s0
                    client.get("/api/sessions")  # s0 just served: s1 is now the oldest
                    self.assertEqual(awake(), [True, False, True])
            finally:
                for session in sessions:
                    session.destroy()

    def test_service_offloads_sessions_idle_past_the_timeout(self) -> None:
        from xun.session import DurableSession

        def bare_factory(events, stores=[]):
            return WebDisplay(event_store=events), []

        with TemporaryDirectory() as home:
            sessions = [DurableSession.new(f"s{i}", home_dir=Path(home), factory=bare_factory) for i in range(2)]
            service = WebDisplayService(
                token="service-token",
                residency=Residency(max_awake=16, idle_timeout=0.05),
            )
            for session in sessions:
                service.mount(session)
            awake = lambda: [s.display_or_none() is not None for s in sessions]  # noqa: E731
            try:
                with TestClient(service.app, headers={"Authorization": "Bearer service-token"}) as client:
                    self.assertEqual(client.get("/session/s0/api/config").status_code, 200)
                    self.assertEqual(awake(), [True, False])  # far below the cap
                    time.sleep(0.1)  # s0 goes stale
                    client.get("/api/sessions")  # the sweep runs here
                    self.assertEqual(awake(), [False, False])  # timeout evicts within the cap
            finally:
                for session in sessions:
                    session.destroy()

    def test_session_management_is_disabled_without_manager(self) -> None:
        response = self.client.post("http://testserver/api/sessions/create", json={"name": "New session"})
        renamed = self.client.post(
            "http://testserver/api/sessions/rename",
            json={"path": "/", "name": "Renamed"},
        )
        forked = self.client.post("http://testserver/api/sessions/fork", json={"path": "/"})
        reordered = self.client.post("http://testserver/api/sessions/reorder", json={"paths": ["/"]})

        self.assertEqual(response.status_code, 405)
        self.assertEqual(renamed.status_code, 405)
        self.assertEqual(forked.status_code, 405)
        self.assertEqual(reordered.status_code, 405)
        self.assertFalse(self.client.get("http://testserver/api/sessions").json()["can_manage"])
        self.assertFalse(self.client.get("http://testserver/api/sessions").json()["can_fork"])


if __name__ == "__main__":
    unittest.main()
