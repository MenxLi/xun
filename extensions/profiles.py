"""Named profiles of /config arguments, e.g. one per provider.

Init applies the remembered profile (`/profiles use`, agent persist state), or
the default (`/profiles default`, this store) when nothing is remembered;
`null` clears either.
"""
from __future__ import annotations

import html
import json
import shlex
from pathlib import Path
from typing import TypedDict

from xun import Agent, Command, CommandRegistry, ExtensionContext, JsonEntry, Result, extension_attr
from xun.core.display_event import HTMLInfoEvent

type Profiles = dict[str, list[str]]

class Store(TypedDict):
    default: str | None
    profiles: Profiles

RESET = "null"
RESERVED = ("default", RESET)
STATE_KEY = "profiles.in-use"
_CHIP = (' <span style="font-size:10px;padding:0 4px;border:1px solid var(--line-strong);'
         'border-radius:3px;color:var(--muted);vertical-align:middle">{}</span>')

def _load(path: Path) -> Store:
    """Read the store, tolerating a bare profiles dict (earlier layout)."""
    if not path.exists():
        return {"default": None, "profiles": {}}
    raw = json.loads(path.read_text())
    if isinstance(raw, dict) and isinstance(raw.get("profiles"), dict):
        default = raw.get("default")
        return {"default": default if isinstance(default, str) else None,
                "profiles": raw["profiles"]}
    return {"default": None, "profiles": raw if isinstance(raw, dict) else {}}

def _save(path: Path, data: Store) -> None:
    path.write_text(json.dumps(data, indent=1))

def _remembered(agent: Agent[Agent.T.Init]) -> str | None:
    entry = agent.state.get_entry(STATE_KEY, lambda: JsonEntry(None))
    return entry.value if isinstance(entry.value, str) else None

def _remember(agent: Agent[Agent.T.Init], name: str | None) -> None:
    agent.state[STATE_KEY] = JsonEntry(name)

def _apply(agent: Agent[Agent.T.Init], values: list[str]) -> Result:
    # shlex.quote so values survive the shlex.split inside execute_command
    return agent.execute_command('config', shlex.join(values))

def _auto_apply(path: Path, agent: Agent[Agent.T.Init]) -> None:
    """After init: re-apply the remembered profile, else the default one."""
    store = _load(path)
    name = _remembered(agent)
    if name not in store["profiles"]:
        name = store["default"] if store["default"] in store["profiles"] else None
    if name is not None:
        _apply(agent, store["profiles"][name])

def _set(path: Path, agent: Agent[Agent.T.Init], args: list[str]) -> None:
    """Save the /config arguments under an id.

    Usage: set <id> <config args...>
    """
    if len(args) < 2:
        raise ValueError("Usage: profiles set <id> <config args...>")
    name, values = args[0], args[1:]
    if name in RESERVED:
        raise ValueError(f"'{name}' is a reserved name")
    store = _load(path)
    store["profiles"][name] = values
    _save(path, store)

def _del(path: Path, agent: Agent[Agent.T.Init], args: list[str]) -> None:
    """Delete a profile.

    Usage: del <id>
    """
    if len(args) != 1:
        raise ValueError("Usage: profiles del <id>")
    store = _load(path)
    if args[0] not in store["profiles"]:
        raise ValueError(f"No profile found for name: {args[0]}")
    del store["profiles"][args[0]]
    if _remembered(agent) == args[0]:
        _remember(agent, None)
    if store["default"] == args[0]:
        store["default"] = None
    _save(path, store)

def _list(path: Path, agent: Agent[Agent.T.Init], args: list[str]) -> None:
    """List the saved profiles.

    Usage: list
    """
    if args:
        raise ValueError("Usage: profiles list")
    store = _load(path)
    if not store["profiles"]:
        agent.display_info("No saved profiles.")
        return
    in_use, default = _remembered(agent), store["default"]
    e = html.escape
    items = []
    for name, values in store["profiles"].items():
        raw = shlex.join(values)
        marks = [label for label, ref in (("in use", in_use), ("default", default)) if name == ref]
        chips = "".join(_CHIP.format(e(m)) for m in marks)
        items.append(
            f'<div style="margin:4px 0"><code>{e(name)}</code>{chips} '
            f'<span style="color:var(--muted);font-size:12px">{e(raw)}</span></div>'
        )
    agent.display_event(HTMLInfoEvent(
        title=f"Profiles ({len(items)})",
        html="".join(items),
    ))

def _use(path: Path, agent: Agent[Agent.T.Init], args: list[str]) -> None:
    """Apply a profile; remembered across restarts.

    Usage: use <id|null>
    """
    if len(args) != 1:
        raise ValueError("Usage: profiles use <id|null>")
    name = args[0]
    store = _load(path)
    if name == RESET:
        _remember(agent, None)
        _auto_apply(path, agent)  # memory cleared: fall back to the default
        return
    if name not in store["profiles"]:
        raise ValueError(f"No profile found for name: {name}")
    if _apply(agent, store["profiles"][name]).is_ok():
        _remember(agent, name)

def _default(path: Path, agent: Agent[Agent.T.Init], args: list[str]) -> None:
    """Set the fallback profile, applied when nothing is remembered.

    Usage: default <id|null>
    """
    if len(args) != 1:
        raise ValueError("Usage: profiles default <id|null>")
    store = _load(path)
    name = args[0]
    if name == RESET:
        store["default"] = None
        _save(path, store)
        return
    if name not in store["profiles"]:
        raise ValueError(f"No profile found for name: {name}")
    if _apply(agent, store["profiles"][name]).is_ok():
        store["default"] = name
        _save(path, store)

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
        _remember(agent, None)
        path.unlink(missing_ok=True)

@extension_attr(api_min_version="1.7.0", data_version="2")
def setup_extension(ctx: ExtensionContext):
    if not ctx.agent.command.get('config'):
        raise ValueError("Agent command 'config' is required.")

    path = ctx.data_dir() / "profiles.json"
    ctx.agent.hooks.after_initialize.add_once(
        lambda args: _auto_apply(path, args.agent)
    )

    registry = CommandRegistry().register(
        Command(name="set", handler=lambda agent, args: _set(path, agent, args),
                description="Save /config arguments under an id."),
        Command(name="del", handler=lambda agent, args: _del(path, agent, args),
                description="Delete a profile."),
        Command(name="list", handler=lambda agent, args: _list(path, agent, args),
                description="List profiles with their config args."),
        Command(name="use", handler=lambda agent, args: _use(path, agent, args),
                description="Apply a profile; remembered across restarts. 'null' falls back to the default."),
        Command(name="default", handler=lambda agent, args: _default(path, agent, args),
                description="Set the fallback profile, applied when nothing is remembered."),
        Command(name="reset", handler=lambda agent, args: _reset(path, agent, args),
                description="Delete all profiles."),
    )
    ctx.agent.command.register(Command(
        name="profiles",
        handler=registry,
        description="Named profiles of /config arguments.",
    ))