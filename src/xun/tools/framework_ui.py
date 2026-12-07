from typing import Callable, TypedDict, cast

from ..core.toolcall import tool_attr
from ..core.types import ConclusiveToolResult, JsonType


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
    )


def expose_ui_tools() -> list[Callable]:
    return [framework_respond_with_ui]
