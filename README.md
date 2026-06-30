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

Cell index specs accept: `"3"`, `"0,2,5"`, `"3-7"`, or mixed `"0,3-5,9"`.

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
