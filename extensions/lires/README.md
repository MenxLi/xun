# xun-lires extension

Connect xun to a [Lires](https://github.com/MenxLi/Lires) server: search, browse and
manage your research literature library from the agent.

## Install

Copy this `lires/` folder into `{XUN_HOME}/extensions/` (e.g. `~/.xun/extensions/lires/`).
Requires the `Lires` Python package (`pip install Lires`) in the same environment as xun.

## Commands

| Command | Effect |
|---|---|
| `/lires` | Load the Lires tools and system instructions into the current agent (idempotent). |
| `/lires-login <endpoint> <username> <password>` | Verify the credentials against the server and save them to the extension data dir (`{XUN_HOME}/extension_data/lires/data_v_1/config.json`, mode 600). The login is global: every agent and session of this xun home shares it. |

Tools are only registered after `/lires` runs, so agents stay lean by default.

Credentials can also come from, in priority order:

1. the saved login file above;
2. environment variables `LIRES_ENDPOINT` + `LIRES_KEY` (token), or
   `LIRES_ENDPOINT` + `LIRES_USERNAME` + `LIRES_PASSWORD`.

TLS certificates are verified by default. For servers with a private CA or an
incomplete chain, either fix the server (serve the full chain) or install its CA
locally; as a last resort `LIRES_VERIFY_SSL=false` disables verification.

## Tools (loaded by /lires)

One tool per operation; required parameters are enforced by the tool schema.

| Tool | Purpose |
|---|---|
| `lires_search` | Search/filter entries: title/publication/note (substring), author (normalized exact), year (or range), uuid prefix, or semantic `feature`. An entry must match ALL given tags; a tag matches itself and its `->` descendants. |
| `lires_get_entry` | Full details of one entry: summary+bibtex always, `fields` (note/abstract/misc) narrows the extras. |
| `lires_add_entry` | Create an entry (valid bibtex + tags; duplicate title+year is rejected). Never confirms. |
| `lires_update_entry` | Change bibtex / tags / url of an entry. Tag changes ask for confirmation. |
| `lires_delete_entry` | Delete an entry with its document, note and misc files. Asks for confirmation. |
| `lires_upload_document` | Upload a pdf/html as an entry's document; replacing an existing one asks for confirmation. |
| `lires_delete_document` | Delete an entry's document. Asks for confirmation. |
| `lires_download_document` | Download an entry's document to a local file. |
| `lires_set_note` | Replace an entry's markdown note; overwriting a non-empty note asks for confirmation. To append: get first, then set the combined content. |
| `lires_set_abstract` | Replace an entry's abstract (usually AI-generated); overwriting a non-empty one asks for confirmation. |
| `lires_list_misc` | List an entry's misc files with their `./misc/<fname>` note references. |
| `lires_upload_misc` | Upload a local file as a misc file; returns the stored `fname` and `ref`. Never confirms. |
| `lires_read_misc` | Read the text content of a text-like misc file. |
| `lires_download_misc` | Download a misc file (e.g. binary images) to a local path. |
| `lires_delete_misc` | Delete a misc file. Asks for confirmation. |
| `lires_list_tags` | List all tags (read-only). There is no global tag management; tags change only per entry via `lires_update_entry`. |

## Links in notes

The web UI preprocesses every note before rendering it (md-editor-v3 / markdown-it):

- `./misc/<fname>` — rewritten to this entry's misc file URL
  (`{server}/misc/<uuid>?...&fname=<fname>`), usable in image or link position:
  `![fig](./misc/ab12cd34.png)`, `[data](./misc/8da66590.csv)`. Misc files are
  stored under server-assigned names; `lires_upload_misc` returns the ready `ref`
  and `lires_list_misc` shows all of them — never guess a name. Deleting a misc
  file breaks notes referencing it, so it asks for confirmation.
- `${doc}#<fragment>` — rewritten to the entry's own document URL, e.g.
  `[pdf](${doc}#page=3)`.
- Everything else is standard markdown with absolute http(s) URLs (bare URLs
  auto-link). Any other relative path is **not** resolved — avoid it.
- A leading YAML front-matter block (`--- ... ---`) is stripped from the body.
  Its `links` key — a mapping of label to absolute URL — is rendered as a LINKS
  panel by the web UI; other keys show as plain text:

  ```yaml
  ---
  links:
    GitHub: https://github.com/example/repo
  ---
  ```

## Confirmation policy

Sensitive operations always ask the user (even when xun's `auto_confirm` is on):

- deleting an entry, a document, or a misc file;
- overwriting a non-empty note or replacing an existing document;
- **any tag change of an existing entry** (adding or removing tags).

Never confirmed: adding an entry (its tags included, even tags that do not exist
yet), the first document upload of an entry, misc uploads, and all read operations.
If a confirmation is declined, the agent stops that operation.