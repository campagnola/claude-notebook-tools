import json
import re
from mcp.server.fastmcp import FastMCP

mcp = FastMCP("notebook-tools")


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
    nb = _load(notebook)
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
    return header + "\n" + "\n".join(rows)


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
    nb = _load(notebook)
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

    return "\n\n".join(parts) if parts else "No valid cell indices."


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
    nb = _load(notebook)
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

    return "\n\n".join(parts) if parts else "No valid cell indices."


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
    nb = _load(notebook)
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

    return "\n".join(results) if results else f"No matches for {pattern!r}"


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
    nb = _load(notebook)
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

    return "\n\n\n".join(parts) if parts else "(no code cells)"


@mcp.tool()
def nb_set(notebook: str, cell_idx: int, new_source: str) -> str:
    """Replace the source of a specific cell in a Jupyter notebook.

    Writes the change to disk immediately. For code cells, clears the
    execution count and outputs since the code has changed.
    Use nb_view first to identify the right cell index.

    Args:
        notebook: Path to the .ipynb file
        cell_idx: Absolute 0-based index of the cell to modify (counts all cell
                  types — use the [N] shown by nb_view or the idx from nb_list)
        new_source: Complete new source for the cell (replaces existing source)
    """
    nb = _load(notebook)
    cells = nb.get("cells", [])

    if cell_idx < 0 or cell_idx >= len(cells):
        return f"Error: cell {cell_idx} out of range (notebook has {len(cells)} cells)"

    cell = cells[cell_idx]
    ct = cell.get("cell_type", "?")

    lines = new_source.split("\n")
    cell["source"] = [l + "\n" for l in lines[:-1]] + ([lines[-1]] if lines[-1] else [])

    if ct == "code":
        cell["execution_count"] = None
        cell["outputs"] = []

    _save(nb, notebook)
    nlines = new_source.count("\n") + 1
    return f"Cell {cell_idx} updated ({nlines} lines). Execution count and outputs cleared."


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

    Args:
        notebook: Path to the .ipynb file
        cell_idx: Absolute 0-based position reference counting all cell types
                  (insert before this index, or after if after=True)
        source: Source text for the new cell
        cell_type: 'code' (default) or 'markdown'
        after: If True, insert after cell_idx instead of before (default False)
    """
    nb = _load(notebook)
    cells = nb.get("cells", [])

    if cell_type not in ("code", "markdown", "raw"):
        return f"Error: cell_type must be 'code', 'markdown', or 'raw'"

    insert_at = cell_idx + 1 if after else cell_idx
    insert_at = max(0, min(insert_at, len(cells)))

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
    position = f"after cell {cell_idx}" if after else f"before cell {cell_idx}"
    return (
        f"Inserted {cell_type} cell at index {insert_at} ({position}). "
        f"Notebook now has {len(cells)} cells."
    )


@mcp.tool()
def nb_delete(notebook: str, cells: str) -> str:
    """Delete one or more cells from a Jupyter notebook.

    Accepts the same index syntax as nb_get_contents: single ("3"), comma-separated
    ("0,2,5"), ranges ("3-7"), or mixed ("0,3-5,9"). Deletions are applied
    in one operation so indices refer to the original positions.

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

    nb["cells"] = [c for i, c in enumerate(all_cells) if i not in set(indices)]
    _save(nb, notebook)

    deleted_list = "\n".join(previews)
    return (
        f"Deleted {len(indices)} cell(s):\n{deleted_list}\n"
        f"Notebook now has {len(nb['cells'])} cells."
    )


def main() -> None:
    mcp.run()


if __name__ == "__main__":
    main()
