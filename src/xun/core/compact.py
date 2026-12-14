"""
Conversation compaction. 
`CompactorAbstract` is the agent component wired into `hooks` by `initialize()`;
`AutoCompactor` is the default strategy. `config.auto_compact.enabled` is the off switch.
"""
from __future__ import annotations
from abc import ABC, abstractmethod
from dataclasses import asdict, dataclass, fields, replace
from enum import Enum, auto
from typing import TYPE_CHECKING, Any, Optional, Self, cast

from .types import CancelledError, FromJson, JsonType, ToJson
from .conversation_message import AbstractMessage, SystemPrompt

if TYPE_CHECKING:
    from .agent import Agent
    from .hooks import HookArgs, Hooks

CONDENSE_PROMPT = """\
Condense the conversation above into a compact, structured summary that preserves all critical context for seamless continuation.
Your output will be used as a system message to inform the assistant of the conversation history, so it should be concise yet comprehensive enough for the assistant to understand the context and continue the conversation without losing important information.

RULES:
- PRESERVE SYSTEM MESSAGES: If any `system` role messages exist in the history, extract and include their key instructions/constraints in the "System Context" section. 
- PRESERVE: user goals, explicit preferences, factual claims, decisions made, pending tasks, open questions, and any constraints or rules established.
- DISCARD: greetings, small talk, filler, repeated statements, and conversational noise.
- GROUP by topic if it improves clarity, but maintain logical flow.
- Keep the summary as concise as possible while preserving all critical context; do not omit important details to meet a fixed token limit.
- OUTPUT in markdown format with the following field, do not add any other extra comment or explanation:

SCHEMA (in markdown format):
- system_context: key instructions or constraints from system messages (if any)
- overview: 1-2 sentence high-level summary of conversation purpose & current state
- key_facts: list of important facts mentioned
- user_preferences: list of user preferences
- decisions: list of decisions made
- pending_tasks: list of pending tasks
- open_questions: list of open questions
- tone_context: brief note on communication style or constraints (e.g., "formal", "prefers bullet points", "avoid technical jargon")
"""

ESCALATION_RATIO = 0.95
"""Token estimate must fall under this fraction of the threshold to count as progress."""

@dataclass
class CompactionCounter(ToJson, FromJson):
    """Cadence counters for auto-compaction: escalate to a summary after enough
    cheap tool-call rounds; a summary resets the tool round count."""
    tool_rounds: int = 0
    summary_rounds: int = 0

    def to_json(self) -> dict[str, JsonType]:
        return asdict(self)

    @classmethod
    def from_json(cls, data: JsonType) -> Self:
        assert isinstance(data, dict), f"CompactionCounter payload must be a JSON object, got {type(data).__name__}"
        values = cast(dict[str, Any], {f.name: data[f.name] for f in fields(cls) if f.name in data})
        return cls(**values)

@dataclass(frozen=True)
class SummaryCompactResult:
    """Outcome of `Conversation.compact`. `reclaimed_fraction` is only meaningful when compacted."""

    class Status(Enum):
        COMPACTED = auto()
        NOTHING_TO_CONDENSE = auto()
        SUMMARIZE_FAILED = auto()

    status: Status
    message: str
    """Human-readable message describing the result"""
    reclaimed_fraction: float = 0.0

    @property
    def compacted(self) -> bool:
        return self.status is SummaryCompactResult.Status.COMPACTED

@dataclass(frozen=True)
class ToolCallCompactResult:
    """Outcome of `Conversation.compact_toolcall`."""
    reclaimed_count: int
    reclaimed_fraction: float

def compact_conversation(agent: "Agent[Agent.T.Init]", keep_recent: int | float = 0.3) -> SummaryCompactResult:
    """
    Condense conversation history via `Conversation.compact`,
    supplying the summarizer and logging.
    """
    from .agent import Agent

    agent.display_info("Condensing conversation history...")

    def summarize(messages: list[AbstractMessage]) -> Optional[str]:
        compactor = Agent.inherit(
            agent,
            share_display=False,
            copy_toolbox=False,
            copy_command=False,
        )
        compactor.config.auto_compact.enabled = False
        compactor.config.enable_extensions = False
        compactor.config.auto_confirm = True
        compactor.conversation.messages = [
            replace(m, persist_sections={}) if isinstance(m, SystemPrompt) and m.persist_sections else m
            for m in messages
        ]

        with compactor as ready:
            result = ready.instruct(CONDENSE_PROMPT, _emit_event=False).execute(max_iterations=1)
        if result.is_err():
            error = result.unwrap_err()
            agent.display_error(f"Failed to condense conversation history: {error.error}")
            return None
        summary = result.unwrap()
        if summary:
            agent.display_info(f"Conversation history condensed. (Summary chars: {len(summary)})")
            return summary
        else:
            # somehow may be ""...
            agent.display_error("Conversation history condensed but produced an empty summary.")
            return None

    r = agent.conversation.compact(summarize, keep_recent=keep_recent)
    if r.status is SummaryCompactResult.Status.NOTHING_TO_CONDENSE:
        agent.display_info(r.message)
    return r

class CompactorAbstract(ABC):
    """Token-budget component. Subclasses implement `auto_compact`."""

    def install(self, hooks: "Hooks") -> None:
        hooks.before_execution_step.add(self._on_before_execution_step)

    def _on_before_execution_step(self, args: "HookArgs.BeforeExecutionStepArgs") -> None:
        agent = args.agent
        try:
            self.auto_compact(agent)
        except CancelledError:
            raise
        except Exception as exc:
            # HookRegistry swallows hook exceptions, so log here to keep failures visible
            agent.display_error(f"Compaction hook failed: {exc}")

    @abstractmethod
    def auto_compact(self, agent: "Agent[Agent.T.Init]") -> None:
        """Called before every model call; compact the conversation if needed.
        Should respect the agent's auto-compaction configuration.
        """
        ...

@dataclass
class AutoCompactor(CompactorAbstract):
    """Cheap tool-call reclaims first, escalating to a full summary when needed."""

    escalation_rounds: int = 2
    """Cheap rounds before escalating to a summary."""
    max_retries: int = 2
    """Further full compactions allowed while the token estimate stays over the threshold."""
    toolcall_keep_max: int = 12
    """Maximum number of recent tool calls to keep during cheap compaction."""
    summary_keep_max: int | float = 0.3
    """Maximum number or fraction of recent messages to keep during summary compaction."""

    def auto_compact(self, agent: "Agent[Agent.T.Init]") -> None:
        self._auto_compact(agent, self.toolcall_keep_max, self.summary_keep_max, self.max_retries)

    def _auto_compact(
        self, 
        agent: "Agent[Agent.T.Init]", 
        toolcall_keep_max: int, 
        summary_keep_max: int | float, 
        remaining: int, 
        est_tokens: int | None = None,
    ) -> None:
        if not (ac := agent.config.auto_compact).enabled:
            return
        conv = agent.conversation
        # last real usage; compact() resets it to None, so recursion passes est_tokens as fallback
        tokens = conv.total_tokens if conv.total_tokens is not None else est_tokens
        if tokens is None or tokens <= ac.token_threshold:
            return

        # Cheap first: shrinking old tool results costs no API call. Escalate to a summary
        # once enough cheap rounds pile up, or when the reclaim did not sufficiently reduce the estimated token count.
        reclaimed = conv.compact_toolcall(keep_max = toolcall_keep_max)
        estimated_token_after_reclaim = int(tokens * (1 - reclaimed.reclaimed_fraction))
        agent.display_info(
            f"Last call used {tokens} tokens, over the auto-compact threshold "
            f"({ac.token_threshold}); compacted {reclaimed.reclaimed_count} tool calls, estimated tokens after reclaim: {estimated_token_after_reclaim:.0f}"
        )

        if (
            conv.compaction_counter.tool_rounds < self.escalation_rounds
            and estimated_token_after_reclaim <= ac.token_threshold * ESCALATION_RATIO
        ):
            return

        try:
            r = compact_conversation(agent, keep_recent = summary_keep_max)
            if not r.compacted:
                return  # compact_conversation already reported why
            if r.reclaimed_fraction <= 0:
                agent.display_error("Conversation compaction did not shrink the history; no further progress possible.")
                return
            if (et:=int(estimated_token_after_reclaim * (1 - r.reclaimed_fraction))) <= ac.token_threshold * ESCALATION_RATIO:
                return
            if remaining == 0:
                agent.display_error(f"Conversation still ~{et} tokens after compaction; no further progress possible.")
            else:
                agent.display_warning(f"Estimated tokens after full conversation compaction: {et}. Will auto-compact again.")
                next_toolcall_keep_max = toolcall_keep_max // 2
                next_summary_keep_max = summary_keep_max / 2 if isinstance(summary_keep_max, float) else summary_keep_max // 2
                self._auto_compact(agent, next_toolcall_keep_max, next_summary_keep_max, remaining - 1, est_tokens=et)
        except CancelledError:
            raise
        except Exception as exc:
            agent.display_error(f"Auto-compaction failed: {exc}")
