import os
import unittest
import sys
import uuid
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import cast
from unittest.mock import Mock, patch

from xun import AgentState, ConclusiveToolResult, NullDisplay
from xun.displays import SimpleSession
from xun.entrypoint import main_container, main_serve, setup_agent, web_session, _new_session
from xun.session import DurableSession
from xun.tools.framework_ui import (
    expose_ui_tools,
    framework_respond_with_artifacts,
    framework_respond_with_ui,
)


class _Workspace:
    def __init__(self, workdir: Path) -> None:
        self.workdir = workdir

    def to_json(self) -> dict:
        return {"workdir": str(self.workdir), "tempdir": None}


class _Agent:
    def __init__(self, workdir: Path | None, display: object = None) -> None:
        self.name = "fake"
        self.workspace = _Workspace(workdir if workdir is not None else Path.cwd())
        self.command = Mock()
        self.conversation = Mock()
        self.state = AgentState()
        self.display = display if display is not None else NullDisplay()
        self.finalized = False
        self.identifier = uuid.uuid4().hex
        self.hooks = Mock()

    def finalize(self) -> None:
        self.finalized = True
        self.display.unbind(self)

    def initialize(self) -> "_Agent":
        self.display.bind(self)  # the session's roster is the display's binds
        return self


class _Service:
    instances: list["_Service"] = []

    def __init__(self, **kwargs) -> None:
        self.kwargs = kwargs
        self.mounts = []
        self.started = False
        self.stopped = False
        self.__class__.instances.append(self)

    def mount(self, session):
        self.mounts.append(session)
        return self

    def start(self, *, blocking=False):
        self.started = blocking
        self.mounts[-1].display_or_wake() if self.mounts else None  # served: materializes, as a request would

    def stop(self):
        self.stopped = True


class WebSessionTest(unittest.TestCase):
    def setUp(self) -> None:
        _Service.instances.clear()
        self.agents: list[_Agent] = []
        self.home = TemporaryDirectory()
        patcher = patch.dict(os.environ, {"XUN_HOME": self.home.name})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self.home.cleanup)

    def setup_agent(self, **kwargs):
        workdir = kwargs.get("workdir")
        self.agents.append(_Agent(Path(workdir) if workdir is not None else None, kwargs.get("display")))
        return self.agents[-1]

    def test_fixed_workdir_is_shared_by_ephemeral_sessions(self) -> None:
        with TemporaryDirectory() as directory, \
                patch("xun.entrypoint.WebDisplayService", _Service), \
                patch("xun.entrypoint.setup_agent", side_effect=self.setup_agent):
            web_session(workdir=directory, manage_sessions=True)
            service = _Service.instances[0]
            session = service.kwargs["session_factory"]()

        self.assertIsInstance(session, SimpleSession)
        self.assertEqual([agent.workspace.workdir for agent in self.agents], [Path(directory), Path(directory)])
        session.close()
        self.assertTrue(all(agent.finalized for agent in self.agents))
        self.assertTrue(service.started)
        self.assertTrue(service.stopped)

    def test_missing_workdir_sessions_persist_until_destroyed(self) -> None:
        with patch("xun.entrypoint.WebDisplayService", _Service), \
                patch("xun.entrypoint.setup_agent", side_effect=self.setup_agent):
            web_session(manage_sessions=True)
            service = _Service.instances[0]
            initial = service.mounts[0]
            self.assertIsInstance(initial, DurableSession)
            session = service.kwargs["session_factory"]()
            session.display_or_wake()  # served: materializes
            workdir = self.agents[1].workspace.workdir
            self.assertTrue(workdir.is_dir())
            self.assertEqual(workdir.parent, session.directory)
            session.close()
            self.assertTrue(self.agents[1].finalized)
            self.assertTrue(workdir.is_dir())  # close keeps the data
            session.destroy()
            self.assertFalse(session.directory.exists())

        initial_slot = self.agents[0].workspace.workdir
        self.assertTrue(self.agents[0].finalized)  # initial closed by web_session teardown
        self.assertEqual(initial_slot.parent, initial.directory)
        self.assertTrue(initial.directory.exists())  # teardown keeps every session

    def test_stored_sessions_are_remounted_without_a_fresh_one(self) -> None:
        with patch("xun.entrypoint.WebDisplayService", _Service), \
                patch("xun.entrypoint.setup_agent", side_effect=self.setup_agent):
            web_session(manage_sessions=True)
            first = _Service.instances[0]
            restored = first.mounts[0]  # the initial session, served and closed by teardown

            web_session(manage_sessions=True)
            second = _Service.instances[-1]

        self.assertEqual([s.mount_path for s in second.mounts], [restored.mount_path])  # nothing new on top
        self.assertEqual([agent.workspace.workdir.parent for agent in self.agents[1:]],
                         [restored.directory])
        self.assertEqual(second.mounts[0].name, restored.name)  # name survives via session.json
        self.assertTrue(all(agent.finalized for agent in self.agents))
        for session in second.mounts:
            session.destroy()  # keep the temp home clean

    def test_fresh_session_when_nothing_is_stored(self) -> None:
        with patch("xun.entrypoint.WebDisplayService", _Service), \
                patch("xun.entrypoint.setup_agent", side_effect=self.setup_agent):
            web_session(manage_sessions=True)
            _Service.instances[0].mounts[0].destroy()  # the user removes the only session

            web_session(manage_sessions=True)
            second = _Service.instances[-1]

        self.assertEqual(len(second.mounts), 1)
        self.assertIsInstance(second.mounts[0], DurableSession)  # a fresh one takes over

    def test_session_management_can_be_disabled(self) -> None:
        with patch("xun.entrypoint.WebDisplayService", _Service), \
                patch("xun.entrypoint.setup_agent", side_effect=self.setup_agent):
            web_session(manage_sessions=False)

        self.assertIsNone(_Service.instances[0].kwargs["session_factory"])

    def test_initial_agent_can_be_disabled(self) -> None:
        with patch("xun.entrypoint.WebDisplayService", _Service), \
                patch("xun.entrypoint.setup_agent", side_effect=self.setup_agent):
            web_session(initial_agent=False)
            service = _Service.instances[0]
            self.assertEqual(self.agents, [])  # the bare root display mounts without agents
            session = service.kwargs["session_factory"]()
            session.display_or_wake()  # served: materializes
            session.destroy()

        self.assertEqual(len(self.agents), 1)
        self.assertEqual(service.mounts[0].mount_path, "/")
        self.assertTrue(service.started)
        self.assertTrue(service.stopped)

    def test_fork_copies_files_and_notes_the_model(self) -> None:
        with patch("xun.entrypoint.setup_agent", side_effect=self.setup_agent):
            durable = _new_session(None)
            self.addCleanup(durable.destroy)
            source = cast(DurableSession, durable)
            source.display_or_wake()  # served before forking: materializes the source's agent
            (source.directory / "workspace" / "keep.txt").write_text("carried")
            source.close()

            forked = cast(DurableSession, source.fork())
            self.addCleanup(forked.destroy)
            self.assertNotEqual(forked.session_id, source.session_id)
            self.assertEqual((forked.directory / "workspace" / "keep.txt").read_text(), "carried")
            self.assertTrue(forked.name.endswith("(fork)"))
            note = self.agents[-1].conversation.add_developer_message.call_args
            self.assertIn("forked", note.args[0])
            self.assertIn(str(forked.directory / "workspace"), note.args[0])

            with self.assertRaisesRegex(ValueError, "forked"):
                SimpleSession("/ephemeral", NullDisplay()).fork()

    def test_forker_wiring_follows_session_management(self) -> None:
        with TemporaryDirectory() as directory, \
                patch("xun.entrypoint.WebDisplayService", _Service), \
                patch("xun.entrypoint.setup_agent", side_effect=self.setup_agent):
            web_session(manage_sessions=True)
            self.assertTrue(_Service.instances[0].kwargs["can_fork"])

            web_session(workdir=directory)  # ephemeral fixed workdir: nothing to fork from
            self.assertFalse(_Service.instances[1].kwargs["can_fork"])

            web_session(manage_sessions=False)
            self.assertFalse(_Service.instances[2].kwargs["can_fork"])


class EntrypointCliTest(unittest.TestCase):
    def test_xuns_accepts_one_workdir_and_session_management_flag(self) -> None:
        run = Mock()
        with patch.object(sys, "argv", ["xuns", "/tmp/project", "--no-manage-sessions", "--no-initial-agent", "--base-path", "/alpha"]), \
                patch("xun.entrypoint.web_session", run):
            main_serve()

        self.assertEqual(run.call_args.kwargs["workdir"], "/tmp/project")
        self.assertFalse(run.call_args.kwargs["manage_sessions"])
        self.assertFalse(run.call_args.kwargs["initial_agent"])
        self.assertEqual(run.call_args.kwargs["base_path"], "/alpha")

    def test_xuns_rejects_multiple_workdirs(self) -> None:
        with patch.object(sys, "argv", ["xuns", "/tmp/one", "/tmp/two"]), \
                patch("xun.entrypoint.web_session"):
            with self.assertRaises(SystemExit):
                main_serve()

    def test_xunc_without_workdir_uses_container_temporary_workspace(self) -> None:
        client = Mock()
        container = Mock(id="container-id")
        client.containers.create.return_value = container
        with patch.object(sys, "argv", ["xunc"]), \
                patch.dict("os.environ", {"TERM": "xterm-256color"}), \
                patch("xun.entrypoint.docker.from_env", return_value=client), \
                patch("xun.entrypoint.start_attached") as start_attached:
            main_container()

        options = client.containers.create.call_args.kwargs
        self.assertIsNone(options["volumes"])
        self.assertEqual(options["command"], ["xuns", "", "--host", "0.0.0.0"])
        self.assertEqual(options["environment"]["TERM"], "xterm-256color")
        start_attached.assert_called_once_with(container, interactive=True)
        client.close.assert_called_once_with()

    def test_xunc_closes_client_when_container_creation_fails(self) -> None:
        client = Mock()
        client.containers.create.side_effect = RuntimeError("create")
        with patch.object(sys, "argv", ["xunc"]), \
                patch("xun.entrypoint.docker.from_env", return_value=client):
            with self.assertRaisesRegex(RuntimeError, "create"):
                main_container()

        client.close.assert_called_once_with()

    def test_xunc_with_workdir_mounts_workspace(self) -> None:
        client = Mock()
        container = Mock(id="container-id")
        client.containers.create.return_value = container

        with TemporaryDirectory() as directory, \
                patch.object(sys, "argv", ["xunc", directory]), \
                patch("xun.entrypoint.docker.from_env", return_value=client), \
                patch("xun.entrypoint.start_attached"):
            main_container()

        options = client.containers.create.call_args.kwargs
        self.assertEqual(
            options["volumes"],
            {str(Path(directory).resolve()): {"bind": "/workspace", "mode": "rw"}},
        )
        self.assertEqual(options["working_dir"], "/workspace")
        self.assertEqual(options["command"], ["xuns", ".", "--host", "0.0.0.0"])


class UiToolTest(unittest.TestCase):
    def test_respond_with_ui_returns_conclusive_meta(self) -> None:
        res = framework_respond_with_ui("<div>hi</div>", title="Demo")
        self.assertIsInstance(res, ConclusiveToolResult)
        self.assertEqual(res.content, "Demo")
        self.assertEqual(res.meta, {"ui": {"html": "<div>hi</div>", "title": "Demo"}})

        untitled = framework_respond_with_ui("<p>plain</p>")
        self.assertEqual(untitled.content, "[UI]")
        self.assertEqual(untitled.meta, {"ui": {"html": "<p>plain</p>", "title": ""}})

        with self.assertRaises(ValueError):
            framework_respond_with_ui("   ")

    def test_ui_tools_are_registered_only_for_web_sessions(self) -> None:
        cli_tools = [t.name for t in setup_agent(default_tools=True, display=NullDisplay(), init=False).toolbox.list_tools()]
        self.assertNotIn("respond_with_ui", cli_tools)
        self.assertNotIn("respond_with_artifacts", cli_tools)

        with TemporaryDirectory() as directory:
            session = _new_session(Path(directory))
            self.addCleanup(session.close)
            display = session.display_or_wake()
            web_agent = next(iter(display._agents.values()))
            web_tools = [t.name for t in web_agent.toolbox.list_tools()]
            self.assertIn("respond_with_ui", web_tools)
            self.assertIn("respond_with_artifacts", web_tools)
            self.assertEqual(expose_ui_tools(), [framework_respond_with_ui, framework_respond_with_artifacts])


if __name__ == "__main__":
    unittest.main()
