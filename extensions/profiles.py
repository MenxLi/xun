"""Named profiles of /config arguments, e.g. one per provider."""
from __future__ import annotations

import json
import shlex
from pathlib import Path

from xun import Agent, Command, CommandRegistry, ExtensionContext, extension_attr

type Profiles = dict[str, list[str]]

def _load(path: Path) -> Profiles:
    return json.loads(path.read_text()) if path.exists() else {}

def _save(path: Path, data: Profiles) -> None:
    path.write_text(json.dumps(data, indent=1))

def _add(path: Path, agent: Agent[Agent.T.Init], args: list[str]) -> None:
    """Save the /config arguments under a profile name.

    Usage: add <name> <values...>
    """
    if len(args) < 2:
        raise ValueError("Usage: profiles add <name> <values...>")
    name, values = args[0], args[1:]
    profiles = _load(path)
    if name in profiles:
        raise ValueError(f"Profile '{name}' already exists.")
    profiles[name] = values
    _save(path, profiles)

def _del(path: Path, agent: Agent[Agent.T.Init], args: list[str]) -> None:
    """Delete a profile.

    Usage: del <name>
    """
    if len(args) != 1:
        raise ValueError("Usage: profiles del <name>")
    profiles = _load(path)
    if args[0] not in profiles:
        raise ValueError(f"No profile found for name: {args[0]}")
    del profiles[args[0]]
    _save(path, profiles)

def _list(path: Path, agent: Agent[Agent.T.Init], args: list[str]) -> None:
    """List the saved profiles.

    Usage: list
    """
    if args:
        raise ValueError("Usage: profiles list")
    profiles = _load(path)
    if not profiles:
        agent.display_info("No saved profiles.")
        return
    agent.display_info("\n".join(f"{name}: {shlex.join(values)}" for name, values in profiles.items()))

def _use(path: Path, agent: Agent[Agent.T.Init], args: list[str]) -> None:
    """Apply a profile.

    Usage: use <name>
    """
    if len(args) != 1:
        raise ValueError("Usage: profiles use <name>")
    profiles = _load(path)
    if args[0] not in profiles:
        raise ValueError(f"No profile found for name: {args[0]}")
    # shlex.quote so values survive the shlex.split inside execute_command
    agent.execute_command('config', shlex.join(profiles[args[0]]))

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
    registry = CommandRegistry().register(
        Command(name="add", handler=lambda agent, args: _add(path, agent, args),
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