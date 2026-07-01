#!/usr/bin/env python3
"""MCP server exposing Jupyter notebook tools for Claude Code sessions."""

import json
import os
import re
import urllib.request
from pathlib import Path

from mcp.server.fastmcp import FastMCP

_SERVER_INSTRUCTIONS = """\
Jupyter notebook tools. Read with nb_list / nb_view / nb_get_contents /
nb_get_outputs / nb_search; edit with nb_set / nb_insert / nb_delete.

IDE-aware editing. The tools are aware of the optional "nbtools IDE Bridge"
VS Code extension. When a notebook is open in a VS Code window running the
bridge, edits are applied to the LIVE notebook document and left UNSAVED — the
user decides when to save; NEVER save the file for them. When no bridge has the
notebook open, edits are written to disk. Every write tool's RETURN STRING
states which path was taken:

  - "... IN VS CODE ..."  -> live document edited, left UNSAVED. Do not save it.
  - "... on disk ..."     -> written to disk. If the notebook is open in an
        editor without the bridge, reload it from disk to avoid overwriting the
        change on the editor's next save.

IDE-aware reading. When a notebook is open in the bridge, the READ tools
(nb_list, nb_view, nb_get_contents, nb_get_outputs, nb_search) return the LIVE
editor content — including the user's unsaved edits — prefixed with a
"[live: ...]" marker, NOT the disk file.

STRICT PRACTICE: nb_set replaces a cell's ENTIRE source, so ALWAYS read the
target cell (nb_get_contents / nb_view) IMMEDIATELY before writing and build
new_source from that live content. Editing a cell is fine whether or not it has
unsaved changes; the one safety rule is read-immediately-before-edit so you
never overwrite content you have not just seen. There is no disk-vs-editor
conflict guard — this discipline is what keeps edits correct.

Call nb_ide_status to check connectivity before a batch of edits. The bridge is
the "nbtools IDE Bridge" VS Code extension; it and this server rendezvous via
lock files in ~/.claude/nbtools-ide/ (override both sides with NBTOOLS_IDE_DIR)."""

mcp = FastMCP("notebook-tools", instructions=_SERVER_INSTRUCTIONS)

# ---------------------------------------------------------------------------
# VS Code "nbtools IDE Bridge" integration.
#
# The "nbtools IDE Bridge" VS Code extension advertises itself with a lock file
# per open VS Code window at
#   <lock-dir>/<port>.lock  ->  {port, token, workspaceFolders, ...}
# where <lock-dir> defaults to ~/.claude/nbtools-ide and can be overridden with
# the NBTOOLS_IDE_DIR env var (which must then be set for BOTH this server and
# the VS Code process). When a notebook is OPEN in such a window, write tools
# route the edit through the bridge so it is applied to the live document (and
# saved) instead of being written to disk behind the editor's back. The bridge
# refuses to overwrite a cell that has unsaved code edits, surfaced as a conflict.
# ---------------------------------------------------------------------------

_IDE_LOCK_DIR = Path(os.environ.get("NBTOOLS_IDE_DIR") or Path.home() / ".claude" / "nbtools-ide")


def _ide_call(info: dict, method: str, path: str, body=None, timeout: float = 8.0):
    """Call the bridge HTTP server. Raises on failure; returns parsed JSON."""
    url = f"http://127.0.0.1:{info['port']}{path}"
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("x-nbtools-token", info.get("token", ""))
    if data is not None:
        req.add_header("content-type", "application/json")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode())


def _discover_ide(notebook: str):
    """Find a live VS Code window for this notebook.

    Returns (info, is_open) for the best matching live bridge, or None if no
    reachable bridge owns this notebook's workspace. is_open is True when the
    notebook is currently open in that window (edits can be applied in-IDE).
    """
    path = os.path.abspath(notebook)
    if not _IDE_LOCK_DIR.is_dir():
        return None
    best = None
    for lock in _IDE_LOCK_DIR.glob("*.lock"):
        try:
            info = json.loads(lock.read_text())
        except Exception:
            continue
        folders = info.get("workspaceFolders") or []
        matched = [f for f in folders if path == f or path.startswith(os.path.join(f, ""))]
        if not matched:
            continue
        try:
            status = _ide_call(info, "GET", "/status", None, timeout=1.0)
        except Exception:
            continue  # stale lock / dead port
        if not status or not status.get("ok"):
            continue
        is_open = path in (status.get("openNotebooks") or [])
        score = max(len(f) for f in matched)
        cand = (info, is_open, score)
        # Prefer a window that has the file open; then the most specific workspace.
        if (
            best is None
            or (cand[1] and not best[1])
            or (cand[1] == best[1] and cand[2] > best[2])
        ):
            best = cand
    return (best[0], best[1]) if best else None


def _disk_suffix(disc) -> str:
    """Trailing note for a disk write, explaining whether a manual reload is needed."""
    if disc is None:
        return (
            "\n(Edited on DISK ONLY — no VS Code IDE bridge is connected. If this notebook is open "
            "in an editor, reload it from disk before editing there, or the editor may overwrite "
            "this change on its next save.)"
        )
    if not disc[1]:
        return "\n(Edited on disk; this notebook is not open in VS Code, so no reload is needed.)"
    return (
        "\n(⚠ Edited on disk only — the in-IDE edit could not be applied; reload this notebook from "
        "disk in VS Code before editing it there.)"
    )


def _to_src_list(text: str) -> list:
    """Convert plain text to nbformat source (list of lines, \\n-terminated except last)."""
    lines = text.split("\n")
    return [l + "\n" for l in lines[:-1]] + ([lines[-1]] if lines[-1] else [])


def _load_ide(notebook: str):
    """Return a notebook dict built from the LIVE VS Code document, or None.

    Only returns data when the notebook is open in a connected bridge; otherwise
    None so callers fall back to reading disk. This keeps reads consistent with
    the editor so an edit is never based on a stale disk snapshot.
    """
    disc = _discover_ide(notebook)
    if not (disc and disc[1]):
        return None
    try:
        resp = _ide_call(disc[0], "POST", "/read", {"notebook": os.path.abspath(notebook)})
    except Exception:
        return None
    if not resp or not resp.get("ok"):
        return None
    cells = []
    for c in resp.get("cells", []):
        cell = {"cell_type": c["kind"], "source": _to_src_list(c.get("source", "")), "metadata": {}}
        if c["kind"] == "code":
            cell["execution_count"] = c.get("executionCount")
            cell["outputs"] = c.get("outputs", [])
        cells.append(cell)
    return {"cells": cells, "metadata": {}}


def _load_or_live(notebook: str):
    """Load the notebook, preferring the live VS Code document when it is open.

    Returns (nb_dict, is_live). Read tools use this so their output reflects the
    editor's current state rather than a possibly-stale file on disk.
    """
    live = _load_ide(notebook)
    if live is not None:
        return live, True
    return _load(notebook), False


def _live_marker(is_live: bool, comment: bool = False) -> str:
    if not is_live:
        return ""
    note = "[live: read from the open VS Code document, not disk]"
    return (f"# {note}\n\n" if comment else f"{note}\n")


def _load(path: str) -> dict:
    with open(path) as f:
        return json.load(f)


def _save(nb: dict, path: str) -> None:
    with open(path, "w") as f:
        json.dump(nb, f, indent=1)
        f.write("\n")


def _src(cell: dict) -> str:
    s = cell.get("source", [])
    return "".join(s)


def _strip_ansi(text: str) -> str:
    return re.sub(r"\x1b\[[0-9;]*[mK]", "", text)


def _format_output(out: dict, strip_blobs: bool = True) -> str:
    otype = out.get("output_type", "")
    if otype == "stream":
        text = "".join(out.get("text", []))
        return f"[{out.get('name', 'stdout')}]\n{text}"
    elif otype in ("display_data", "execute_result"):
        data = out.get("data", {})
        parts = []
        if "text/plain" in data:
            parts.append("".join(data["text/plain"]))
        blob_mimes = [m for m in data if m != "text/plain"]
        if blob_mimes:
            if strip_blobs:
                parts.append(f"[blobs stripped: {', '.join(blob_mimes)}]")
            else:
                for mime in blob_mimes:
                    parts.append(f"[{mime} data, {len(str(data[mime]))} chars]")
        return "\n".join(parts)
    elif otype == "error":
        tb = _strip_ansi("\n".join(out.get("traceback", [])))
        return f"[error] {out.get('ename')}: {out.get('evalue')}\n{tb}"
    return f"[unknown output_type: {otype}]"


def _parse_cell_indices(spec: str, total: int) -> list[int]:
    """Parse '3', '0,2,5', '2-8', or combinations like '0,3-5,9'."""
    indices = []
    for part in spec.split(","):
        part = part.strip()
        if "-" in part:
            a, b = part.split("-", 1)
            indices.extend(range(int(a), int(b) + 1))
        else:
            indices.append(int(part))
    return [i for i in indices if 0 <= i < total]


@mcp.tool()
def nb_list(notebook: str) -> str:
    """List all cells in a Jupyter notebook.

    Shows each cell's index, type (code/markdown/raw), execution count,
    line count, output count, and a one-line preview of the source.
    Use this first to orient yourself before calling nb_get_contents, nb_get_outputs, or nb_search.

    Args:
        notebook: Path to the .ipynb file
    """
    nb, is_live = _load_or_live(notebook)
    cells = nb.get("cells", [])
    if not cells:
        return "No cells found."

    rows = []
    for i, cell in enumerate(cells):
        ct = cell.get("cell_type", "?")
        src = _src(cell)
        nlines = src.count("\n") + (1 if src.strip() else 0)
        nout = len(cell.get("outputs", []))
        ec = cell.get("execution_count")
        ec_str = f"[{ec}]" if ec is not None else "   "
        preview = (src.split("\n")[0][:72] if src.strip() else "(empty)")
        out_str = f"{nout}out" if nout else "    "
        rows.append(f"{i:3d}  {ct:8s} {ec_str:5s} {nlines:3d}L  {out_str}  {preview}")

    header = f"{'idx':>3}  {'type':8s} {'ec':5s} {'Ln':>3s}  {'out':4s}  preview\n" + "-" * 80
    return _live_marker(is_live) + header + "\n" + "\n".join(rows)


@mcp.tool()
def nb_get_contents(notebook: str, cells: str) -> str:
    """Get the source code of specific cells in a Jupyter notebook.

    Returns plain source text with no JSON structure or escape sequences.
    Use nb_list first to find the right cell indices.

    Args:
        notebook: Path to the .ipynb file
        cells: Cell indices — single ("3"), comma-separated ("0,2,5"),
               ranges ("3-7"), or mixed ("0,3-5,9")
    """
    nb, is_live = _load_or_live(notebook)
    all_cells = nb.get("cells", [])
    indices = _parse_cell_indices(cells, len(all_cells))

    parts = []
    for idx in indices:
        cell = all_cells[idx]
        ct = cell.get("cell_type", "?")
        ec = cell.get("execution_count")
        src = _src(cell)
        ec_str = f" ec={ec}" if ec is not None else ""
        header = f"{'=' * 60}\nCell {idx} [{ct}]{ec_str}\n{'=' * 60}"
        body = src if src.strip() else "(empty)"
        parts.append(header + "\n" + body)

    return _live_marker(is_live) + "\n\n".join(parts) if parts else "No valid cell indices."


@mcp.tool()
def nb_get_outputs(notebook: str, cells: str) -> str:
    """Get the outputs of specific cells in a Jupyter notebook.

    Returns plain output text with no JSON structure. Image and binary
    blobs are stripped; text representations are kept.
    Use nb_list first to find the right cell indices.

    Args:
        notebook: Path to the .ipynb file
        cells: Cell indices — single ("3"), comma-separated ("0,2,5"),
               ranges ("3-7"), or mixed ("0,3-5,9")
    """
    nb, is_live = _load_or_live(notebook)
    all_cells = nb.get("cells", [])
    indices = _parse_cell_indices(cells, len(all_cells))

    parts = []
    for idx in indices:
        cell = all_cells[idx]
        ct = cell.get("cell_type", "?")
        ec = cell.get("execution_count")
        ec_str = f" ec={ec}" if ec is not None else ""
        header = f"{'=' * 60}\nCell {idx} [{ct}]{ec_str}\n{'=' * 60}"
        outputs = cell.get("outputs", [])
        if outputs:
            formatted = [_format_output(o) for o in outputs]
            body = "\n---\n".join(formatted)
        else:
            body = "(no outputs)"
        parts.append(header + "\n" + body)

    return _live_marker(is_live) + "\n\n".join(parts) if parts else "No valid cell indices."


@mcp.tool()
def nb_search(
    notebook: str,
    pattern: str,
    search_outputs: bool = True,
    context_lines: int = 2,
    ignore_case: bool = False,
) -> str:
    """Search for a regex pattern across cells in a Jupyter notebook.

    Returns each matching cell with surrounding context lines and the
    location (source or which output). Useful for finding where a variable,
    function, or value appears across a large notebook.

    Args:
        notebook: Path to the .ipynb file
        pattern: Regular expression pattern to search for
        search_outputs: Also search cell outputs, not just source (default True)
        context_lines: Lines of context to show around each match (default 2)
        ignore_case: Case-insensitive matching (default False)
    """
    nb, is_live = _load_or_live(notebook)
    flags = re.MULTILINE | (re.IGNORECASE if ignore_case else 0)
    rx = re.compile(pattern, flags)
    results = []

    for idx, cell in enumerate(nb.get("cells", [])):
        ct = cell.get("cell_type", "?")
        found = []

        def _match_block(text: str, location: str) -> None:
            text_lines = text.split("\n")
            for lineno, line in enumerate(text_lines):
                if rx.search(line):
                    lo = max(0, lineno - context_lines)
                    hi = min(len(text_lines), lineno + context_lines + 1)
                    ctx = []
                    for ci in range(lo, hi):
                        marker = ">" if ci == lineno else " "
                        ctx.append(f"  {marker}{ci + 1:4d}: {text_lines[ci]}")
                    found.append((location, "\n".join(ctx)))

        _match_block(_src(cell), "source")

        if search_outputs and ct == "code":
            for oi, out in enumerate(cell.get("outputs", [])):
                _match_block(_format_output(out, strip_blobs=True), f"output[{oi}]")

        if found:
            header = f"\n=== Cell {idx} [{ct}] ==="
            body = "\n".join(f"  [{loc}]\n{ctx}" for loc, ctx in found)
            results.append(header + "\n" + body)

    return _live_marker(is_live) + "\n".join(results) if results else f"No matches for {pattern!r}"


@mcp.tool()
def nb_view(notebook: str, include_markdown: bool = False) -> str:
    """View a Jupyter notebook as a single Python file with cell boundary markers.

    Each code cell is preceded by a '# %% [N]' comment where N is the
    absolute 0-based notebook index counting ALL cell types (code, markdown,
    raw). Non-code cells appear as a single stub comment so index gaps are
    visible. Use these indices directly with nb_set, nb_get_contents, etc.

    Args:
        notebook: Path to the .ipynb file
        include_markdown: Include markdown cells as commented-out text (default False)
    """
    nb, is_live = _load_or_live(notebook)
    parts = []

    for idx, cell in enumerate(nb.get("cells", [])):
        ct = cell.get("cell_type", "?")
        src = _src(cell)
        ec = cell.get("execution_count")

        if ct == "code":
            ec_str = f" ec={ec}" if ec is not None else ""
            parts.append(f"# %% [{idx}]{ec_str}\n{src}")
        elif ct == "markdown":
            if include_markdown:
                commented = "\n".join(f"# {l}" for l in src.split("\n"))
                parts.append(f"# %% [{idx}] markdown\n{commented}")
            else:
                parts.append(f"# %% [{idx}] markdown (use include_markdown=True to view)")
        else:
            parts.append(f"# %% [{idx}] {ct} (skipped)")

    return _live_marker(is_live, comment=True) + "\n\n\n".join(parts) if parts else "(no code cells)"


@mcp.tool()
def nb_set(notebook: str, cell_idx: int, new_source: str) -> str:
    """Replace the source of a specific cell in a Jupyter notebook.

    For code cells, clears the execution count and outputs since the code has
    changed. Use nb_view first to identify the right cell index.

    IDE-aware (see nb_ide_status): if the notebook is open in VS Code with the
    nbtools IDE Bridge, the edit is applied to the LIVE document and left
    UNSAVED (return contains "IN VS CODE"; the user saves when ready — do not
    save for them). Otherwise the change is written to disk ("on disk"); if the
    notebook is open in an editor without the bridge, reload it from disk after.

    Because this replaces the cell's ENTIRE source, ALWAYS read the target cell
    (nb_get_contents / nb_view — these return live content when the notebook is
    open) IMMEDIATELY before writing and build new_source from that. Editing is
    allowed whether or not the cell has unsaved changes; the read-first rule is
    what prevents overwriting content you have not just seen.

    Args:
        notebook: Path to the .ipynb file
        cell_idx: Absolute 0-based index of the cell to modify (counts all cell
                  types — use the [N] shown by nb_view or the idx from nb_list)
        new_source: Complete new source for the cell (replaces existing source)
    """
    nlines = new_source.count("\n") + 1

    # Prefer editing the live document in VS Code if the notebook is open there.
    disc = _discover_ide(notebook)
    if disc and disc[1]:
        try:
            resp = _ide_call(
                disc[0], "POST", "/set",
                {"notebook": os.path.abspath(notebook), "cellIdx": cell_idx, "newSource": new_source},
            )
        except Exception:
            resp = None
        if resp and resp.get("ok"):
            return (
                f"✓ Cell {cell_idx} updated IN VS CODE ({nlines} lines; outputs/exec cleared). "
                "Applied to the live document — left UNSAVED (the user saves when ready; do not save for them)."
            )
        if resp and resp.get("reason") == "out_of_range":
            return f"Error: cell {cell_idx} out of range (live notebook has {resp.get('cellCount')} cells)"
        # not_open (race) / apply_failed / unreachable -> fall through to disk write.

    nb = _load(notebook)
    cells = nb.get("cells", [])

    if cell_idx < 0 or cell_idx >= len(cells):
        return f"Error: cell {cell_idx} out of range (notebook has {len(cells)} cells)"

    cell = cells[cell_idx]
    ct = cell.get("cell_type", "?")

    # nbformat stores source as list of lines, each ending with \n except the last
    lines = new_source.split("\n")
    cell["source"] = [l + "\n" for l in lines[:-1]] + ([lines[-1]] if lines[-1] else [])

    if ct == "code":
        cell["execution_count"] = None
        cell["outputs"] = []

    _save(nb, notebook)
    return (
        f"Cell {cell_idx} updated ({nlines} lines). Execution count and outputs cleared."
        + _disk_suffix(disc)
    )


@mcp.tool()
def nb_insert(
    notebook: str,
    cell_idx: int,
    source: str,
    cell_type: str = "code",
    after: bool = False,
) -> str:
    """Insert a new cell into a Jupyter notebook.

    By default inserts before cell_idx. Pass after=True to insert after it.
    Use cell_idx equal to the current cell count to append at the end.

    IDE-aware (see nb_ide_status): if the notebook is open in VS Code with the
    nbtools IDE Bridge, the cell is inserted into the LIVE document and left
    UNSAVED (return contains "IN VS CODE"; the user saves when ready — do not
    save for them). Otherwise the change is written to disk ("on disk"); if the
    notebook is open in an editor without the bridge, reload it from disk after.

    Args:
        notebook: Path to the .ipynb file
        cell_idx: Absolute 0-based position reference counting all cell types
                  (insert before this index, or after if after=True)
        source: Source text for the new cell
        cell_type: 'code' (default) or 'markdown'
        after: If True, insert after cell_idx instead of before (default False)
    """
    if cell_type not in ("code", "markdown", "raw"):
        return f"Error: cell_type must be 'code', 'markdown', or 'raw'"

    desired_at = cell_idx + 1 if after else cell_idx
    position = f"after cell {cell_idx}" if after else f"before cell {cell_idx}"

    # Prefer editing the live document in VS Code if the notebook is open there.
    disc = _discover_ide(notebook)
    if disc and disc[1]:
        try:
            resp = _ide_call(
                disc[0], "POST", "/insert",
                {"notebook": os.path.abspath(notebook), "insertAt": desired_at,
                 "source": source, "cellType": cell_type},
            )
        except Exception:
            resp = None
        if resp and resp.get("ok"):
            return (
                f"✓ Inserted {cell_type} cell IN VS CODE at index {resp.get('insertedAt')} ({position}). "
                f"Applied to the live document — left UNSAVED (the user saves when ready). Notebook now has "
                f"{resp.get('cellCount')} cells."
            )
        # not_open / apply_failed / unreachable -> fall through to disk write.

    nb = _load(notebook)
    cells = nb.get("cells", [])

    insert_at = max(0, min(desired_at, len(cells)))

    lines = source.split("\n")
    src_list = [l + "\n" for l in lines[:-1]] + ([lines[-1]] if lines[-1] else [])

    new_cell: dict = {
        "cell_type": cell_type,
        "source": src_list,
        "metadata": {},
    }
    if cell_type == "code":
        new_cell["execution_count"] = None
        new_cell["outputs"] = []

    cells.insert(insert_at, new_cell)
    _save(nb, notebook)
    return (
        f"Inserted {cell_type} cell at index {insert_at} ({position}). "
        f"Notebook now has {len(cells)} cells."
        + _disk_suffix(disc)
    )


@mcp.tool()
def nb_delete(notebook: str, cells: str) -> str:
    """Delete one or more cells from a Jupyter notebook.

    Accepts the same index syntax as nb_get_contents: single ("3"), comma-separated
    ("0,2,5"), ranges ("3-7"), or mixed ("0,3-5,9"). Deletions are applied
    in one operation so indices refer to the original positions.

    IDE-aware (see nb_ide_status): if the notebook is open in VS Code with the
    nbtools IDE Bridge, the cells are deleted from the LIVE document and left
    UNSAVED (return contains "IN VS CODE"; the user saves when ready — do not
    save for them). Otherwise the change is written to disk ("on disk"); if the
    notebook is open in an editor without the bridge, reload it from disk after.

    Args:
        notebook: Path to the .ipynb file
        cells: Cell indices to delete (e.g. "3", "0,2,5", "3-7", "0,3-5,9")
    """
    nb = _load(notebook)
    all_cells = nb.get("cells", [])
    indices = sorted(set(_parse_cell_indices(cells, len(all_cells))))

    if not indices:
        return "No valid cell indices to delete."

    previews = []
    for i in indices:
        ct = all_cells[i].get("cell_type", "?")
        preview = _src(all_cells[i]).split("\n")[0][:60] or "(empty)"
        previews.append(f"  [{i}] {ct}: {preview}")
    deleted_list = "\n".join(previews)

    # Prefer editing the live document in VS Code if the notebook is open there.
    disc = _discover_ide(notebook)
    if disc and disc[1]:
        try:
            resp = _ide_call(
                disc[0], "POST", "/delete",
                {"notebook": os.path.abspath(notebook), "indices": indices},
            )
        except Exception:
            resp = None
        if resp and resp.get("ok"):
            return (
                f"✓ Deleted {len(indices)} cell(s) IN VS CODE:\n{deleted_list}\n"
                f"Applied to the live document — left UNSAVED (the user saves when ready). Notebook now has "
                f"{resp.get('cellCount')} cells."
            )
        # not_open / apply_failed / unreachable -> fall through to disk write.

    nb["cells"] = [c for i, c in enumerate(all_cells) if i not in set(indices)]
    _save(nb, notebook)

    return (
        f"Deleted {len(indices)} cell(s):\n{deleted_list}\n"
        f"Notebook now has {len(nb['cells'])} cells."
        + _disk_suffix(disc)
    )


@mcp.tool()
def nb_size(notebook: str) -> str:
    """Diagnose what is taking up space in a Jupyter notebook file.

    Breaks the file's byte usage down into notebook-level metadata, and per
    cell: source, outputs, attachments, and cell metadata. Useful when a
    notebook is unexpectedly large even after clearing outputs — common
    culprits are markdown-cell image attachments, leftover output blobs,
    bulky cell metadata, or widget state in notebook metadata.

    Reports per-component totals, the full per-cell table, and the
    notebook-level metadata size.

    Args:
        notebook: Path to the .ipynb file
    """
    import os

    nb = _load(notebook)
    file_bytes = os.path.getsize(notebook)

    def _sz(obj) -> int:
        return len(json.dumps(obj))

    totals = {"source": 0, "outputs": 0, "attachments": 0, "metadata": 0}
    rows = []
    for idx, cell in enumerate(nb.get("cells", [])):
        ct = cell.get("cell_type", "?")
        comp = {
            "source": _sz(cell.get("source", [])),
            "outputs": _sz(cell.get("outputs", [])) if "outputs" in cell else 0,
            "attachments": _sz(cell.get("attachments", {})) if "attachments" in cell else 0,
            "metadata": _sz(cell.get("metadata", {})),
        }
        for k in totals:
            totals[k] += comp[k]
        rows.append((idx, ct, comp))

    nb_meta = nb.get("metadata", {})
    nb_meta_b = _sz(nb_meta)

    lines = [
        f"File: {notebook}",
        f"On-disk size: {file_bytes:,} bytes",
        "",
        "Totals across all cells:",
        f"  source:        {totals['source']:>10,} bytes",
        f"  outputs:       {totals['outputs']:>10,} bytes",
        f"  attachments:   {totals['attachments']:>10,} bytes",
        f"  cell.metadata: {totals['metadata']:>10,} bytes",
        f"  notebook.metadata: {nb_meta_b:>10,} bytes",
    ]
    if "widgets" in nb_meta:
        lines.append(f"    (incl. notebook.metadata.widgets: {_sz(nb_meta['widgets']):,} bytes)")

    lines += [
        "",
        "Per-cell breakdown (bytes):",
        f"  {'idx':>3}  {'type':8s} {'source':>9s} {'outputs':>9s} {'attach':>9s} {'meta':>9s}",
        "  " + "-" * 56,
    ]
    for idx, ct, comp in rows:
        lines.append(
            f"  {idx:>3d}  {ct:8s} {comp['source']:>9,} {comp['outputs']:>9,} "
            f"{comp['attachments']:>9,} {comp['metadata']:>9,}"
        )
    return "\n".join(lines)


def _meta_container(nb: dict, target: str):
    """Resolve the metadata dict to operate on plus a human label.

    target is 'notebook' for notebook-level metadata, or a cell index
    (e.g. '5') for that cell's metadata.
    """
    if target == "notebook":
        return nb.setdefault("metadata", {}), "notebook.metadata"
    cells = nb.get("cells", [])
    idx = int(target)
    if idx < 0 or idx >= len(cells):
        raise IndexError(f"cell {idx} out of range (notebook has {len(cells)} cells)")
    return cells[idx].setdefault("metadata", {}), f"cell[{idx}].metadata"


@mcp.tool()
def nb_metadata(
    notebook: str,
    action: str = "get",
    target: str = "notebook",
    key: str = "",
    value_json: str = "",
) -> str:
    """Read or edit metadata in a Jupyter notebook (notebook-level or per-cell).

    Operates on notebook-level metadata (target='notebook') or a single
    cell's metadata (target='5'). Use this to inspect or prune metadata that
    survives "Clear All Outputs" — e.g. stale ipywidgets state in
    notebook.metadata.widgets, which is a common cause of bloated files.

    The `key` is a dotted path into the metadata dict (e.g. 'widgets' or
    'kernelspec.name'); leave it empty to target the whole metadata dict.
    Writes ('set'/'delete') save to disk and report the file-size change.

    Caution: deleting load-bearing keys (kernelspec, language_info) is
    allowed — inspect with action='get' first if unsure.

    Args:
        notebook: Path to the .ipynb file
        action: 'get' (default), 'set', or 'delete'
        target: 'notebook' (default) or a cell index like '5'
        key: Dotted path into the metadata dict; empty = the whole dict
        value_json: For 'set' — the new value as a JSON string
                    (e.g. '"python3"', '42', '{"a": 1}')
    """
    import os

    nb = _load(notebook)
    container, label = _meta_container(nb, target)
    path = [p for p in key.split(".") if p] if key else []

    if action == "get":
        node = container
        for p in path:
            if not isinstance(node, dict) or p not in node:
                return f"{label}{'.' + key if key else ''}: (not present)"
            node = node[p]
        loc = f"{label}.{key}" if key else label
        return f"{loc} ({len(json.dumps(node)):,} bytes):\n{json.dumps(node, indent=2)}"

    size_before = os.path.getsize(notebook)

    if action == "delete":
        if not path:
            return "Error: 'delete' needs a key (refusing to wipe the entire metadata dict)."
        node = container
        for p in path[:-1]:
            if not isinstance(node, dict) or p not in node:
                return f"{label}.{key}: (not present, nothing deleted)"
            node = node[p]
        if not isinstance(node, dict) or path[-1] not in node:
            return f"{label}.{key}: (not present, nothing deleted)"
        removed = node.pop(path[-1])
        _save(nb, notebook)
        freed = size_before - os.path.getsize(notebook)
        return (
            f"Deleted {label}.{key} ({len(json.dumps(removed)):,} bytes of value). "
            f"File: {size_before:,} -> {os.path.getsize(notebook):,} bytes "
            f"({freed:,} freed)."
        )

    if action == "set":
        if not path:
            return "Error: 'set' needs a key."
        try:
            value = json.loads(value_json)
        except json.JSONDecodeError as e:
            return f"Error: value_json is not valid JSON ({e}). Strings must be quoted, e.g. '\"python3\"'."
        node = container
        for p in path[:-1]:
            node = node.setdefault(p, {})
            if not isinstance(node, dict):
                return f"Error: {label}.{'.'.join(path[:-1])} is not a dict; cannot set nested key."
        node[path[-1]] = value
        _save(nb, notebook)
        return (
            f"Set {label}.{key}. File: {size_before:,} -> "
            f"{os.path.getsize(notebook):,} bytes."
        )

    return f"Error: action must be 'get', 'set', or 'delete' (got {action!r})."


@mcp.tool()
def nb_ide_status(notebook: str = "") -> str:
    """Report whether the VS Code nbtools IDE bridge is connected.

    Call this before editing a notebook to know whether write tools (nb_set,
    nb_insert, nb_delete) will edit the LIVE document in VS Code (no manual
    reload needed) or write to DISK (the user must reload from disk if the
    notebook is open in an editor). If `notebook` is given, also reports whether
    that specific notebook is currently open in the IDE.

    Args:
        notebook: Optional path to a .ipynb to check open-in-IDE status for
    """
    if not _IDE_LOCK_DIR.is_dir():
        return (
            "No IDE bridge connected (no ~/.claude/nbtools-ide). Edits go to DISK; "
            "reload manually if a notebook is open in an editor."
        )
    locks = list(_IDE_LOCK_DIR.glob("*.lock"))
    if not locks:
        return (
            "No IDE bridge connected. Edits go to DISK; reload manually if a notebook "
            "is open in an editor."
        )

    lines = []
    any_live = False
    for lock in locks:
        try:
            info = json.loads(lock.read_text())
        except Exception:
            continue
        try:
            st = _ide_call(info, "GET", "/status", None, timeout=1.0)
        except Exception:
            lines.append(f"  (stale lock {lock.name} — port not responding)")
            continue
        any_live = True
        opn = st.get("openNotebooks") or []
        lines.append(
            f"  {st.get('ideName')} pid={st.get('pid')} port={info['port']} — "
            f"{len(opn)} notebook(s) open"
        )
        for p in opn:
            lines.append(f"      • {p}")

    if not any_live:
        return "IDE bridge lock files found but none are responding (stale). Edits go to DISK."

    head = "IDE bridge connected:"
    if notebook:
        disc = _discover_ide(notebook)
        if disc and disc[1]:
            tail = (
                f"\n→ {notebook} IS open in VS Code: reads return LIVE content and "
                "edits apply IN-IDE to the live document, left UNSAVED (the user "
                "saves when ready)."
            )
        elif disc:
            tail = (
                f"\n→ {notebook} is NOT open in VS Code: edits go to disk "
                "(no reload needed since nothing has it open)."
            )
        else:
            tail = f"\n→ {notebook}: no matching IDE window; edits go to disk."
        return head + "\n" + "\n".join(lines) + tail
    return head + "\n" + "\n".join(lines)


def main() -> None:
    mcp.run()


if __name__ == "__main__":
    main()
