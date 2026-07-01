# notebook-tools-mcp

MCP server exposing Jupyter notebook read/edit tools for Claude Code and other MCP clients.

## Tools

| Tool | Description |
|------|-------------|
| `nb_list` | List all cells with index, type, line count, output count, and preview |
| `nb_view` | View notebook as a single Python file with `# %% [N]` cell markers |
| `nb_get_contents` | Get source code of specific cells by index |
| `nb_get_outputs` | Get outputs of specific cells (images/blobs stripped) |
| `nb_search` | Regex search across cell sources and outputs |
| `nb_set` | Replace a cell's source (clears outputs) |
| `nb_insert` | Insert a new code or markdown cell |
| `nb_delete` | Delete one or more cells |
| `nb_metadata` | Read/edit notebook- or cell-level metadata (e.g. prune stale `widgets` state) |
| `nb_size` | Break down a notebook's byte usage to find bloat (outputs, attachments, widgets) |
| `nb_ide_status` | Report whether the optional VS Code IDE bridge is connected for a notebook |

Cell index specs accept: `"3"`, `"0,2,5"`, `"3-7"`, or mixed `"0,3-5,9"`.

## VS Code IDE bridge (optional)

By default the edit tools write the `.ipynb` on disk. That is a problem when the
notebook is **open in VS Code**: an editor holding unsaved changes (e.g. cell
outputs from a run) will not auto-reload an externally modified file, so a disk
write can be silently clobbered on the next save.

The optional **nbtools IDE Bridge** VS Code extension (source in
[`vscode-extension/`](vscode-extension/)) fixes this. When a notebook is open in
a window running the bridge, the tools **read and write the live notebook
document** through the VS Code API instead of touching disk:

- **Reads** (`nb_get_contents`, `nb_view`, `nb_list`, `nb_get_outputs`,
  `nb_search`) return the live buffer — including unsaved edits — tagged
  `[live: …]`.
- **Writes** (`nb_set`, `nb_insert`, `nb_delete`) are applied to the live
  document and **left unsaved**; saving is left entirely to the user.
- There is **no conflict guard**: editing a cell is allowed whether or not it
  has unsaved changes. The safety contract is simply *read the target cell
  immediately before replacing it*, so a write never overwrites unseen content.

When no bridge has the notebook open, the tools fall back to writing disk and
say so in their return string (with a reminder to reload if the file is open
elsewhere). `nb_ide_status` reports connectivity. See
[`vscode-extension/README.md`](vscode-extension/README.md) for how it works,
the HTTP protocol, and install instructions.

## Installation

```bash
pip install notebook-tools-mcp
# or
uv tool install notebook-tools-mcp
```

## Claude Code setup

Add to `~/.claude/.claude.json` (global) or `.claude.json` (project):

```json
{
  "mcpServers": {
    "notebook-tools": {
      "type": "stdio",
      "command": "uvx",
      "args": ["notebook-tools-mcp"]
    }
  }
}
```

Or if installed in a specific environment:

```json
{
  "mcpServers": {
    "notebook-tools": {
      "type": "stdio",
      "command": "notebook-tools-mcp"
    }
  }
}
```
