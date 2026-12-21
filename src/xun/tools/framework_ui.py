from typing import Callable, NotRequired, TypedDict, cast

from ..core.toolcall import tool_attr, ToolCallContext
from ..core.types import ConclusiveToolResult, JsonType
from .common import resolve_path


class UiPayload(TypedDict):
    html: str
    title: str


class UiMeta(TypedDict):
    """The meta schema of respond_with_ui; displays narrow to this."""
    ui: UiPayload


@tool_attr(name="respond_with_ui")
def framework_respond_with_ui(
    html: str,
    title: str = "",
) -> ConclusiveToolResult:
    """
    Deliver an interactive HTML UI as the final reply and end the turn.
    Prefer this tool when an interactive or visual presentation improves
    clarity or usability—such as comparisons, dashboards, charts, tables with
    filtering/sorting, multi-option pickers, forms, timelines, or structured
    reports. Skip it for brief conversational replies.

    Arguments:
    - `html`: self-contained HTML (may include inline `<style>`, `<script>`,
      and external CDN `<script>`/`<link>` tags). Rendered inline in the chat
      stream inside a sandboxed iframe; use normal flow layout and avoid
      page-centering wrappers unless centering is intentional.
    - `title`: optional short header title for the UI card.

    Host bridge available inside the iframe:
    - `window.xun.send(text)`: immediately send `text` as the user's next
      message to the agent (use for confirm buttons, multi-select lists, or
      form submissions).
    - `window.xun.draft(text)`: prefill the user's input box for review or
      editing before sending.
    - `window.xun.openFile(path)`: open a workspace file (or folder ending
      with `/`) in the host file preview panel.

    Theme CSS variables provided by the host:
    `--xun-bg`, `--xun-panel`, `--xun-fg`, `--xun-muted`, `--xun-border`,
    `--xun-accent`, `--xun-danger`.
    Keep layout compact and proportionate to an inline chat message—avoid
    oversized padding, hero-style spacing, or `min-height: 100vh`.

    When calling this tool, DO NOT repeat the reply in your message body.
    """
    if not html or not html.strip():
        raise ValueError("html must not be empty.")
    clean_title = title.strip()
    return ConclusiveToolResult(
        content=clean_title or "[UI]",
        meta=cast(dict[str, JsonType], UiMeta(ui={"html": html, "title": clean_title})),
    ).with_view("OK")


class ArtifactRef(TypedDict):
    path: str
    note: NotRequired[str]

class ArtifactRefOut(TypedDict):
    path: str
    dir: bool
    note: NotRequired[str]

class ArtifactMeta(TypedDict):
    """The meta schema of respond_with_artifacts; displays narrow to this."""
    artifacts: list[ArtifactRefOut]

@tool_attr(name="respond_with_artifacts")
def framework_respond_with_artifacts(
    ctx: ToolCallContext,
    content: str,
    artifacts: list[ArtifactRef],
) -> ConclusiveToolResult:
    """
    Deliver the final reply and end the turn.
    Call this as the last step of the task, whenever you need to deliver a reply with file references.

    Arguments:
    - `content`: the text reply shown to the user. It must be self-contained: mention the
      artifacts in the text itself, as if no file references were attached.
    - `artifacts`: files/folders you want to refer to, each with `path` (relative to the working
      directory) and an optional `note`. Whenever your reply involves files you produced, attach
      them here; this is display metadata that may be rendered for better visualization, never 
      a substitution for `content`.

    When calling this:
    - the tool arguments `content` is the message content to be delivered to the user.
    - DO NOT repeat the content in the body of your reply; it should be empty.

    If you just need to reply without attaching files, just end the turn without tool calls.
    """
    workdir = ctx.agent.workspace.workdir.resolve()
    refs: list[ArtifactRefOut] = []
    seen: set[str] = set()
    for ref in artifacts:
        resolved = resolve_path(ctx, ref["path"])
        if not resolved.in_workdir:
            raise ValueError(f"'{ref['path']}' is outside the working directory; report artifacts relative to it.")
        path = resolved.path.resolve()  # normalize for relative_to; ResolvedPath.path keeps '..' verbatim
        is_dir = path.is_dir()
        if not (is_dir or path.is_file()):
            raise ValueError(f"'{ref['path']}' does not exist or is not a file/folder.")
        rel = path.relative_to(workdir).as_posix()
        if rel in seen:
            continue
        seen.add(rel)
        out: ArtifactRefOut = {"path": rel, "dir": is_dir}
        if note := ref.get("note"):
            out["note"] = note
        refs.append(out)
    # TypedDicts are statically incompatible with dict[str, JsonType] (invariance);
    # the payload is plain JSON at runtime, so widen once here for the core transport
    return ConclusiveToolResult(content=content, meta=cast(dict[str, JsonType], ArtifactMeta(artifacts=refs))).with_view("OK")


def expose_ui_tools() -> list[Callable]:
    return [framework_respond_with_ui, framework_respond_with_artifacts]
