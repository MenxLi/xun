"""Lires integration: search, browse and manage a self-hosted Lires literature library."""
from __future__ import annotations

from typing import TYPE_CHECKING

from xun import Command, ExtensionContext, extension_attr  # type: ignore[import-untyped]

from .client import Account, Lires, env_verify_ssl, load_account, save_account, token_of
from .tools import SYSTEM_PROMPT, make_tools

if TYPE_CHECKING:
    from xun import Agent


@extension_attr(api_min_version="1.6.0", data_version="1")
def setup_extension(ctx: ExtensionContext) -> None:
    data_dir = ctx.data_dir()
    agent = ctx.agent

    def lires(agent: Agent[Agent.T.Init], args: list[str]) -> None:
        """Load the Lires tools and instructions into this agent."""
        tools = make_tools(data_dir)
        agent.toolbox.register(*tools)
        agent.conversation.set_system_persistent_section("lires", SYSTEM_PROMPT)
        names = ", ".join(t.__name__ for t in tools)
        account = load_account(data_dir)
        status = ("Not logged in yet — run /lires-login <endpoint> <username> <password>."
                  if account is None else
                  f"Account: {account.username or '(token)'} @ {account.endpoint}")
        agent.display_info(f"Lires tools loaded ({len(tools)}): {names}.\n{status}")

    def lires_login(agent: Agent[Agent.T.Init], args: list[str]) -> None:
        """Log in to Lires globally: /lires-login <endpoint> <username> <password>.
        The credentials are saved to the extension data dir and shared by all agents."""
        if len(args) != 3:
            agent.display_error("Usage: /lires-login <endpoint> <username> <password>")
            return
        endpoint, username, password = args
        if not endpoint.startswith(("http://", "https://")):
            endpoint = "http://" + endpoint
        account = Account(endpoint.rstrip("/"), username, token_of(username, password), env_verify_ssl())
        try:
            info = Lires(account).authorize()
        except Exception as e:
            agent.display_error(f"Login failed: {e}")
            return
        save_account(data_dir, account)
        agent.display_info(
            f"Logged in as {info.get('username', username)} @ {account.endpoint}. "
            f"Credentials saved globally to {data_dir / 'config.json'}")

    agent.command.register(
        Command(name="lires", handler=lires,
                description="Load Lires library tools and instructions"),
        Command(name="lires-login", handler=lires_login,
                description="Log in to Lires globally (endpoint, username, password)"),
    )

    # a restored session keeps the lires system section but not the toolbox: re-register
    restored = agent.conversation.messages[0] if agent.conversation.messages else None
    if "lires" in getattr(restored, "persist_sections", {}):
        agent.toolbox.register(*make_tools(data_dir))