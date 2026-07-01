// nbtools IDE Bridge
//
// Exposes a tiny localhost HTTP server that lets the notebook-tools MCP server
// apply edits to LIVE notebook documents open in this VS Code window, instead
// of writing the .ipynb on disk behind the editor's back.
//
// Why: when a notebook has unsaved changes (e.g. outputs from a just-run cell),
// VS Code will NOT auto-reload an externally modified file — it keeps the dirty
// buffer and defers to a save-time conflict, which makes it easy to clobber the
// MCP's on-disk edit. This bridge instead reads and writes the live
// NotebookDocument directly through the VS Code API.
//
// Edits are applied to the live document but NOT saved — saving is left to the
// user. Reads (/read) return the live buffer, so the MCP never depends on disk
// being in sync. The safety contract is that the caller reads a cell
// immediately before replacing it; there is no disk-vs-buffer conflict guard.
//
// The bridge advertises itself with a lock file at
//   <lock-dir>/<port>.lock
// containing { port, token, pid, workspaceFolders, ideName }, where <lock-dir>
// defaults to ~/.claude/nbtools-ide and can be overridden with the
// NBTOOLS_IDE_DIR env var (which must match the value seen by the MCP server).
// The MCP scans that directory, matches a notebook path against
// workspaceFolders, and calls this server. All requests must carry the matching
// token in x-nbtools-token, and the server only binds to 127.0.0.1.

const vscode = require('vscode');
const http = require('http');
const fs = require('fs');
const os = require('os');
const path = require('path');
const crypto = require('crypto');

const LOCK_DIR = process.env.NBTOOLS_IDE_DIR || path.join(os.homedir(), '.claude', 'nbtools-ide');
const TOKEN = crypto.randomBytes(16).toString('hex');

let server = null;
let lockPath = null;
let statusBar = null;

function lockData(port) {
  return {
    version: 1,
    port,
    token: TOKEN,
    pid: process.pid,
    ideName: vscode.env.appName || 'Visual Studio Code',
    workspaceFolders: (vscode.workspace.workspaceFolders || []).map((f) => f.uri.fsPath),
  };
}

function writeLock(port) {
  fs.mkdirSync(LOCK_DIR, { recursive: true });
  lockPath = path.join(LOCK_DIR, `${port}.lock`);
  fs.writeFileSync(lockPath, JSON.stringify(lockData(port)), { mode: 0o600 });
}

function refreshLock() {
  if (lockPath && server && server.address()) {
    try {
      fs.writeFileSync(lockPath, JSON.stringify(lockData(server.address().port)), { mode: 0o600 });
    } catch (_) {
      /* ignore */
    }
  }
}

function removeLock() {
  if (lockPath) {
    try {
      fs.unlinkSync(lockPath);
    } catch (_) {
      /* ignore */
    }
    lockPath = null;
  }
}

// ---- notebook helpers --------------------------------------------------------

function findDoc(fsPath) {
  const want = path.resolve(fsPath);
  return vscode.workspace.notebookDocuments.find((d) => d.uri.scheme === 'file' && path.resolve(d.uri.fsPath) === want);
}

function openNotebookPaths() {
  return vscode.workspace.notebookDocuments
    .filter((d) => d.uri.scheme === 'file')
    .map((d) => d.uri.fsPath);
}

function defaultLang(doc) {
  for (const c of doc.getCells()) {
    if (c.kind === vscode.NotebookCellKind.Code) return c.document.languageId;
  }
  return 'python';
}

// Edits are applied to the live document but NOT saved — the user manages
// saving. The MCP's read tools route through /read (live), so nothing depends on
// disk being in sync. The safety contract is that the caller reads a cell
// immediately before replacing it.
async function applySet(body) {
  const { notebook, cellIdx, newSource } = body;
  const doc = findDoc(notebook);
  if (!doc) return { ok: false, reason: 'not_open' };
  if (cellIdx < 0 || cellIdx >= doc.cellCount) {
    return { ok: false, reason: 'out_of_range', cellCount: doc.cellCount };
  }
  const existing = doc.cellAt(cellIdx);
  const cellData = new vscode.NotebookCellData(existing.kind, newSource, existing.document.languageId);
  if (existing.metadata) cellData.metadata = existing.metadata;
  const edit = new vscode.WorkspaceEdit();
  edit.set(doc.uri, [vscode.NotebookEdit.replaceCells(new vscode.NotebookRange(cellIdx, cellIdx + 1), [cellData])]);
  const applied = await vscode.workspace.applyEdit(edit);
  if (!applied) return { ok: false, reason: 'apply_failed' };
  return {
    ok: true,
    cellCount: doc.cellCount,
    cellType: existing.kind === vscode.NotebookCellKind.Markup ? 'markdown' : 'code',
  };
}

async function applyInsert(body) {
  const { notebook, insertAt, source, cellType } = body;
  const doc = findDoc(notebook);
  if (!doc) return { ok: false, reason: 'not_open' };
  const at = Math.max(0, Math.min(insertAt, doc.cellCount));
  const kind = cellType === 'markdown' ? vscode.NotebookCellKind.Markup : vscode.NotebookCellKind.Code;
  const lang = cellType === 'markdown' ? 'markdown' : cellType === 'raw' ? 'raw' : defaultLang(doc);
  const cellData = new vscode.NotebookCellData(kind, source, lang);
  const edit = new vscode.WorkspaceEdit();
  edit.set(doc.uri, [vscode.NotebookEdit.insertCells(at, [cellData])]);
  const applied = await vscode.workspace.applyEdit(edit);
  if (!applied) return { ok: false, reason: 'apply_failed' };
  return { ok: true, insertedAt: at, cellCount: doc.cellCount };
}

async function applyDelete(body) {
  const { notebook, indices } = body;
  const doc = findDoc(notebook);
  if (!doc) return { ok: false, reason: 'not_open' };
  const idxs = [...new Set(indices)].filter((i) => i >= 0 && i < doc.cellCount).sort((a, b) => a - b);
  if (!idxs.length) return { ok: false, reason: 'out_of_range', cellCount: doc.cellCount };
  // Delete high -> low so earlier indices stay valid.
  for (const i of [...idxs].sort((a, b) => b - a)) {
    const edit = new vscode.WorkspaceEdit();
    edit.set(doc.uri, [vscode.NotebookEdit.deleteCells(new vscode.NotebookRange(i, i + 1))]);
    const applied = await vscode.workspace.applyEdit(edit);
    if (!applied) return { ok: false, reason: 'apply_failed', cells: [i] };
  }
  return { ok: true, deleted: idxs, cellCount: doc.cellCount };
}

// Reconstruct nbformat-style outputs from the live cell so the MCP's output
// formatting/search works on the in-editor state. Best-effort: text-bearing
// mimes are decoded; binary blobs are represented by their mime + byte length.
function serializeOutputs(cell) {
  const outs = [];
  for (const o of cell.outputs || []) {
    for (const it of o.items || []) {
      const mime = it.mime;
      let text = '';
      try {
        text = Buffer.from(it.data).toString('utf8');
      } catch (_) {
        text = '';
      }
      if (mime === 'application/vnd.code.notebook.stdout' || mime === 'application/vnd.code.notebook.stderr') {
        outs.push({ output_type: 'stream', name: mime.endsWith('stderr') ? 'stderr' : 'stdout', text: [text] });
      } else if (mime === 'application/vnd.code.notebook.error') {
        let e = {};
        try {
          e = JSON.parse(text);
        } catch (_) {
          /* leave empty */
        }
        outs.push({
          output_type: 'error',
          ename: e.name || '',
          evalue: e.message || '',
          traceback: e.stack ? String(e.stack).split('\n') : [],
        });
      } else if (mime === 'text/plain') {
        outs.push({ output_type: 'display_data', data: { 'text/plain': [text] }, metadata: {} });
      } else {
        // Non-text blob: record mime + size so search/formatting sees something.
        outs.push({ output_type: 'display_data', data: { [mime]: [`[${it.data ? it.data.length : 0} bytes]`] }, metadata: {} });
      }
    }
  }
  return outs;
}

function applyRead(body) {
  const doc = findDoc(body.notebook);
  if (!doc) return { ok: false, reason: 'not_open' };
  const cells = doc.getCells().map((c, i) => {
    const isCode = c.kind === vscode.NotebookCellKind.Code;
    const kind = !isCode ? 'markdown' : c.document.languageId === 'raw' ? 'raw' : 'code';
    const out = { index: i, kind, languageId: c.document.languageId, source: c.document.getText() };
    if (kind === 'code') {
      out.executionCount = (c.executionSummary && c.executionSummary.executionOrder) || null;
      out.outputs = serializeOutputs(c);
    }
    return out;
  });
  return { ok: true, cells };
}

function statusPayload() {
  return {
    ok: true,
    version: 1,
    ideName: vscode.env.appName || 'Visual Studio Code',
    pid: process.pid,
    workspaceFolders: (vscode.workspace.workspaceFolders || []).map((f) => f.uri.fsPath),
    openNotebooks: openNotebookPaths(),
  };
}

// ---- http plumbing -----------------------------------------------------------

function readBody(req) {
  return new Promise((resolve, reject) => {
    let b = '';
    req.on('data', (c) => (b += c));
    req.on('end', () => resolve(b));
    req.on('error', reject);
  });
}

function sendJson(res, code, obj) {
  const buf = Buffer.from(JSON.stringify(obj));
  res.writeHead(code, { 'content-type': 'application/json', 'content-length': buf.length });
  res.end(buf);
}

function createServer() {
  return http.createServer(async (req, res) => {
    try {
      if (req.headers['x-nbtools-token'] !== TOKEN) {
        res.writeHead(403);
        res.end('forbidden');
        return;
      }
      const u = new URL(req.url, 'http://127.0.0.1');
      if (req.method === 'GET' && u.pathname === '/status') {
        return sendJson(res, 200, statusPayload());
      }
      if (req.method === 'POST') {
        const body = JSON.parse((await readBody(req)) || '{}');
        if (u.pathname === '/read') return sendJson(res, 200, applyRead(body));
        if (u.pathname === '/set') return sendJson(res, 200, await applySet(body));
        if (u.pathname === '/insert') return sendJson(res, 200, await applyInsert(body));
        if (u.pathname === '/delete') return sendJson(res, 200, await applyDelete(body));
      }
      res.writeHead(404);
      res.end('not found');
    } catch (e) {
      sendJson(res, 500, { ok: false, reason: 'exception', error: String((e && e.stack) || e) });
    }
  });
}

// ---- lifecycle ---------------------------------------------------------------

// Remove lock files left behind by crashed windows (dead PIDs) so the MCP
// doesn't waste a probe timeout on them.
function reapStaleLocks() {
  let entries;
  try {
    entries = fs.readdirSync(LOCK_DIR);
  } catch (_) {
    return;
  }
  for (const name of entries) {
    if (!name.endsWith('.lock')) continue;
    const p = path.join(LOCK_DIR, name);
    try {
      const info = JSON.parse(fs.readFileSync(p, 'utf8'));
      process.kill(info.pid, 0); // throws if the pid is gone
    } catch (e) {
      if (e && e.code === 'ESRCH') {
        try {
          fs.unlinkSync(p);
        } catch (_) {
          /* ignore */
        }
      }
    }
  }
}

function activate(context) {
  reapStaleLocks();
  server = createServer();
  server.on('error', (e) => {
    console.error('[nbtools-bridge] server error', e);
  });
  server.listen(0, '127.0.0.1', () => {
    const port = server.address().port;
    writeLock(port);
    statusBar = vscode.window.createStatusBarItem(vscode.StatusBarAlignment.Right, 0);
    statusBar.text = `$(notebook) nbtools ↔ :${port}`;
    statusBar.tooltip = 'nbtools IDE Bridge is connected; notebook-tools MCP edits open notebooks in-IDE.';
    statusBar.command = 'nbtoolsBridge.showStatus';
    statusBar.show();
    context.subscriptions.push(statusBar);
    console.log(`[nbtools-bridge] listening on 127.0.0.1:${port}, lock at ${lockPath}`);
  });

  // Keep workspaceFolders in the lock current if the user adds/removes folders.
  context.subscriptions.push(vscode.workspace.onDidChangeWorkspaceFolders(refreshLock));

  context.subscriptions.push(
    vscode.commands.registerCommand('nbtoolsBridge.showStatus', () => {
      const addr = server && server.address();
      const open = openNotebookPaths();
      vscode.window.showInformationMessage(
        `nbtools bridge: ${addr ? '127.0.0.1:' + addr.port : 'not listening'} — ` +
          `${open.length} notebook(s) open.` + (open.length ? '\n' + open.join('\n') : '')
      );
    })
  );
}

function deactivate() {
  removeLock();
  if (server) {
    try {
      server.close();
    } catch (_) {
      /* ignore */
    }
    server = null;
  }
}

module.exports = { activate, deactivate };
