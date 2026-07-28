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
[`vscode-extension/README.md`](vscode-extension/README.md) for the HTTP
protocol and internal design.

## Setup

### Step 1 — Register with Claude Code

`uvx` runs the package in an auto-managed isolated environment with no separate
install step. Register the server globally (all projects) with:

```bash
claude mcp add notebook-tools -s user -- uvx notebook-tools-mcp
```

Omit `-s user` to register for the current project only. Verify it's reachable:

```bash
claude mcp get notebook-tools
```

### Step 2 — Install the VS Code extension (optional)

The **nbtools IDE Bridge** extension lets the MCP server read and write
notebooks that are open in VS Code without touching disk. See
[VS Code IDE bridge](#vs-code-ide-bridge-optional) above for why this matters.

A pre-built `nbtools-ide-bridge-*.vsix` is included in this repo. Install it:

```bash
code --install-extension /path/to/notebook-tools-mcp/nbtools-ide-bridge-0.1.0.vsix
```

Alternatively, from within VS Code: **Extensions** panel → **...** (More Actions)
→ **Install from VSIX…** → select the file.

After installation, run **Developer: Reload Window** from the command palette. A
`notebook ↔ :<port>` item in the status bar confirms the bridge is running.
