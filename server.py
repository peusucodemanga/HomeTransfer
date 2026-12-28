#!/usr/bin/env python3
"""
HomeTransfer — App & Servidor Local Wi-Fi (PC <-> Celular)
- Arquivos enviados do celular vão direto para a pasta Downloads do PC
- Arquivos anexados no PC ficam disponíveis no celular sem duplicar arquivos grandes
- Envio e download bidirecional em qualidade original (streaming até 4 GB)
- QR Code e ícone unificado (transferir.png) embutidos (zero dependências externas)
- Notas/links rápidos entre PC e celular
- Acesso restrito exclusivamente à rede local (LAN)
"""
import datetime
import ipaddress
import json
import mimetypes
import os
import pathlib
import re
import shutil
import socket
import sys
import threading
import time
import urllib.parse
import uuid
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PORT = int(os.environ.get("TRANSFER_PORT", "8766"))
APP_DIR = pathlib.Path(__file__).resolve().parent
DOWNLOADS_DIR = pathlib.Path(os.environ.get("TRANSFER_DIR") or (pathlib.Path.home() / "Downloads"))
DOWNLOADS_DIR.mkdir(parents=True, exist_ok=True)
# Backward-compatible alias
SHARE_DIR = DOWNLOADS_DIR

STATE_DIR = pathlib.Path(os.environ.get("LOCALAPPDATA") or (pathlib.Path.home() / ".config")) / "HomeTransfer"
STATE_DIR.mkdir(parents=True, exist_ok=True)
MANIFEST_FILE = STATE_DIR / "files.json"

MAX_UPLOAD_BYTES = 4 * 1024 * 1024 * 1024  # 4 GB
CHUNK_SIZE = 256 * 1024

LOCK = threading.Lock()
NOTES = []  # [{"id", "text", "at"}]
SERVER_REF = None
SHUTDOWN_HOOK = None


def resource_path(filename: str) -> pathlib.Path:
    base = pathlib.Path(getattr(sys, "_MEIPASS", APP_DIR))
    p = base / filename
    if p.exists():
        return p
    return APP_DIR / filename


def get_notes():
    with LOCK:
        return list(NOTES)


def add_note(text: str):
    txt = str(text or "").strip()
    if not txt:
        return None
    entry = {
        "id": uuid.uuid4().hex[:8],
        "text": txt[:4000],
        "at": datetime.datetime.now().strftime("%H:%M"),
    }
    with LOCK:
        NOTES.insert(0, entry)
        del NOTES[12:]
    return entry


def delete_note(nid: str):
    with LOCK:
        NOTES[:] = [n for n in NOTES if n["id"] != nid]


def _load_manifest_unlocked():
    if not MANIFEST_FILE.exists():
        return []
    try:
        data = json.loads(MANIFEST_FILE.read_text(encoding="utf-8"))
        if isinstance(data, list):
            return data
    except Exception:
        pass
    return []


def _save_manifest_unlocked(entries):
    try:
        MANIFEST_FILE.write_text(json.dumps(entries, indent=2, ensure_ascii=False), encoding="utf-8")
    except Exception:
        pass


def register_file(file_path: pathlib.Path, source: str = "pc") -> dict:
    resolved = file_path.resolve()
    with LOCK:
        entries = _load_manifest_unlocked()
        for e in entries:
            if e.get("path") == str(resolved):
                e["added"] = int(time.time())
                _save_manifest_unlocked(entries)
                return e
        entry = {
            "id": uuid.uuid4().hex[:12],
            "name": resolved.name,
            "path": str(resolved),
            "source": source,
            "added": int(time.time()),
        }
        entries.insert(0, entry)
        _save_manifest_unlocked(entries)
        return entry


def unregister_file(file_id: str, delete_from_disk: bool = False) -> bool:
    with LOCK:
        entries = _load_manifest_unlocked()
        target = None
        kept = []
        for e in entries:
            if e.get("id") == file_id:
                target = e
            else:
                kept.append(e)
        if not target:
            return False
        _save_manifest_unlocked(kept)
    if delete_from_disk:
        try:
            p = pathlib.Path(target["path"])
            if p.exists() and p.is_file():
                p.unlink()
        except Exception:
            pass
    return True


def get_entry_by_id(file_id: str):
    with LOCK:
        for e in _load_manifest_unlocked():
            if e.get("id") == file_id:
                return dict(e)
    return None


def list_shared_files():
    with LOCK:
        entries = _load_manifest_unlocked()
        valid = []
        changed = False
        items = []
        for e in entries:
            p = pathlib.Path(e.get("path", ""))
            if not p.is_file():
                changed = True
                continue
            try:
                st = p.stat()
            except OSError:
                changed = True
                continue
            valid.append(e)
            ext = p.suffix.lower().lstrip(".")
            mtime = int(e.get("added") or st.st_mtime)
            items.append({
                "id": e["id"],
                "name": p.name,
                "path": str(p),
                "size": st.st_size,
                "mtime": mtime,
                "date": datetime.datetime.fromtimestamp(st.st_mtime).strftime("%d/%m %H:%M"),
                "ext": ext,
                "source": e.get("source", "pc"),
            })
        if changed:
            _save_manifest_unlocked(valid)
    items.sort(key=lambda x: x["mtime"], reverse=True)
    return items


def detect_lan_ip() -> str:
    candidates = []
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = info[4][0]
            if ip.startswith("192.168.") and not ip.startswith("192.168.56."):
                candidates.insert(0, ip)
            elif ip.startswith("10."):
                candidates.append(ip)
    except Exception:
        pass
    if candidates:
        return candidates[0]
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.connect(("192.168.0.1", 80))
            ip = s.getsockname()[0]
            if ip and not ip.startswith("127."):
                return ip
        finally:
            s.close()
    except Exception:
        pass
    return "127.0.0.1"


def is_lan(ip_str: str) -> bool:
    try:
        ip = ipaddress.ip_address(ip_str)
        return ip.is_private or ip.is_loopback
    except ValueError:
        return False


def is_local_pc(ip_str: str, lan_ip: str) -> bool:
    return ip_str in ("127.0.0.1", "::1", lan_ip)


def sanitize_filename(raw: str) -> str:
    name = urllib.parse.unquote(raw or "").strip()
    name = name.replace("\\", "/").split("/")[-1]
    name = re.sub(r'[\x00-\x1f<>:"|?*]+', "_", name).strip(" .")
    if not name:
        name = f"arquivo-{int(time.time())}"
    if len(name) > 180:
        stem = pathlib.Path(name).stem[:140]
        suf = pathlib.Path(name).suffix[:30]
        name = stem + suf
    return name


def unique_download_path(filename: str) -> pathlib.Path:
    base = DOWNLOADS_DIR / filename
    if not base.exists():
        return base
    stem = base.stem
    suf = base.suffix
    idx = 2
    while True:
        cand = DOWNLOADS_DIR / f"{stem} ({idx}){suf}"
        if not cand.exists():
            return cand
        idx += 1


HTML_PAGE = r"""<!doctype html>
<html lang="pt-BR">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<title>HomeTransfer · PC ↔ Celular</title>
<link rel="icon" type="image/png" href="/icon.png">
<style>
  :root {
    --bg: #070709;
    --surface: #0f0f12;
    --surface2: #17171c;
    --border: rgba(255,255,255,.09);
    --text: #f4f4f5;
    --muted: #a1a1aa;
    --primary: #1d4ed8;
    --primary-hover: #2563eb;
    --danger: #dc2626;
    --ok: #22c55e;
  }
  * { box-sizing: border-box; }
  html, body { margin: 0; padding: 0; background: var(--bg); color: var(--text); font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; -webkit-font-smoothing: antialiased; }
  .shell { max-width: 960px; margin: 0 auto; padding: 18px 16px 40px; }

  .topbar {
    display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between;
    gap: 12px; margin-bottom: 18px; padding-bottom: 14px; border-bottom: 1px solid var(--border);
  }
  .brand { display: flex; align-items: center; gap: 11px; }
  .logo-img {
    width: 40px; height: 40px; border-radius: 9px; flex: 0 0 40px; display: block;
    box-shadow: 0 4px 14px rgba(0,0,0,.45);
  }
  .brand h1 { font-size: 19px; margin: 0; letter-spacing: -.01em; }
  .brand .sub { font-size: 12.5px; color: var(--muted); margin-top: 2px; }
  .top-actions { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; }

  .pill {
    display: inline-flex; align-items: center; gap: 6px; font-size: 12.5px; font-weight: 600;
    padding: 6px 11px; border-radius: 999px; background: rgba(34,197,94,.12);
    border: 1px solid rgba(34,197,94,.3); color: #86efac;
  }
  .pill .dot { width: 7px; height: 7px; border-radius: 50%; background: var(--ok); }

  .btn {
    display: inline-flex; align-items: center; justify-content: center; gap: 6px;
    font: inherit; font-size: 13.5px; font-weight: 600; color: var(--text);
    background: var(--surface2); border: 1px solid var(--border);
    border-radius: 11px; padding: 9px 13px; cursor: pointer; text-decoration: none;
    transition: background .15s, border-color .15s, transform .08s;
  }
  .btn:hover { background: #23232a; border-color: rgba(255,255,255,.18); }
  .btn:active { transform: scale(.98); }
  .btn.primary { background: var(--primary); border-color: #2563eb; color: #fff; }
  .btn.primary:hover { background: var(--primary-hover); }
  .btn.danger { background: rgba(220,38,38,.12); border-color: rgba(220,38,38,.3); color: #fca5a5; }
  .btn.danger:hover { background: rgba(220,38,38,.22); }
  .btn.sm { font-size: 12.5px; padding: 7px 11px; border-radius: 9px; }

  .grid { display: grid; grid-template-columns: 1fr; gap: 16px; }
  @media (min-width: 780px) {
    .grid.with-qr { grid-template-columns: 1fr 270px; align-items: start; }
  }

  .card {
    background: var(--surface); border: 1px solid var(--border);
    border-radius: 18px; padding: 16px;
  }
  .card h2 {
    font-size: 15px; margin: 0 0 12px; display: flex; align-items: center;
    justify-content: space-between; gap: 8px;
  }

  .dropzone {
    display: flex; flex-direction: column; align-items: center; justify-content: center;
    text-align: center; gap: 6px; padding: 24px 16px; border-radius: 14px;
    border: 2px dashed rgba(255,255,255,.18); background: #141418;
    cursor: pointer; transition: all .16s ease;
  }
  .dropzone:hover, .dropzone.drag {
    background: #1b1b22; border-color: rgba(255,255,255,.35); transform: translateY(-1px);
  }
  .dropzone .big { font-size: 16px; font-weight: 700; color: #fff; }
  .dropzone .hint { font-size: 12.5px; color: var(--muted); }
  #fileInput { display: none; }

  .prog-wrap { margin-top: 12px; display: none; }
  .prog-wrap.show { display: block; }
  .prog-meta { display: flex; justify-content: space-between; font-size: 12.5px; color: var(--muted); margin-bottom: 6px; }
  .prog-bar { height: 9px; border-radius: 999px; background: var(--surface2); overflow: hidden; }
  .prog-fill { height: 100%; width: 0%; background: linear-gradient(90deg, #1d4ed8, #3b82f6); transition: width .12s linear; }

  .file-list { display: flex; flex-direction: column; gap: 9px; }
  .file-row {
    display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 10px;
    background: var(--surface2); border: 1px solid var(--border); border-radius: 13px; padding: 11px 12px;
  }
  .file-left { display: flex; align-items: center; gap: 11px; min-width: 0; flex: 1 1 220px; }
  .badge {
    width: 40px; height: 40px; border-radius: 10px; flex: 0 0 40px;
    display: grid; place-items: center; font-size: 11px; font-weight: 800; letter-spacing: .02em;
    text-transform: uppercase; background: rgba(59,130,246,.16); color: #93c5fd;
    border: 1px solid rgba(59,130,246,.3);
  }
  .badge.pdf { background: rgba(239,68,68,.15); color: #fca5a5; border-color: rgba(239,68,68,.3); }
  .badge.img { background: rgba(168,85,247,.16); color: #d8b4fe; border-color: rgba(168,85,247,.3); }
  .badge.vid { background: rgba(20,184,166,.16); color: #5eead4; border-color: rgba(20,184,166,.3); }
  .badge.zip { background: rgba(245,158,11,.16); color: #fcd34d; border-color: rgba(245,158,11,.3); }

  .fname { font-size: 14px; font-weight: 650; word-break: break-word; line-height: 1.25; }
  .fmeta { font-size: 12px; color: var(--muted); margin-top: 2px; }
  .factions { display: flex; gap: 6px; align-items: center; flex-shrink: 0; }
  .empty { text-align: center; padding: 26px 12px; color: var(--muted); font-size: 14px; }

  .qr-card { text-align: center; }
  .qr-box {
    display: inline-block; background: #fff; padding: 10px; border-radius: 14px;
    margin: 4px 0 10px; box-shadow: 0 8px 24px rgba(0,0,0,.32);
  }
  .qr-box canvas { display: block; }
  .url-chip {
    display: block; font-family: ui-monospace, SFMono-Regular, Consolas, monospace;
    font-size: 12.5px; color: #e4e4e7; background: var(--surface2);
    border: 1px solid var(--border); border-radius: 10px; padding: 8px 10px;
    word-break: break-all; margin-bottom: 8px; user-select: all;
  }
  .folder-info { font-size: 11.5px; color: var(--muted); margin-top: 10px; word-break: break-word; }

  .note-form { display: flex; gap: 8px; margin-bottom: 0; }
  .note-form input {
    flex: 1; min-width: 0; font: inherit; font-size: 14px; color: var(--text);
    background: var(--surface2); border: 1px solid var(--border); border-radius: 11px;
    padding: 10px 12px; outline: none;
  }
  .note-form input:focus { border-color: #3b82f6; }
  .note-list { display: flex; flex-direction: column; gap: 7px; }
  .note-list:not(:empty) { margin-top: 10px; }
  .note-row {
    display: flex; align-items: center; justify-content: space-between; gap: 10px;
    background: var(--surface2); border: 1px solid var(--border); border-radius: 11px; padding: 9px 11px;
    font-size: 13.5px;
  }
  .note-txt { flex: 1; min-width: 0; word-break: break-word; }
  .note-txt a { color: #93c5fd; }

  .toast {
    position: fixed; left: 50%; bottom: 18px; transform: translateX(-50%) translateY(90px);
    background: #141418; color: #fff; border: 1px solid rgba(255,255,255,.16);
    padding: 10px 18px; border-radius: 999px; font-size: 13.5px; font-weight: 600;
    box-shadow: 0 12px 30px rgba(0,0,0,.6); transition: transform .2s ease; z-index: 50;
  }
  .toast.show { transform: translateX(-50%) translateY(0); }
  .hidden { display: none !important; }
</style>
</head>
<body>
<div class="shell">
  <div class="topbar">
    <div class="brand">
      <img class="logo-img" src="/icon.png" alt="HomeTransfer">
      <div>
        <h1>HomeTransfer</h1>
        <div class="sub">PC ↔ Celular direto no Wi-Fi (salvo em Downloads)</div>
      </div>
    </div>
    <div class="top-actions">
      <span class="pill"><span class="dot"></span><span id="countPill">0 arquivos</span></span>
      <button class="btn sm hidden" id="openFolderBtn" type="button">📂 Abrir Downloads</button>
      <button class="btn sm" id="toggleQrBtn" type="button">📱 QR Code</button>
    </div>
  </div>

  <div class="grid with-qr" id="mainGrid">
    <div style="display:flex;flex-direction:column;gap:16px;min-width:0">
      <div class="card">
        <label class="dropzone" id="dropzone" for="fileInput">
          <div class="big">＋ Enviar arquivos (Celular ↔ PC)</div>
          <div class="hint">Qualquer tipo de arquivo · vai direto pra pasta Downloads do PC</div>
        </label>
        <input id="fileInput" type="file" multiple>
        <div class="prog-wrap" id="progWrap">
          <div class="prog-meta"><span id="progLabel">Enviando…</span><span id="progPct">0%</span></div>
          <div class="prog-bar"><div class="prog-fill" id="progFill"></div></div>
        </div>
      </div>

      <div class="card">
        <h2>
          <span>Arquivos disponíveis</span>
          <span style="display:flex;gap:6px">
            <a class="btn sm primary hidden" id="zipAllBtn" href="/download-all.zip">📦 Baixar tudo (.zip)</a>
            <button class="btn sm" id="refreshBtn" type="button">↻</button>
          </span>
        </h2>
        <div class="file-list" id="fileList">
          <div class="empty">Carregando…</div>
        </div>
      </div>

      <div class="card">
        <h2><span>Texto / Link rápido (PC ↔ Celular)</span></h2>
        <form class="note-form" id="noteForm">
          <input id="noteInput" type="text" placeholder="Cole um link ou texto curto para passar entre PC e celular…" maxlength="4000">
          <button class="btn primary" type="submit">Enviar</button>
        </form>
        <div class="note-list" id="noteList"></div>
      </div>
    </div>

    <div class="card qr-card" id="qrCard">
      <h2 style="justify-content:center">Abrir no celular</h2>
      <div class="qr-box"><canvas id="qrCanvas" width="198" height="198"></canvas></div>
      <div class="url-chip" id="urlChip">Detectando endereço…</div>
      <button class="btn primary sm" id="copyUrlBtn" type="button" style="width:100%">Copiar endereço</button>
      <div class="folder-info" id="folderInfo">Downloads</div>
    </div>
  </div>
</div>
<div class="toast" id="toast"></div>

<script>
(function () {
  'use strict';
  const $ = id => document.getElementById(id);
  let state = { url: location.origin + '/', isLocalPc: false, files: [], notes: [] };
  let lastSig = '';
  let toastTimer = 0;

  function notify(msg) {
    const t = $('toast');
    t.textContent = msg;
    t.classList.add('show');
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => t.classList.remove('show'), 2800);
  }

  function fmtSize(b) {
    if (b < 1024) return b + ' B';
    if (b < 1024 * 1024) return (b / 1024).toFixed(1) + ' KB';
    if (b < 1024 * 1024 * 1024) return (b / (1024 * 1024)).toFixed(1) + ' MB';
    return (b / (1024 * 1024 * 1024)).toFixed(2) + ' GB';
  }

  function esc(s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  }

  function badgeClass(ext) {
    if (ext === 'pdf') return 'pdf';
    if (['jpg','jpeg','png','webp','gif','heic','bmp','svg'].includes(ext)) return 'img';
    if (['mp4','mov','webm','mkv','avi','m4v'].includes(ext)) return 'vid';
    if (['zip','rar','7z','tar','gz'].includes(ext)) return 'zip';
    return '';
  }

  function drawQr(canvas, text) {
    var VER = [null,[16,10,1,16,0,0,[]],[28,16,1,28,0,0,[6,18]],[44,26,1,44,0,0,[6,22]],[64,18,2,32,0,0,[6,26]],[86,24,2,43,0,0,[6,30]]];
    var EXP = new Array(512), LOG = new Array(256), x = 1, i, j;
    for (i = 0; i < 255; i++) { EXP[i] = x; LOG[x] = i; x <<= 1; if (x & 0x100) x ^= 0x11d; }
    for (i = 255; i < 512; i++) EXP[i] = EXP[i - 255];
    function mul(a, b) { return a === 0 || b === 0 ? 0 : EXP[LOG[a] + LOG[b]]; }
    function rsGen(d) {
      var p = [1];
      for (var k = 0; k < d; k++) {
        var nx = new Array(p.length + 1).fill(0);
        for (var m = 0; m < p.length; m++) { nx[m] ^= p[m]; nx[m + 1] ^= mul(p[m], EXP[k]); }
        p = nx;
      }
      return p;
    }
    function rsRem(data, d) {
      var g = rsGen(d), r = new Array(d).fill(0);
      for (var k = 0; k < data.length; k++) {
        var f = data[k] ^ r[0]; r.shift(); r.push(0);
        if (f !== 0) for (var m = 0; m < d; m++) r[m] ^= mul(g[m + 1], f);
      }
      return r;
    }
    var bytes = [];
    for (i = 0; i < text.length; i++) bytes.push(text.charCodeAt(i) & 0xff);
    var v = 1; while (v < VER.length - 1 && (bytes.length + 2) > VER[v][0]) v++;
    var sp = VER[v], totalData = sp[0], ecLen = sp[1], g1N = sp[2], g1D = sp[3], align = sp[6];
    var bits = [];
    function pushBits(val, len) { for (var k = len - 1; k >= 0; k--) bits.push((val >> k) & 1); }
    pushBits(4, 4); pushBits(bytes.length, 8);
    for (i = 0; i < bytes.length; i++) pushBits(bytes[i], 8);
    for (i = 0; i < 4 && bits.length < totalData * 8; i++) bits.push(0);
    while (bits.length % 8 !== 0) bits.push(0);
    var data = [];
    for (i = 0; i < bits.length; i += 8) { var b = 0; for (j = 0; j < 8; j++) b = (b << 1) | bits[i + j]; data.push(b); }
    var pad = [0xec, 0x11], pi = 0;
    while (data.length < totalData) { data.push(pad[pi]); pi ^= 1; }
    var blocks = [], ecs = [], pos = 0;
    for (i = 0; i < g1N; i++) { var blk = data.slice(pos, pos + g1D); pos += g1D; blocks.push(blk); ecs.push(rsRem(blk, ecLen)); }
    var cw = [];
    for (i = 0; i < g1D; i++) for (j = 0; j < blocks.length; j++) cw.push(blocks[j][i]);
    for (i = 0; i < ecLen; i++) for (j = 0; j < ecs.length; j++) cw.push(ecs[j][i]);
    var n = v * 4 + 17, mat = [], isFn = [];
    for (i = 0; i < n; i++) { mat.push(new Array(n).fill(0)); isFn.push(new Array(n).fill(false)); }
    function setFn(r, c, d) { if (r >= 0 && c >= 0 && r < n && c < n) { mat[r][c] = d ? 1 : 0; isFn[r][c] = true; } }
    function finder(r0, c0) {
      for (var dr = -1; dr <= 7; dr++) for (var dc = -1; dc <= 7; dc++) {
        var dk = (dr >= 0 && dr <= 6 && dc >= 0 && dc <= 6) && (dr === 0 || dr === 6 || dc === 0 || dc === 6 || (dr >= 2 && dr <= 4 && dc >= 2 && dc <= 4));
        setFn(r0 + dr, c0 + dc, dk);
      }
    }
    finder(0,0); finder(0,n-7); finder(n-7,0);
    for (i = 0; i < align.length; i++) for (j = 0; j < align.length; j++) {
      var ar = align[i], ac = align[j]; if (isFn[ar][ac]) continue;
      for (var dr = -2; dr <= 2; dr++) for (var dc = -2; dc <= 2; dc++) setFn(ar+dr, ac+dc, Math.max(Math.abs(dr), Math.abs(dc)) !== 1);
    }
    for (i = 8; i < n - 8; i++) { setFn(6, i, i % 2 === 0); setFn(i, 6, i % 2 === 0); }
    setFn(4 * v + 9, 8, true);
    for (i = 0; i <= 8; i++) { if (!isFn[8][i]) setFn(8,i,false); if (!isFn[i][8]) setFn(i,8,false); }
    for (i = 0; i < 8; i++) { setFn(8, n-1-i, false); if (i < 7) setFn(n-1-i, 8, false); }
    var bi = 0, tb = cw.length * 8;
    for (var col = n - 1; col >= 1; col -= 2) {
      if (col === 6) col = 5;
      var up = (((col + 1) & 2) === 0);
      for (var st = 0; st < n; st++) {
        var row = up ? (n - 1 - st) : st;
        for (var dx = 0; dx < 2; dx++) {
          var cc = col - dx;
          if (!isFn[row][cc]) { mat[row][cc] = bi < tb ? ((cw[bi >> 3] >> (7 - (bi & 7))) & 1) : 0; bi++; }
        }
      }
    }
    function fmt(mk) { var r = mk; for (var k = 0; k < 10; k++) r = (r << 1) ^ ((r >>> 9) * 0x537); return ((mk << 10) | r) ^ 0x5412; }
    function applyFmt(m, mk) {
      var fb = fmt(mk), k;
      for (k = 0; k <= 5; k++) m[8][k] = (fb >>> (14 - k)) & 1;
      m[8][7] = (fb >>> 8) & 1; m[8][8] = (fb >>> 7) & 1; m[7][8] = (fb >>> 6) & 1;
      for (k = 9; k < 15; k++) m[14 - k][8] = (fb >>> (14 - k)) & 1;
      for (k = 0; k < 8; k++) m[8][n - 1 - k] = (fb >>> k) & 1;
      for (k = 0; k < 7; k++) m[n - 1 - k][8] = (fb >>> (14 - k)) & 1;
    }
    function mfn(mk, r, c) {
      if (mk===0) return (r+c)%2===0; if (mk===1) return r%2===0; if (mk===2) return c%3===0; if (mk===3) return (r+c)%3===0;
      if (mk===4) return (((r/2)|0)+((c/3)|0))%2===0; if (mk===5) return ((r*c)%2)+((r*c)%3)===0;
      if (mk===6) return ((((r*c)%2)+((r*c)%3))%2)===0; return ((((r+c)%2)+((r*c)%3))%2)===0;
    }
    function pen(m) {
      var sc = 0, r, c, run, dk = 0;
      for (r=0;r<n;r++){ run=1; for(c=0;c<n;c++){ if(m[r][c])dk++; if(c>0&&m[r][c]===m[r][c-1]){run++;if(run===5)sc+=3;else if(run>5)sc+=1;}else run=1; } }
      for (c=0;c<n;c++){ run=1; for(r=1;r<n;r++){ if(m[r][c]===m[r-1][c]){run++;if(run===5)sc+=3;else if(run>5)sc+=1;}else run=1; } }
      for (r=0;r<n-1;r++) for(c=0;c<n-1;c++){ var s=m[r][c]+m[r][c+1]+m[r+1][c]+m[r+1][c+1]; if(s===0||s===4)sc+=3; }
      return sc + Math.floor(Math.abs(Math.round(dk*100/(n*n))-50)/5)*10;
    }
    var best = null, bestS = 1e9;
    for (var mk = 0; mk < 8; mk++) {
      var cand = [];
      for (i = 0; i < n; i++) { cand.push(new Array(n)); for (j = 0; j < n; j++) cand[i][j] = isFn[i][j] ? mat[i][j] : (mat[i][j] ^ (mfn(mk,i,j)?1:0)); }
      applyFmt(cand, mk); var sc = pen(cand); if (sc < bestS) { bestS = sc; best = cand; }
    }
    var quiet = 4, total = n + quiet * 2, cell = 6, real = total * cell;
    canvas.width = real; canvas.height = real;
    var ctx = canvas.getContext('2d');
    ctx.fillStyle = '#FFFFFF'; ctx.fillRect(0, 0, real, real);
    ctx.fillStyle = '#09090B';
    for (i = 0; i < n; i++) for (j = 0; j < n; j++) if (best[i][j]) ctx.fillRect((j+quiet)*cell, (i+quiet)*cell, cell, cell);
  }

  function render() {
    const files = state.files || [];
    $('countPill').textContent = files.length + (files.length === 1 ? ' arquivo' : ' arquivos');
    $('zipAllBtn').classList.toggle('hidden', files.length < 2);
    $('openFolderBtn').classList.toggle('hidden', !state.isLocalPc);
    $('urlChip').textContent = state.url;
    $('folderInfo').textContent = 'Pasta no PC: ' + (state.folder || '');
    drawQr($('qrCanvas'), state.url);

    const fl = $('fileList');
    if (!files.length) {
      fl.innerHTML = '<div class="empty">Nenhum arquivo ainda. Envie do celular ou anexe pelo app no PC!</div>';
    } else {
      fl.innerHTML = files.map(f => {
        const fid = encodeURIComponent(f.id);
        const cls = badgeClass(f.ext);
        const tag = (f.ext || 'ARQ').slice(0, 4);
        return `<div class="file-row">
          <div class="file-left">
            <div class="badge ${cls}">${esc(tag)}</div>
            <div style="min-width:0">
              <div class="fname">${esc(f.name)}</div>
              <div class="fmeta">${fmtSize(f.size)} · ${esc(f.date)}</div>
            </div>
          </div>
          <div class="factions">
            <a class="btn sm primary" href="/download/${fid}">⬇ Baixar</a>
            <a class="btn sm" href="/view/${fid}" target="_blank" title="Abrir no navegador">👁</a>
            <button class="btn sm danger" type="button" data-del="${esc(f.id)}" data-name="${esc(f.name)}" title="Remover da lista">🗑</button>
          </div>
        </div>`;
      }).join('');
      fl.querySelectorAll('[data-del]').forEach(btn => {
        btn.addEventListener('click', () => deleteFile(btn.dataset.del, btn.dataset.name));
      });
    }

    const nl = $('noteList');
    const notes = state.notes || [];
    if (!notes.length) {
      nl.innerHTML = '';
    } else {
      nl.innerHTML = notes.map(n => {
        const isUrl = /^https?:\/\/\S+$/i.test(n.text.trim());
        const body = isUrl ? `<a href="${esc(n.text.trim())}" target="_blank" rel="noopener">${esc(n.text.trim())}</a>` : esc(n.text);
        return `<div class="note-row">
          <div class="note-txt">${body}</div>
          <button class="btn sm" type="button" data-copy="${esc(n.text)}">Copiar</button>
          <button class="btn sm danger" type="button" data-delnote="${esc(n.id)}">✕</button>
        </div>`;
      }).join('');
      nl.querySelectorAll('[data-copy]').forEach(b => b.addEventListener('click', () => copyText(b.dataset.copy)));
      nl.querySelectorAll('[data-delnote]').forEach(b => b.addEventListener('click', () => deleteNote(b.dataset.delnote)));
    }
  }

  async function refresh(force) {
    try {
      const r = await fetch('/api/files', { cache: 'no-store' });
      if (!r.ok) return;
      const d = await r.json();
      const sig = JSON.stringify([d.url, d.files, d.notes]);
      if (force || sig !== lastSig) {
        lastSig = sig;
        state = d;
        render();
      }
    } catch (e) {}
  }

  function uploadOne(file, idx, total) {
    return new Promise((resolve, reject) => {
      const xhr = new XMLHttpRequest();
      xhr.open('POST', '/api/upload', true);
      xhr.setRequestHeader('X-Local-App', '1');
      xhr.setRequestHeader('X-Filename', encodeURIComponent(file.name));
      xhr.upload.onprogress = ev => {
        if (ev.lengthComputable) {
          const pct = Math.round((ev.loaded / ev.total) * 100);
          $('progLabel').textContent = `Enviando (${idx}/${total}): ${file.name}`;
          $('progPct').textContent = pct + '%';
          $('progFill').style.width = pct + '%';
        }
      };
      xhr.onload = () => {
        if (xhr.status >= 200 && xhr.status < 300) resolve();
        else reject(new Error(xhr.responseText || ('Erro HTTP ' + xhr.status)));
      };
      xhr.onerror = () => reject(new Error('Falha de rede no envio'));
      xhr.send(file);
    });
  }

  async function handleFiles(fileList) {
    const arr = Array.from(fileList || []);
    if (!arr.length) return;
    $('progWrap').classList.add('show');
    let ok = 0;
    for (let i = 0; i < arr.length; i++) {
      $('progLabel').textContent = `Enviando (${i + 1}/${arr.length}): ${arr[i].name}`;
      $('progPct').textContent = '0%';
      $('progFill').style.width = '0%';
      try {
        await uploadOne(arr[i], i + 1, arr.length);
        ok++;
      } catch (err) {
        notify('Erro: ' + err.message);
      }
    }
    $('progWrap').classList.remove('show');
    $('fileInput').value = '';
    if (ok) {
      notify(ok === 1 ? 'Enviado direto para Downloads!' : `${ok} arquivos enviados para Downloads!`);
      await refresh(true);
    }
  }

  async function deleteFile(id, name) {
    if (!confirm(`Remover "${name}" da lista?`)) return;
    const r = await fetch('/api/file/' + encodeURIComponent(id), {
      method: 'DELETE',
      headers: { 'X-Local-App': '1' },
    });
    if (r.ok) { notify('Removido da lista'); refresh(true); }
    else notify('Não foi possível remover');
  }

  async function deleteNote(id) {
    await fetch('/api/note/' + encodeURIComponent(id), { method: 'DELETE', headers: { 'X-Local-App': '1' } });
    refresh(true);
  }

  function copyText(txt) {
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(txt).then(() => notify('Copiado!')).catch(() => fallbackCopy(txt));
    } else fallbackCopy(txt);
  }
  function fallbackCopy(txt) {
    const ta = document.createElement('textarea');
    ta.value = txt; document.body.appendChild(ta); ta.select();
    try { document.execCommand('copy'); notify('Copiado!'); } catch (e) {}
    document.body.removeChild(ta);
  }

  $('fileInput').addEventListener('change', e => handleFiles(e.target.files));
  const dz = $('dropzone');
  ['dragenter', 'dragover'].forEach(ev => dz.addEventListener(ev, e => { e.preventDefault(); dz.classList.add('drag'); }));
  ['dragleave', 'drop'].forEach(ev => dz.addEventListener(ev, e => { e.preventDefault(); dz.classList.remove('drag'); }));
  dz.addEventListener('drop', e => handleFiles(e.dataTransfer.files));

  $('refreshBtn').addEventListener('click', () => { refresh(true); notify('Lista atualizada'); });
  $('copyUrlBtn').addEventListener('click', () => copyText(state.url));

  let qrVisible = window.innerWidth >= 780;
  function syncQr() {
    $('qrCard').classList.toggle('hidden', !qrVisible);
    $('mainGrid').classList.toggle('with-qr', qrVisible);
  }
  syncQr();
  $('toggleQrBtn').addEventListener('click', () => { qrVisible = !qrVisible; syncQr(); });

  $('openFolderBtn').addEventListener('click', async () => {
    const r = await fetch('/api/open-folder', { method: 'POST', headers: { 'X-Local-App': '1' } });
    if (r.ok) notify('Pasta Downloads aberta!');
  });

  $('noteForm').addEventListener('submit', async e => {
    e.preventDefault();
    const val = $('noteInput').value.trim();
    if (!val) return;
    const r = await fetch('/api/note', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-Local-App': '1' },
      body: JSON.stringify({ text: val }),
    });
    if (r.ok) { $('noteInput').value = ''; notify('Texto enviado!'); refresh(true); }
  });

  refresh(true);
  setInterval(() => { if (!document.hidden) refresh(false); }, 2500);
})();
</script>
</body>
</html>
"""


class ReusableThreadingHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True

    def server_bind(self):
        # Skip slow reverse-DNS socket.getfqdn() lookup that freezes Windows for ~1.5s
        socket.socket  # ensure module bound
        from socketserver import TCPServer
        TCPServer.server_bind(self)
        host, port = self.server_address[:2]
        self.server_name = host or "localhost"
        self.server_port = port


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        ts = datetime.datetime.now().strftime("%H:%M:%S")
        try:
            sys.stdout.write(f"[{ts}] {self.client_address[0]} - {fmt % args}\n")
            sys.stdout.flush()
        except Exception:
            pass

    def _send_json(self, code: int, obj: dict):
        data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def _send_text(self, code: int, msg: str):
        data = msg.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _guard_lan(self) -> bool:
        if not is_lan(self.client_address[0]):
            self._send_text(403, "Acesso permitido somente na rede local.")
            return False
        return True

    def _guard_csrf(self) -> bool:
        if self.headers.get("X-Local-App") != "1":
            self._send_text(403, "Cabecalho X-Local-App ausente.")
            return False
        return True

    def do_GET(self):
        if not self._guard_lan():
            return
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        lan_ip = detect_lan_ip()
        base_url = f"http://{lan_ip}:{PORT}/"

        if path in ("/", "/index.html"):
            data = HTML_PAGE.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)
            return

        if path == "/icon.png":
            p = resource_path("hometransfer.png")
            if not p.exists():
                self._send_text(404, "Icone ausente")
                return
            data = p.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "image/png")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "public, max-age=3600")
            self.end_headers()
            self.wfile.write(data)
            return

        if path == "/api/ping":
            self._send_json(200, {
                "ok": True,
                "app": "HomeTransfer",
                "url": base_url,
                "folder": str(DOWNLOADS_DIR),
            })
            return

        if path == "/api/files":
            self._send_json(200, {
                "ok": True,
                "url": base_url,
                "folder": str(DOWNLOADS_DIR),
                "isLocalPc": is_local_pc(self.client_address[0], lan_ip),
                "files": list_shared_files(),
                "notes": get_notes(),
            })
            return

        if path == "/download-all.zip":
            tmp_zip = STATE_DIR / f".bundle-{uuid.uuid4().hex[:8]}.zip"
            try:
                used = set()
                with zipfile.ZipFile(tmp_zip, "w", zipfile.ZIP_DEFLATED) as zf:
                    for item in list_shared_files():
                        p = pathlib.Path(item["path"])
                        if not p.is_file():
                            continue
                        arc = p.name
                        idx = 2
                        while arc in used:
                            arc = f"{p.stem} ({idx}){p.suffix}"
                            idx += 1
                        used.add(arc)
                        zf.write(p, arcname=arc)
                sz = tmp_zip.stat().st_size
                self.send_response(200)
                self.send_header("Content-Type", "application/zip")
                self.send_header("Content-Disposition", 'attachment; filename="HomeTransfer-Arquivos.zip"')
                self.send_header("Content-Length", str(sz))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                with open(tmp_zip, "rb") as f:
                    while True:
                        chunk = f.read(CHUNK_SIZE)
                        if not chunk:
                            break
                        self.wfile.write(chunk)
            finally:
                try:
                    tmp_zip.unlink(missing_ok=True)
                except Exception:
                    pass
            return

        if path.startswith("/download/") or path.startswith("/view/"):
            mode, _, raw_id = path.lstrip("/").partition("/")
            fid = urllib.parse.unquote(raw_id)
            entry = get_entry_by_id(fid)
            if not entry:
                self._send_text(404, "Arquivo não encontrado.")
                return
            target = pathlib.Path(entry["path"])
            if not target.exists() or not target.is_file():
                self._send_text(404, "Arquivo não encontrado.")
                return
            ctype, _ = mimetypes.guess_type(target.name)
            if not ctype:
                ctype = "application/octet-stream"
            disp = "attachment" if mode == "download" else "inline"
            ascii_fallback = target.name.encode("ascii", "ignore").decode("ascii").replace('"', "_") or "arquivo"
            utf8_quoted = urllib.parse.quote(target.name, safe="")
            sz = target.stat().st_size
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Disposition", f'{disp}; filename="{ascii_fallback}"; filename*=UTF-8\'\'{utf8_quoted}')
            self.send_header("Content-Length", str(sz))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            with open(target, "rb") as f:
                while True:
                    chunk = f.read(CHUNK_SIZE)
                    if not chunk:
                        break
                    try:
                        self.wfile.write(chunk)
                    except (BrokenPipeError, ConnectionResetError):
                        break
            return

        self._send_text(404, "Não encontrado.")

    def do_POST(self):
        if not self._guard_lan() or not self._guard_csrf():
            return
        path = urllib.parse.urlparse(self.path).path
        lan_ip = detect_lan_ip()

        if path == "/api/upload":
            try:
                length = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                self._send_text(400, "Content-Length inválido.")
                return
            if length < 0 or length > MAX_UPLOAD_BYTES:
                self._send_text(413, "Tamanho de arquivo inválido ou acima de 4 GB.")
                return
            fname = sanitize_filename(self.headers.get("X-Filename", ""))
            part = STATE_DIR / f".{uuid.uuid4().hex[:10]}.uploading.part"
            remaining = length
            try:
                with open(part, "wb") as out:
                    while remaining > 0:
                        chunk = self.rfile.read(min(CHUNK_SIZE, remaining))
                        if not chunk:
                            raise IOError("Conexão interrompida durante envio.")
                        out.write(chunk)
                        remaining -= len(chunk)
                with LOCK:
                    dest = unique_download_path(fname)
                    shutil.move(str(part), str(dest))
                entry = register_file(dest, source="phone")
                self._send_json(200, {"ok": True, "id": entry["id"], "name": dest.name, "size": length})
            except Exception as exc:
                try:
                    part.unlink(missing_ok=True)
                except Exception:
                    pass
                self._send_text(500, f"Erro ao salvar arquivo: {exc}")
            return

        if path == "/api/note":
            try:
                length = min(int(self.headers.get("Content-Length", "0")), 32768)
                body = json.loads(self.rfile.read(length).decode("utf-8"))
                entry = add_note(body.get("text", ""))
                if not entry:
                    self._send_text(400, "Texto vazio.")
                    return
                self._send_json(200, {"ok": True, "note": entry})
            except Exception as exc:
                self._send_text(400, str(exc))
            return

        if path == "/api/open-folder":
            if not is_local_pc(self.client_address[0], lan_ip):
                self._send_text(403, "Somente no PC.")
                return
            try:
                os.startfile(str(DOWNLOADS_DIR))
                self._send_json(200, {"ok": True})
            except Exception as exc:
                self._send_text(500, str(exc))
            return

        if path == "/api/shutdown":
            if not is_local_pc(self.client_address[0], lan_ip):
                self._send_text(403, "Somente no PC.")
                return
            self._send_json(200, {"ok": True})
            if SHUTDOWN_HOOK:
                threading.Thread(target=SHUTDOWN_HOOK, daemon=True).start()
            elif SERVER_REF:
                threading.Thread(target=SERVER_REF.shutdown, daemon=True).start()
            return

        self._send_text(404, "Rota não encontrada.")

    def do_DELETE(self):
        if not self._guard_lan() or not self._guard_csrf():
            return
        path = urllib.parse.urlparse(self.path).path

        if path.startswith("/api/file/"):
            fid = urllib.parse.unquote(path[len("/api/file/"):])
            if not unregister_file(fid, delete_from_disk=False):
                self._send_text(404, "Arquivo não encontrado.")
                return
            self._send_json(200, {"ok": True})
            return

        if path.startswith("/api/note/"):
            nid = path[len("/api/note/"):]
            delete_note(nid)
            self._send_json(200, {"ok": True})
            return

        self._send_text(404, "Rota não encontrada.")


class EmbeddedServer:
    """In-process controller to start, stop, and restart the HTTP server cleanly."""

    def __init__(self, port: int = PORT):
        self.port = port
        self._lock = threading.Lock()
        self._httpd = None
        self._thread = None
        self._running = False
        self.on_state_change = None

    @property
    def running(self) -> bool:
        return self._running

    def url(self) -> str:
        return f"http://{detect_lan_ip()}:{self.port}/"

    def start(self):
        global SERVER_REF, SHUTDOWN_HOOK
        with self._lock:
            if self._running:
                return True, self.url()
            try:
                httpd = ReusableThreadingHTTPServer(("0.0.0.0", self.port), Handler)
            except OSError as exc:
                return False, f"Porta {self.port} ocupada ou bloqueada: {exc}"
            self._httpd = httpd
            self._running = True
            SERVER_REF = httpd
            SHUTDOWN_HOOK = self.stop
            url_str = self.url()

            def _serve():
                try:
                    httpd.serve_forever(poll_interval=0.25)
                finally:
                    try:
                        httpd.server_close()
                    except Exception:
                        pass
                    with self._lock:
                        if self._httpd is httpd:
                            self._httpd = None
                            self._running = False
                    if self.on_state_change:
                        try:
                            self.on_state_change(False)
                        except Exception:
                            pass

            self._thread = threading.Thread(target=_serve, name="HomeTransferHTTP", daemon=True)
            self._thread.start()
        if self.on_state_change:
            try:
                self.on_state_change(True)
            except Exception:
                pass
        return True, url_str

    def stop(self):
        global SERVER_REF
        with self._lock:
            httpd = self._httpd
            th = self._thread
            self._httpd = None
            self._running = False
            if SERVER_REF is httpd:
                SERVER_REF = None
        if httpd is not None:
            try:
                httpd.shutdown()
            except Exception:
                pass
            try:
                httpd.server_close()
            except Exception:
                pass
        if th is not None and th.is_alive() and th is not threading.current_thread():
            th.join(timeout=2.0)
        if self.on_state_change:
            try:
                self.on_state_change(False)
            except Exception:
                pass


def main():
    global SERVER_REF
    lan_ip = detect_lan_ip()
    srv = ReusableThreadingHTTPServer(("0.0.0.0", PORT), Handler)
    SERVER_REF = srv
    print(f"HomeTransfer rodando em http://{lan_ip}:{PORT}/ (Downloads: {DOWNLOADS_DIR})", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()


if __name__ == "__main__":
    main()
