"""Named profiles of /config arguments, e.g. one per provider."""
from __future__ import annotations

import json
import shlex
from pathlib import Path
from typing import TypedDict

from xun import Agent, Command, CommandRegistry, ExtensionContext, extension_attr

type Profiles = dict[str, list[str]]
class ProfileData(TypedDict):
    in_use: str | None
    profiles: Profiles

def _load(path: Path) -> ProfileData:
    """Read the store, migrating v1 data (a bare profiles dict) on the fly."""
    if not path.exists():
        return {"in_use": None, "profiles": {}}
    raw = json.loads(path.read_text())
    if isinstance(raw, dict) and isinstance(raw.get("profiles"), dict):
        data: ProfileData = {"in_use": raw.get("in_use"), "profiles": raw["profiles"]}
        return data
    data: ProfileData = {"in_use": None, "profiles": raw if isinstance(raw, dict) else {}}
    return data

def _save(path: Path, data: ProfileData) -> None:
    path.write_text(json.dumps(data, indent=1))

def _set(path: Path, agent: Agent[Agent.T.Init], args: list[str]) -> None:
    """Save the /config arguments under a profile name, replacing any
    existing profile of the same name.

    Usage: set <name> <values...>
    """
    if len(args) < 2:
        raise ValueError("Usage: profiles set <name> <values...>")
    name, values = args[0], args[1:]
    data = _load(path)
    data["profiles"][name] = values
    _save(path, data)

def _del(path: Path, agent: Agent[Agent.T.Init], args: list[str]) -> None:
    """Delete a profile.

    Usage: del <name>
    """
    if len(args) != 1:
        raise ValueError("Usage: profiles del <name>")
    data = _load(path)
    if args[0] not in data["profiles"]:
        raise ValueError(f"No profile found for name: {args[0]}")
    del data["profiles"][args[0]]
    if data["in_use"] == args[0]:
        data["in_use"] = None
    _save(path, data)

def _list(path: Path, agent: Agent[Agent.T.Init], args: list[str]) -> None:
    """List the saved profiles.

    Usage: list
    """
    if args:
        raise ValueError("Usage: profiles list")
    data = _load(path)
    if not data["profiles"]:
        agent.display_info("No saved profiles.")
        return
    lines = []
    for name, values in data["profiles"].items():
        marker = " (in use)" if name == data["in_use"] else ""
        lines.append(f"{name}{marker}: {shlex.join(values)}")
    agent.display_info("\n".join(lines))

def _use(path: Path, agent: Agent[Agent.T.Init], args: list[str]) -> None:
    """Apply a profile.

    Usage: use <name>
    """
    if len(args) != 1:
        raise ValueError("Usage: profiles use <name>")
    data = _load(path)
    name = args[0]
    if name not in data["profiles"]:
        raise ValueError(f"No profile found for name: {name}")
    # shlex.quote so values survive the shlex.split inside execute_command
    r = agent.execute_command('config', shlex.join(data["profiles"][name]))
    data["in_use"] = name if r.is_ok() else None
    _save(path, data)

def _reset(path: Path, agent: Agent[Agent.T.Init], args: list[str]) -> None:
    """Delete all saved profiles.

    Usage: reset
    """
    if args:
        raise ValueError("Usage: profiles reset")
    if agent.get_confirm(
        "Are you sure you want to delete all saved profiles?", 
        skip_auto_confirm=True
        ).choice:
        path.unlink(missing_ok=True)

@extension_attr(api_min_version="1.7.0", data_version="1")
def setup_extension(ctx: ExtensionContext):
    if not ctx.agent.command.get('config'):
        raise ValueError("Agent command 'config' is required.")

    path = ctx.data_dir() / "profiles.json"
    data = _load(path)

    in_use = data["in_use"]
    if in_use is not None and in_use not in data["profiles"]:
        in_use = None
    if in_use is not None:
        ctx.agent.hooks.after_initialize.add_once(
            lambda args: _use(path, args.agent, [in_use])
        )

    registry = CommandRegistry().register(
        Command(name="set", handler=lambda agent, args: _set(path, agent, args),
                description="Save the /config arguments under a profile name."),
        Command(name="del", handler=lambda agent, args: _del(path, agent, args),
                description="Delete a profile."),
        Command(name="list", handler=lambda agent, args: _list(path, agent, args),
                description="List the saved profiles."),
        Command(name="use", handler=lambda agent, args: _use(path, agent, args),
                description="Apply a profile."),
        Command(name="reset", handler=lambda agent, args: _reset(path, agent, args),
                description="Delete all saved profiles."),
    )
    ctx.agent.command.register(Command(
        name="profiles",
        handler=registry,
        description="Named profiles of /config arguments.",
    ))