import itertools
import sqlite3
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import cast
from unittest.mock import patch

from xun import Agent, NullDisplay
from xun.core.display_event import AgentBindEvent, UserMessageEvent
from xun.session import AgentStore, DurableSession
from xun.session.durable import SessionMeta

def bare_display(events) -> NullDisplay:
    display = NullDisplay()
    display.event_store = events  # factories must build on the session's store
    return display

BARE = lambda events, stores=[]: (bare_display(events), [])  # noqa: E731  # fresh or saved: same bare display, no agents

def make_factory(built: list[Agent], *, fresh_when_empty: bool = True):
    """One agent per store, loaded; optionally one fresh when none are stored."""
    def factory(events, stores: list[AgentStore] = []):
        display = bare_display(events)
        agents: list[Agent] = []
        for store in (stores or [None] if fresh_when_empty else stores):
            agent = Agent(display=display)
            if store is not None:
                store.load(agent)
            built.append(agent)
            agents.append(agent)
        return display, agents
    return factory


def attach(session: DurableSession, **kwargs) -> "Agent[Agent.T.Init]":
    return session._attach(Agent(display=session.display_or_wake(), **kwargs))  # agents are built on the session's display


class DurableSessionTest(unittest.TestCase):
    def test_attach_layout_run_end_and_close_saves(self) -> None:
        with TemporaryDirectory() as home:
            session = DurableSession.new("s1", home_dir=Path(home), factory=BARE)
            agent = attach(session, name="worker")  # attach initializes and binds the display
            slot = session.directory / "agents" / agent.identifier
            self.assertEqual(agent.workspace.workdir, session.directory / "workspace")
            self.assertTrue(agent.workspace.workdir.is_dir())
            self.assertEqual(agent.workspace.tempdir.external_path, session.directory / "tempdir")

            agent.conversation.add_user_message("in run")
            with agent.run_scope():
                pass  # run_end fires the save
            self.assertIn("in run", (slot / "conversation.json").read_text())

            agent.conversation.add_user_message("after run")
            session.close()  # close finalizes the agent itself
            self.assertTrue(Agent.is_finalized(agent))
            self.assertIn("after run", (slot / "conversation.json").read_text())
            session.close()  # idempotent

    def test_a_killed_session_is_discovered_and_restored(self) -> None:
        """`xunx upgrade` force-removes the container, so `close()` never runs: meta
        and snapshots ride on attach and on every save instead, renaming included."""
        with TemporaryDirectory() as home:
            DurableSession.new("bare", home_dir=Path(home), factory=BARE)  # never had an agent: hidden
            session = DurableSession.new("ran", name="Killed", home_dir=Path(home), factory=BARE)
            agent = attach(session, name="survivor")
            self.assertTrue((session.directory / "session.json").is_file())  # registered by its first agent
            agent.conversation.add_user_message("remember me")
            session.name = "Renamed"
            with agent.run_scope():
                pass  # the run-end save carries message and new name; close() is not needed
            identifier = agent.identifier

            rebuilt: list[Agent] = []
            found = DurableSession.discover(factory=make_factory(rebuilt), home_dir=Path(home))
            self.assertEqual([(m.session_id, m.name) for m in found], [("ran", "Renamed")])
            self.assertEqual(rebuilt, [])  # discover never wakes: metadata only
            self.assertIsNotNone(found[0].display_or_wake())  # first use materializes
            restored = rebuilt[0]  # the session initialized the factory agent
            self.assertEqual((restored.name, restored.identifier), ("survivor", identifier))
            param = cast(dict, restored.conversation.messages[-1].completion_param())
            self.assertEqual(param["content"], "remember me")
            self.assertEqual(restored.workspace.workdir, found[0].directory / "workspace")

            found[0].destroy()
            self.assertEqual(
                DurableSession.discover(factory=BARE, home_dir=Path(home)), [])

    def test_save_meta_flushes_a_rename_without_a_run(self) -> None:
        with TemporaryDirectory() as home:
            session = DurableSession.new("s1", name="Before", home_dir=Path(home), factory=BARE)
            session.rename("After")
            self.assertEqual(SessionMeta.load(session.directory, fallback_name="s1").name, "After")
            session.close()
            session.rename("Too late")  # an ended session never writes
            self.assertEqual(SessionMeta.load(session.directory, fallback_name="s1").name, "After")

    def test_fork_copies_the_session_and_is_born_fresh(self) -> None:
        rebuilt: list[Agent] = []
        # no phantom fresh agent: the fork inherits this factory, restoring exactly what was saved
        with TemporaryDirectory() as home, patch("time.time", side_effect=itertools.count(1)):
            session = DurableSession.new("src", name="Origin", home_dir=Path(home),
                                         factory=make_factory(rebuilt, fresh_when_empty=False))
            agent = attach(session, name="worker")
            (session.directory / "workspace" / "note.txt").write_text("copy me")
            agent.conversation.add_user_message("born in source")
            with agent.run_scope():
                pass  # run-end save
            identifier = agent.identifier
            session.close()
            with sqlite3.connect(session.directory / "events.db") as conn:
                conn.execute("INSERT INTO events(agent_id, timestamp, data) VALUES ('probe', 1.0, '{}')")
                conn.commit()

            forked = session.fork()  # the source stays resting through it all
            self.addCleanup(forked.destroy)
            self.assertIsNone(session.display_or_none())
            self.assertNotEqual(forked.session_id, "src")
            self.assertEqual(forked.name, "Origin (fork)")
            self.assertGreater(forked.created_at, session.created_at)
            self.assertEqual((forked.directory / "workspace" / "note.txt").read_text(), "copy me")
            self.assertEqual((session.directory / "workspace" / "note.txt").read_text(), "copy me")

            restored = rebuilt[0]  # fork wakes only the copy: the handoff note needs its agents
            self.assertEqual(restored.identifier, identifier)  # ids ride along: the timeline stays continuous
            self.assertEqual(restored.workspace.workdir, forked.directory / "workspace")
            param = cast(dict, restored.conversation.messages[-2].completion_param())
            self.assertEqual(param["content"], "born in source")
            handoff = cast(dict, restored.conversation.messages[-1].completion_param())
            self.assertEqual(handoff["role"], "developer")  # agents are steered off the source's paths
            self.assertIn(str(session.directory), handoff["content"])
            self.assertEqual(forked._store.count(agent_id="probe"), 1)  # event history comes along

    def test_fork_names_on_demand_and_copies_events_from_a_live_source(self) -> None:
        with TemporaryDirectory() as home:
            session = DurableSession.new("src", home_dir=Path(home), factory=BARE)
            attach(session)
            with sqlite3.connect(session.directory / "events.db") as conn:
                conn.execute("INSERT INTO events(agent_id, timestamp, data) VALUES ('a', 1.0, '{}')")
                conn.commit()  # the source store is still open: fork must back it up online

            forked = session.fork(name="Custom")
            self.addCleanup(forked.destroy)
            self.addCleanup(session.destroy)
            self.assertEqual(forked.name, "Custom")
            self.assertEqual(forked._store.count(agent_id="a"), 1)

    def test_fork_requires_an_existing_session(self) -> None:
        with TemporaryDirectory() as home:
            session = DurableSession.new("s1", home_dir=Path(home), factory=BARE)
            session.destroy()
            with self.assertRaisesRegex(FileNotFoundError, "No such session"):
                session.fork()

    def test_destroy_releases_agents_and_erases_directory(self) -> None:
        with TemporaryDirectory() as home:
            session = DurableSession.new("s1", home_dir=Path(home), factory=BARE)
            self.assertEqual(session.mount_path, "/s1")
            agent = attach(session)
            agent.conversation.add_user_message("doomed")
            session.destroy()
            self.assertTrue(Agent.is_finalized(agent))
            self.assertFalse(session.directory.exists())
            session.close()  # a closed session stays erased
            self.assertFalse(session.directory.exists())
            with self.assertRaisesRegex(RuntimeError, "already ended"):
                attach(session)

    def test_close_skips_display_guests(self) -> None:
        """Only members are saved and finalized; a guest sharing the display
        (like an inherited sub-agent) is its owner's to release."""
        with TemporaryDirectory() as home:
            session = DurableSession.new("s1", home_dir=Path(home), factory=BARE)
            member = attach(session, name="member")
            guest = Agent(name="guest", display=session.display_or_wake()).initialize()
            guest.conversation.add_user_message("guest note")
            session.close()
            self.assertTrue(Agent.is_finalized(member))
            self.assertFalse(Agent.is_finalized(guest))
            self.assertFalse((session.directory / "agents" / guest.identifier).exists())
            session.destroy()

    def test_sessions_and_stores_come_back_in_creation_order(self) -> None:
        """Reload order must come from the born-once created_at, never from random slot names."""
        agent_ids = ["zz", "aa", "mm"]  # sorts opposite to creation order
        clock = itertools.count(1)  # strictly increasing: birth order unambiguous
        with TemporaryDirectory() as home, patch("time.time", side_effect=lambda: next(clock)):
            for i, ids in enumerate((agent_ids, ["p1", "p2"])):
                session = DurableSession.new(f"s{i}", home_dir=Path(home), factory=BARE)
                for identifier in ids:
                    agent = attach(session, identifier=identifier)
                    with agent.run_scope():
                        pass  # the first save stamps the birth
                session.close()

            rebuilt: list[Agent] = []
            found = DurableSession.discover(factory=make_factory(rebuilt), home_dir=Path(home))
            self.assertEqual([m.session_id for m in found], ["s0", "s1"])
            for m in found:
                m.display_or_wake()  # materialize in discovery order
            self.assertEqual([a.identifier for a in rebuilt], agent_ids + ["p1", "p2"])
            for m in found:
                m.destroy()

    def test_factory_built_agents_survive_a_kill(self) -> None:
        with TemporaryDirectory() as home:
            built: list[Agent] = []
            session = DurableSession.new("s1", home_dir=Path(home), factory=make_factory(built))
            self.assertEqual(built, [])  # born resting: the factory runs on first use
            self.assertIsNotNone(session.display_or_wake())
            self.assertEqual(len(built), 1)  # materialized with exactly one fresh agent
            self.assertTrue(built[0].workspace.workdir.is_dir())  # adopted: session workspace in place
            # killed before any save: session.json exists (attach wrote it) but no snapshots -> fresh again
            back = DurableSession.from_saved("s1", home_dir=Path(home), factory=make_factory(built))
            self.assertIsNotNone(back.display_or_wake())
            self.assertEqual(len(built), 2)
            session.destroy()
            back.destroy()

    def test_new_creates_only_from_saved_restores(self) -> None:
        with TemporaryDirectory() as home:
            with self.assertRaisesRegex(FileNotFoundError, "No such session"):
                DurableSession.from_saved("ghost", home_dir=Path(home), factory=BARE)
            session = DurableSession.new("s1", name="Live", home_dir=Path(home), factory=BARE)
            with self.assertRaisesRegex(FileExistsError, "already exists"):
                DurableSession.new("s1", home_dir=Path(home), factory=BARE)
            session.close()
            reopened = DurableSession.from_saved("s1", home_dir=Path(home), factory=BARE)
            self.assertEqual(reopened.name, "Live")
            reopened.destroy()

    def test_offload_saves_members_and_rebuilds_on_next_use(self) -> None:
        with TemporaryDirectory() as home:
            built: list[Agent] = []
            session = DurableSession.new("s1", home_dir=Path(home), factory=make_factory(built))
            self.assertIsNotNone(session.display_or_wake())  # one fresh factory agent
            agent = built[0]
            agent.conversation.add_user_message("remembered")
            with agent.run_scope():
                pass  # run-end save
            agent.conversation.add_user_message("after run")  # only offload's save carries this
            identifier, store_before, display_before = agent.identifier, session._store, session.display_or_wake()

            session.offload()
            self.assertIsNone(session.display_or_none())
            self.assertTrue(Agent.is_finalized(agent))
            self.assertIn("after run",
                          (session.directory / "agents" / identifier / "conversation.json").read_text())

            self.assertIsNot(session.display_or_wake(), display_before)  # a fresh generation from the slots
            self.assertIsNot(session._store, store_before)
            restored = built[1]
            self.assertEqual(restored.identifier, identifier)  # ids ride across the sleep
            param = cast(dict, restored.conversation.messages[-1].completion_param())
            self.assertEqual(param["content"], "after run")
            self.assertEqual(restored.workspace.workdir, session.directory / "workspace")
            session.destroy()

    def test_rest_cycles_record_no_binding_churn(self) -> None:
        with TemporaryDirectory() as home:
            built: list[Agent] = []
            session = DurableSession.new("s1", home_dir=Path(home), factory=make_factory(built))
            self.assertIsNotNone(session.display_or_wake())  # birth: one fresh factory agent
            built[0].display_event(UserMessageEvent(content="real work", images=[]))
            session.offload()
            self.assertIsNotNone(session.display_or_wake())  # wake: a fresh generation rebuilds the agent
            self.assertEqual([e.name for e in session.display_or_wake().events()], ["UserMessageEvent"])
            attach(session, name="guest")  # outside rest cycles, roster changes still land
            self.assertEqual([e.name for e in session.display_or_wake().events()], ["UserMessageEvent", "AgentBindEvent"])
            session.destroy()

    def test_ending_a_resting_session_never_wakes_it(self) -> None:
        with TemporaryDirectory() as home:
            built: list[Agent] = []
            session = DurableSession.new("s1", home_dir=Path(home), factory=make_factory(built))
            session.offload()  # resting already: no generation born
            session.close()
            self.assertEqual(built, [])  # close/destroy never wake
            self.assertFalse((session.directory / "agents").exists())  # nothing to save
            self.assertTrue((session.directory / "session.json").is_file())  # close still stamps meta

            back = DurableSession.from_saved("s1", home_dir=Path(home), factory=make_factory(built))
            back.destroy()
            self.assertEqual(built, [])
            self.assertFalse(back.directory.exists())

    def test_save_order_governs_discover(self) -> None:
        clock = itertools.count(1)
        with TemporaryDirectory() as home, TemporaryDirectory() as other, patch("time.time", side_effect=lambda: next(clock)):
            root = Path(home)
            s0, s1, s2, ghost = [DurableSession.new(sid, home_dir=root, factory=BARE) for sid in ("s0", "s1", "s2", "ghost")]
            for s in (s0, s1, s2):
                s.close()
            ghost.destroy()
            DurableSession.save_order([s0, ghost, s2])  # s1 omitted (newer -> top); destroyed ghost skipped
            found = DurableSession.discover(factory=BARE, home_dir=root)
            self.assertEqual([s.session_id for s in reversed(found)], ["s1", "s0", "s2"])
            with self.assertRaises(ValueError):
                DurableSession.save_order([s0, DurableSession.new("fx", home_dir=Path(other), factory=BARE)])


if __name__ == "__main__":
    unittest.main()
