"""Lires tools (registered on /lires) and the system instructions loaded with them."""
from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Literal

from xun import ToolCallContext  # type: ignore[import-untyped]

from .client import Lires, SearchBy, SortBy, brief, connect

if TYPE_CHECKING:
    from xun import Agent

SYSTEM_PROMPT = """\
## Lires literature library

You are connected to a Lires server, a self-hosted research literature manager.
Entries are identified by `uuid` and carry bibtex metadata, tags, an optional
document, a markdown note, and misc files that the note references as
`./misc/<fname>`.

Start from `lires_search`, then operate by uuid; tool docs carry the details.
Sensitive operations are guarded — the tool asks the user for confirmation when
called; if declined, stop and report instead of retrying.
"""


def _save_bytes(data: bytes, file_path: str) -> dict[str, Any]:
    dst = Path(file_path).expanduser()
    if dst.exists():
        raise ValueError(f"{dst} already exists; choose another path")
    dst.write_bytes(data)
    return {"saved": str(dst), "size": len(data)}


def make_tools(data_dir: Path) -> list[Callable[..., dict[str, Any]]]:
    def client() -> Lires:
        return connect(data_dir)

    def confirm(agent: Agent[Agent.T.Init], prompt: str, message: str) -> None:
        outcome = agent.get_confirm(prompt, message=message, default=False, skip_auto_confirm=True)
        if not outcome.choice:
            raise ValueError(f"Declined by user: {prompt}")

    def lires_search(
        query: str = "",
        tags: list[str] | None = None,
        search_by: SearchBy = "title",
        sort_by: SortBy = "time_import",
        max_results: int = 20,
    ) -> dict[str, Any]:
        """Search and filter library entries; returns compact summaries (uuid, title,
        authors, year, publication, tags, has_file, url, note/abstract status) to work on.

        - query: matched against the field named by search_by; empty means no text filter.
        - search_by: 'title' | 'publication' | 'note' match query as a case-insensitive
          substring; 'author' matches one author exactly after normalization (case and
          hyphen insensitive: 'John Smith' = 'smith, john'); 'year' takes a year
          ('2024') or a range ('2020-2023', start inclusive, end exclusive); 'uuid'
          matches uuid prefixes; 'feature' is semantic similarity (returned entries
          then carry similarity scores).
        - tags: an entry must match ALL given tags (AND). A tag matches itself and its
          descendants in the hierarchy (tags are '->' separated, e.g. 'course->ml'),
          so filtering by a parent also covers its children.
        - sort_by: 'title' | 'year' | 'time_import' | 'time_modify' | 'last_read'.
        - max_results: caps how many entries are returned.

        Empty query with tags lists entries by tag; empty query without tags lists
        everything. Use lires_get_entry for full details of a result."""
        lrs = client()
        res = lrs.search(tags or [], search_by, query, sort_by, max_results)
        uids: list[str] = res["uids"]
        out: dict[str, Any] = {
            "total": len(uids),
            "entries": [brief(s) for s in lrs.summaries(uids[:max_results])],
        }
        if scores := res.get("scores"):
            out["scores"] = scores[:max_results]
        return out

    def lires_get_entry(
        uuid: str,
        fields: list[Literal["note", "abstract", "misc"]] | None = None,
    ) -> dict[str, Any]:
        """Get one entry in detail: always the full summary including bibtex, plus
        the parts named by `fields` — 'note', 'abstract', 'misc' (misc file names);
        omit `fields` for all of them. The note is markdown; misc files are
        referenced inside it as ./misc/<fname>."""
        lrs = client()
        detail: dict[str, Any] = dict(lrs.summary(uuid))
        wanted: Sequence[str] = fields if fields is not None else ["note", "abstract", "misc"]
        if "note" in wanted:
            detail["note"] = lrs.note(uuid)
        if "abstract" in wanted:
            try:
                detail["abstract"] = lrs.abstract(uuid)
            except Exception:
                detail["abstract"] = ""
        if "misc" in wanted:
            detail["misc_files"] = lrs.misc_list(uuid)
        return detail

    def lires_add_entry(
        bibtex: str,
        tags: list[str],
        url: str = "",
    ) -> dict[str, Any]:
        """Create a new entry and return its summary (uuid inside). Needs valid
        bibtex (at least title, year and authors; nbib/endnote imports are converted
        by the server); `url` may be '' when there is no web link. Tags are used as
        given — tags that do not exist yet are created. An entry whose title+year
        duplicates an existing one is rejected (409). No confirmation is asked."""
        lrs = client()
        return brief(lrs.set_entry(None, bibtex, tags, url))

    def lires_update_entry(
        uuid: str,
        bibtex: str | None = None,
        tags: list[str] | None = None,
        url: str | None = None,
        ctx: ToolCallContext = ToolCallContext._dummy(),
    ) -> dict[str, Any]:
        """Update bibtex / tags / url of an entry; only the fields given are changed,
        at least one is required. Changing `tags` REPLACES the entry's tag list and
        asks the user for confirmation first (the prompt shows old -> new, and flags
        tags that would be created); updating bibtex/url alone does not ask.
        Returns the updated summary."""
        lrs = client()
        if bibtex is None and tags is None and url is None:
            raise ValueError("nothing to update: give bibtex, tags or url")
        if tags is not None:
            old_tags = lrs.summary(uuid).get("tags") or []
            fresh = [t for t in tags if t not in set(lrs.tags())]
            confirm(ctx.agent, f"Change the tags of entry {uuid}?",
                    f"{' -> '.join([str(old_tags), str(tags)])}."
                    + (f" New global tag(s) will be created: {fresh}." if fresh else ""))
        return brief(lrs.set_entry(uuid, bibtex, tags, url))

    def lires_delete_entry(
        uuid: str,
        ctx: ToolCallContext = ToolCallContext._dummy(),
    ) -> dict[str, Any]:
        """Delete an entry together with its document, note and misc files.
        Asks the user for confirmation."""
        lrs = client()
        summary = lrs.summary(uuid)
        confirm(ctx.agent, f"Delete entry '{summary.get('title')}' [{uuid}]?",
                "The entry, its document, note and all misc files are removed permanently.")
        lrs.delete_entry(uuid)
        return {"deleted": uuid}

    def lires_upload_document(
        uuid: str,
        file_path: str,
        ctx: ToolCallContext = ToolCallContext._dummy(),
    ) -> dict[str, Any]:
        """Upload a local file (pdf/html) as an entry's document; returns the updated
        summary. The first upload does not ask; replacing an existing document asks
        the user for confirmation (the server cannot overwrite in place, so the old
        file is deleted first)."""
        lrs = client()
        summary = lrs.summary(uuid)
        replace = bool(summary.get("has_file"))
        if replace:
            confirm(ctx.agent, f"Replace the document of '{summary.get('title')}' [{uuid}]?",
                    "The current document will be deleted and the new file uploaded.")
        return brief(lrs.upload_document(uuid, file_path, replace=replace))

    def lires_delete_document(
        uuid: str,
        ctx: ToolCallContext = ToolCallContext._dummy(),
    ) -> dict[str, Any]:
        """Delete an entry's document (the entry itself stays). Asks the user for
        confirmation. Returns the updated summary."""
        lrs = client()
        if not lrs.summary(uuid).get("has_file"):
            raise ValueError("The entry has no document")
        confirm(ctx.agent, f"Delete the document of entry {uuid}?",
                "The document file is removed permanently; the entry stays.")
        return brief(lrs.delete_document(uuid))

    def lires_download_document(uuid: str, file_path: str) -> dict[str, Any]:
        """Download an entry's document (pdf/html) to a local file. Fails when the
        entry has no document or the path already exists."""
        lrs = client()
        if not lrs.summary(uuid).get("has_file"):
            raise ValueError("The entry has no document")
        return _save_bytes(lrs.document_bytes(uuid), file_path)

    def lires_set_note(
        uuid: str,
        content: str,
        ctx: ToolCallContext = ToolCallContext._dummy(),
    ) -> dict[str, Any]:
        """Replace an entry's markdown note with `content`. When the current note is
        not empty this asks the user for confirmation; to append, get the note first
        (lires_get_entry with fields=['note']) and set the combined content.

        Link syntax — how the Lires web UI resolves them:
        - ./misc/<fname>: this entry's misc file, in image or link position, e.g.
          ![fig](./misc/ab12cd34.png). <fname> must be the exact stored name from
          lires_upload_misc / lires_list_misc — never guess it.
        - ${doc}#<fragment>: this entry's own document, e.g. [pdf](${doc}#page=3).
        - otherwise standard markdown with absolute http(s) URLs (bare URLs
          auto-link). Other relative paths are not resolved — avoid them.

        A leading YAML front-matter block (--- ... ---) is stripped from the body.
        Its `links` key — a mapping of label to absolute URL — is rendered by the
        web UI as a LINKS panel, e.g.
        ---
        links:
          GitHub: https://github.com/example/repo
        ---
        Other front-matter keys are shown as plain text only."""
        lrs = client()
        old = lrs.note(uuid)
        if old.strip():
            confirm(ctx.agent, f"Overwrite the note of entry {uuid}?",
                    f"The current note ({len(old)} chars) will be replaced permanently.")
        lrs.set_note(uuid, content)
        return {"updated": uuid, "length": len(content)}

    def lires_set_abstract(
        uuid: str,
        content: str,
        ctx: ToolCallContext = ToolCallContext._dummy(),
    ) -> dict[str, Any]:
        """Replace the abstract of an entry. 
        Overwriting a non-empty abstract asks the user for confirmation. 
        To read: lires_get_entry with fields=['abstract']."""
        lrs = client()
        try:
            old = lrs.abstract(uuid)
        except Exception:
            old = ""
        if old.strip():
            confirm(ctx.agent, f"Overwrite the abstract of entry {uuid}?",
                    f"The current abstract ({len(old)} chars) will be replaced permanently.")
        lrs.set_abstract(uuid, content)
        return {"updated": uuid, "length": len(content)}

    def lires_list_misc(uuid: str) -> dict[str, Any]:
        """List an entry's misc files (figures, data, ...), each with the note
        reference to use for it: {'fname': stored name, 'ref': './misc/<fname>'}."""
        return {"files": [{"fname": f, "ref": f"./misc/{f}"} for f in client().misc_list(uuid)]}

    def lires_upload_misc(uuid: str, file_path: str) -> dict[str, Any]:
        """Upload a local file as a misc file of an entry (no confirmation). The
        server assigns the stored name and returns {'fname', 'ref'}; reference it
        in the entry's note as the returned ref, e.g. ./misc/ab12cd34.png."""
        stored = client().misc_upload(uuid, file_path)
        return {"fname": stored, "ref": f"./misc/{stored}"}

    def lires_read_misc(uuid: str, fname: str) -> dict[str, Any]:
        """Return the text content of a text-like misc file (.txt/.md/.csv/.json/...).
        Binary files (images, pdf) cannot be read; use lires_list_misc for names."""
        return {"fname": fname, "content": client().misc_read(uuid, fname)}

    def lires_download_misc(uuid: str, fname: str, file_path: str) -> dict[str, Any]:
        """Download a misc file to a local path — for binary files (images, pdf)
        that lires_read_misc cannot return as text. Fails if the path exists."""
        return _save_bytes(client().misc_bytes(uuid, fname), file_path)

    def lires_delete_misc(
        uuid: str,
        fname: str,
        ctx: ToolCallContext = ToolCallContext._dummy(),
    ) -> dict[str, Any]:
        """Delete a misc file of an entry. Asks the user for confirmation; notes
        referencing it will break."""
        lrs = client()
        if fname not in lrs.misc_list(uuid):
            raise ValueError(f"'{fname}' is not a misc file of entry {uuid}")
        confirm(ctx.agent, f"Delete misc file '{fname}'?",
                "The file is removed permanently; notes referencing it will break.")
        lrs.misc_delete(uuid, fname)
        return {"deleted": fname}

    def lires_list_tags() -> dict[str, Any]:
        """List all tags in the library. Tags are hierarchical ('->' separated);
        filtering by a parent matches its children. Read-only: tags change only per
        entry, via lires_update_entry."""
        return {"tags": client().tags()}

    return [
        lires_search, lires_get_entry, lires_add_entry, lires_update_entry, lires_delete_entry,
        lires_upload_document, lires_delete_document, lires_download_document, lires_set_note,
        lires_set_abstract,
        lires_list_misc, lires_upload_misc, lires_read_misc, lires_download_misc, lires_delete_misc,
        lires_list_tags,
    ]