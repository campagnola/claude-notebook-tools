# nbtools IDE Bridge

A tiny, zero-dependency VS Code extension that lets the **notebook-tools MCP
server** (`agent_helpers/nbtools_mcp.py`) apply edits to **live notebooks open
in VS Code** instead of writing the `.ipynb` on disk behind the editor's back.

## The problem it solves

When a notebook has unsaved changes — most commonly just **outputs from a
cell you ran** — VS Code will **not** auto-reload the file when something else
(the MCP server) modifies it on disk. It keeps the dirty in-memory buffer and
defers to a save-time conflict, which makes it easy to silently clobber the
MCP's on-disk edit when you next save.

VS Code *does* auto-reload externally changed files when the buffer is **clean**
— so the entire problem is the dirty-from-outputs state.

## How it fixes it

Instead of racing on the file, the MCP both **reads and writes the live
`NotebookDocument`** via the VS Code API. Reads (`/read`) return the live buffer
— including your unsaved edits — so the caller always sees current content.
Writes are applied to the live document and **left unsaved**: saving is entirely
up to you. Nothing depends on disk being in sync, so there is no disk-vs-buffer
divergence to resolve.

Because reads return the live buffer, editing a cell is fine whether or not it
has unsaved changes. There is intentionally **no conflict guard** — the safety
contract is simply that the caller reads a cell immediately before replacing it,
so it never overwrites content it has not just seen. Editing the live document
preserves your other unsaved edits; only the targeted cell changes.

## Discovery & security

On startup the extension:

- starts an HTTP server bound to **127.0.0.1** on an ephemeral port,
- writes a lock file at `~/.claude/nbtools-ide/<port>.lock` containing
  `{ port, token, pid, workspaceFolders, ideName, openNotebooks }`,
- shows a status-bar item `notebook ↔ :PORT` (click it for status).

The lock directory is `~/.claude/nbtools-ide/` by default. It can be overridden
with the `NBTOOLS_IDE_DIR` environment variable — but this is the sole rendezvous
point between the extension and the MCP, so if you override it you must set the
**same** value in the environment of both the VS Code process and the MCP server
process (they are launched independently, so the variable does not propagate
automatically). The default requires no configuration and is portable, since
Claude Code creates `~/.claude` on every machine.

The MCP scans that directory, matches a notebook path against a window's
`workspaceFolders`, and calls the server. Every request must carry the matching
`token` in the `x-nbtools-token` header. The lock file is removed on deactivate;
stale locks (dead ports / dead PIDs) are reaped on activation and otherwise
ignored by the MCP.

Each VS Code window runs its own extension host, hence its own port/lock — the
MCP picks the window that actually has the target notebook **open**.

## HTTP API (localhost only, token-gated)

| Method | Path      | Body                                         | Result |
|--------|-----------|----------------------------------------------|--------|
| GET    | `/status` | —                                            | `{ ok, ideName, pid, workspaceFolders, openNotebooks }` |
| POST   | `/read`   | `{ notebook }`                               | `{ ok, cells:[{ index, kind, languageId, source, executionCount, outputs }] }` |
| POST   | `/set`    | `{ notebook, cellIdx, newSource }`           | `{ ok, cellCount, cellType }` or `{ ok:false, reason }` |
| POST   | `/insert` | `{ notebook, insertAt, source, cellType }`   | `{ ok, insertedAt, cellCount }` |
| POST   | `/delete` | `{ notebook, indices:[…] }`                  | `{ ok, deleted, cellCount }` |

`/read` returns the LIVE editor state (including unsaved edits) so the MCP's read
tools never operate on a stale disk snapshot. Writes are applied to the live
document and left unsaved.

`reason` values: `not_open`, `out_of_range`, `apply_failed`, `exception`.

## Install

No build step and no npm dependencies — it's plain JavaScript using only Node
built-ins and the `vscode` API. After any install method, run **Developer:
Reload Window** (or restart VS Code) and confirm the `notebook ↔ :PORT` item
appears in the status bar.

**Local development** — symlink (or copy) this directory into the VS Code
extensions dir. Point it at wherever you cloned the repo; do not assume any
particular location:

```bash
ln -s "$PWD" ~/.vscode/extensions/nbtools-ide-bridge   # from this directory
```

**Redistribution** — package it as a `.vsix` and install that; the file then
lands in VS Code's own versioned extensions dir, so nothing depends on the
source location:

```bash
npx @vscode/vsce package                 # produces nbtools-ide-bridge-<ver>.vsix
code --install-extension nbtools-ide-bridge-*.vsix
```

(Publishing to the Marketplace / Open VSX follows the same `vsce` workflow.) The
extension has no dependency on where the notebook-tools MCP server lives — the
two find each other only through the lock directory described under
**Discovery & security** above.
