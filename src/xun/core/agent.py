from __future__ import annotations
from typing import Any, Sequence, Optional, Generic, TypeGuard, cast, overload
from dataclasses import dataclass, field
import shlex
import secrets
import uuid
import weakref

from openai import OpenAI
from pydantic import BaseModel
from PIL.Image import Image

from .types import CancelledError
from .agent_lifecycle import T, LifecycleT, _Uninit, _Init, _Final, _LT
from .agent_state import AgentState
from .display_abstract import *
from .null_display import NullDisplay
from .running_state import AgentRunningStateMixin, ChainedEvent
from .slot_semaphore import SlotSemaphore
from .conversation import Conversation
from .config import AgentConfig, load_config, env_defaults
from .error_catch import except_safe
from .toolbox import ToolBox
from .workspace import Workspace
from .command import CommandRegistry
from .compact import AutoCompactor, CompactorAbstract
from .hooks import Hooks, HookArgs
from .loop import execution_loop, ExecutionLoopParams
from .extension import default_loader, ExtensionLoader
from .tracing import SpanContext

AGENTS_SECTION = "agents-md"
_AUTO_CONFIRM_WARNED = False

def _warn_auto_confirm_once(agent: "Agent") -> None:
    """Warn once per process if the agent runs with auto-confirm enabled."""
    global _AUTO_CONFIRM_WARNED
    if _AUTO_CONFIRM_WARNED or not agent.config.auto_confirm:
        return
    _AUTO_CONFIRM_WARNED = True
    import rich, rich.panel
    rich.print(
        rich.panel.Panel(
            "[bold yellow]Auto-confirm is enabled.[/bold yellow]\nPlease be cautious as the agent may execute actions without confirmation, including potentially harmful commands if misused.\nIt's recommended to keep this setting disabled unless you have a specific use case that requires it.",
            title="[bold red]Warning[/bold red]", border_style="red"
            ),
        )

@dataclass
class Agent(
    Generic[LifecycleT], 
    AgentDisplayMixin[LifecycleT], 
    AgentRunningStateMixin, 
    ):

    T = T
    """class-level shorthand so callers can use `Agent[Agent.T.Init]`. """

    name: str = field(default_factory=lambda: f"agent-{str(uuid.uuid4())[:8]}")
    identifier: str = field(default_factory=lambda: secrets.token_hex(8))
    display: DisplayAbstract = field(default_factory=NullDisplay)
    conversation: Conversation = field(default_factory=Conversation)
    toolbox: ToolBox = field(default_factory=ToolBox)
    command: CommandRegistry = field(default_factory=CommandRegistry)
    workspace: Workspace = field(default_factory=Workspace)

    # below auto inherit or chained
    config: AgentConfig = field(default_factory=lambda: load_config().clone())
    api_call_semaphore: SlotSemaphore = field(default_factory=lambda: SlotSemaphore(env_defaults().max_api_call_concurrency))
    extension_loader: ExtensionLoader = default_loader
    cancel_event: ChainedEvent = field(default_factory=lambda: ChainedEvent())
    span: SpanContext = field(default_factory=SpanContext)

    _openai_client: Optional[OpenAI] = field(default=None, init=False, repr=False)

    # below does not inherit
    state: AgentState = field(default_factory=AgentState)
    hooks: Hooks = field(default_factory=Hooks)
    compactor: CompactorAbstract = field(default_factory=AutoCompactor)

    _lifecycle: LifecycleT = field(init=False, repr=False, default_factory=lambda: cast(LifecycleT, _Uninit()))
    _running: bool = field(default=False, init=False, repr=False)

    def __post_init__(self):
        # note: the callback must not hold a strong reference to the agent
        # (weakref.finalize keeps its arguments alive), hence the weakref idiom
        agent_ref = weakref.ref(self)
        weakref.finalize(self, Agent._finalize, agent_ref)
    
    def _cast_self(self: Agent[T.Any], s: type[_LT]) -> Agent[_LT]:
        """Cast self to a different lifecycle state. Use with care."""
        self._lifecycle = s()
        return cast(Agent[_LT], self)
    
    @property
    def openai_client(self) -> OpenAI:
        if self._openai_client is None:
            self._openai_client = OpenAI(
                base_url = self.config.provider.openai_base_url,
                api_key = self.config.provider.openai_api_key,
            )
        return self._openai_client

    @openai_client.setter
    def openai_client(self, client: OpenAI | None) -> None:
        self._openai_client = client

    def initialize(self: Agent[T.Alive]) -> Agent[T.Init]:
        """
        Initialize the agent, cannot be called on a finalized agent. 
        Returns a Agent[T.Init]

        Idempotent: an already-initialized agent is returned as-is.
        Must rebind (shadow) on call for proper type-level state, e.g.
        ```python
        agent = Agent()
        agent = agent.initialize()  # rebind
        ```
        """
        if self._lifecycle.v == T.Final.v:
            raise RuntimeError(f"Agent '{self.name}' has been finalized; it cannot be re-initialized.")
        if self._lifecycle.v == T.Init.v:
            return cast(Agent[T.Init], self)

        # past the guards above the agent is necessarily uninitialized
        uninit_self = cast("Agent[T.Uninit]", self)
        self.extension_loader.apply(uninit_self)

        if self.config.model.name == "":
            self.config.model._assign_primary_model(self.openai_client)

        _warn_auto_confirm_once(uninit_self)

        self.display.bind(self)
        self.display_event(AgentBindEvent())

        self.workspace.prepare()

        self.compactor.install(self.hooks)

        initialized_self = self._cast_self(_Init)
        self.hooks.after_initialize.invoke(HookArgs.AfterInitializeArgs(agent=initialized_self))
        self.sync_project_instructions()
        return initialized_self

    @staticmethod
    def is_initialized(agent: Agent[T.Any]) -> TypeGuard[Agent[T.Init]]:
        """Type guard: True when the agent is initialized (and not finalized).

        Stands as a staticmethod (call as Agent.is_initialized(agent)) because Pylance only
        accepts user-defined TypeGuards with at least one explicit parameter.
        """
        return agent._lifecycle.v == T.Init.v

    @staticmethod
    def is_finalized(agent: Agent[T.Any]) -> TypeGuard[Agent[T.Final]]:
        """Type guard: True when the agent has been finalized and must not be used further."""
        return agent._lifecycle.v == T.Final.v

    @staticmethod
    def inherit(
        parent_agent: Agent[T.Any], 
        share_workspace: bool = True,
        share_display: bool = True,
        copy_toolbox: bool = True,
        copy_command: bool = True,
        copy_conversation: bool = False,
        span_snapshot: Optional[SpanSnapshot] = None,
        ) -> "Agent[T.Uninit]":
        """
        Create a new agent that inherits the configuration and state from the parent agent.
        The default behavior is mostly that of the default sub-agent getter
        """
        new_agent = Agent(
            identifier=(new_id := secrets.token_hex(8)),
            name=f"{parent_agent.name}-child-{new_id[:8]}",
            display=parent_agent.display if share_display else NullDisplay(),

            # auto inherit
            config = parent_agent.config.clone(),
            api_call_semaphore=parent_agent.api_call_semaphore,
            extension_loader=parent_agent.extension_loader,
            cancel_event=parent_agent.cancel_event.derive(),
            span=SpanContext(parent=parent_agent.span if span_snapshot is None else span_snapshot),
        )
        # share one client (and its connection pool) once built
        new_agent._openai_client = parent_agent._openai_client
        if share_workspace:
            # share the whole on-disk footprint: same workdir and same (lazy) tempdir
            new_agent.workspace = parent_agent.workspace
        if copy_toolbox:    
            new_agent.toolbox = parent_agent.toolbox.clone()
        if copy_command:
            new_agent.command = parent_agent.command.clone()
        if copy_conversation:
            new_agent.conversation.messages = parent_agent.conversation.messages.copy()
        return new_agent

    def sync_project_instructions(self) -> None:
        if not self.config.load_project_instructions:
            self.conversation.set_system_persistent_section(AGENTS_SECTION, "")
            return

        name_varients = ["AGENTS.md", "Agents.md", "agents.md"]
        path = next(
            (self.workspace.workdir / name for name in name_varients if (self.workspace.workdir / name).exists()), 
            self.workspace.workdir / "AGENTS.md"
            )

        try:
            content = path.read_text(encoding="utf-8")
        except FileNotFoundError:
            content = ""
        self.conversation.set_system_persistent_section(
            AGENTS_SECTION, f"## Project instructions ({path.name})\n\n{content}" if content.strip() else ""
        )
    
    @overload
    @except_safe
    def execute[T: BaseModel](
        self: Agent[Agent.T.Init], schema: type[T],  # explicit Agent.T: method typevar T shadows the module alias
        max_iterations: int | None = None, 
        context: Any = None
    ) -> T: ...
    @overload
    @except_safe
    def execute(
        self: Agent[T.Init], schema: None = None, 
        max_iterations: int | None = None, 
        context: Any = None
    ) -> str: ...
    @except_safe
    def execute(
        self: Agent[T.Init], schema: Optional[type[BaseModel]] = None,
        max_iterations: int | None = None,
        context: Any = None
        ):
        if max_iterations is None:
            max_iterations = env_defaults().max_execution_iterations
        if not Agent.is_initialized(self):
            raise RuntimeError(f"Agent '{self.name}' is not initialized. Call agent.initialize() or use 'with agent:'.")

        self.sync_project_instructions()
        try:
            with self.run_scope(), self.span.execution_scope(uuid.uuid4().hex):
                return execution_loop(ExecutionLoopParams(
                    agent=self, schema=schema, max_iterations=max_iterations, context_value=context
                ))
        except CancelledError as e:
            self.display_error(e.reason)
            raise
        finally:
            self.sync_project_instructions()
            self.api_call_semaphore.clear_warm(self.identifier)

    def system[AliveT: Agent[T.Alive]](self: AliveT, content: str) -> AliveT:
        self.conversation.set_system_message_content(content)
        return self

    def instruct[AliveT: Agent[T.Alive]](
        self: AliveT,
        instruction: str,
        images: Sequence[str | Image] | None = None,
        _emit_event: bool = True,   # TODO: make this public?
    ) -> AliveT:
        self.conversation.add_user_message(instruction, images=images)
        if _emit_event:
            self.display_event(UserMessageEvent.from_inputs(instruction, images=images))
        return self
    
    @except_safe
    def execute_command(self: "Agent[T.Init]", command_name: str, arguments: Optional[str] = None):
        command = self.command.get(command_name)
        self.display_event(UserCommandEvent(name=command_name, arguments=arguments))
        if command is None:
            raise ValueError(f"Unknown command: {command_name}")
        hook_args = HookArgs.CommandArgs(
            agent=self,
            command=command,
            arguments=shlex.split(arguments or "")
        )
        self.hooks.before_command.invoke(hook_args)
        with self.run_scope():
            result = command.invoke(self, hook_args.arguments)
        self.hooks.after_command.invoke(hook_args)
        return result

    def __enter__(self: "Agent[T.Uninit]") -> "Agent[T.Init]":
        # any state: entering an already-initialized agent (e.g. a configured one returned
        # by a sub-agent getter) is fine because initialize() is runtime-idempotent.
        return self.initialize()
    
    def __exit__(self: Agent[T.Alive], exc_type, exc_value, traceback):
        if Agent.is_initialized(self):
            self.finalize()
    
    def finalize(self: Agent[T.Any]) -> Agent[T.Final]:
        """
        Finalize the agent, 
        while it accepts any lifecycle state, 
        it is a no-op on an agent that is already finalized or was never initialized.

        Must rebind on call for proper type-level state, like initialize().
        """
        if Agent.is_finalized(self):
            return self
        if not Agent.is_initialized(self):
            return self._cast_self(_Final)
        self.hooks.before_finalize.invoke(HookArgs.BeforeFinalizeArgs(agent=self))
        self.display.unbind(self)
        self.cancel(force=True)
        self.display_event(AgentUnbindEvent())
        return self._cast_self(_Final)

    @staticmethod
    def _finalize(agent_ref: "weakref.ref"):
        # weakref callback: the agent's state is unknown at GC time
        if (agent := agent_ref()) is not None and Agent.is_initialized(agent):
            agent.finalize()
