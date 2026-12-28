#!/usr/bin/env python3
"""
HomeTransfer — App & Servidor Local Wi-Fi (PC <-> Celular)
- Envio e download bidirecional em qualidade original (streaming até 4 GB)
- QR Code embutido na interface (zero dependências externas)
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
import subprocess
import sys
import threading
import time
import urllib.parse
import uuid
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PORT = int(os.environ.get("TRANSFER_PORT", "8766"))
APP_DIR = pathlib.Path(__file__).resolve().parent
SHARE_DIR = pathlib.Path(os.environ.get("TRANSFER_DIR") or (pathlib.Path.home() / "Downloads" / "Transferir-Celular"))
SHARE_DIR.mkdir(parents=True, exist_ok=True)
MAX_UPLOAD_BYTES = 4 * 1024 * 1024 * 1024  # 4 GB
CHUNK_SIZE = 256 * 1024

LOCK = threading.Lock()
NOTES = []  # [{"id", "text", "at"}]
SERVER_REF = None


def detect_lan_ip() -> str:
    # Prefer actual Wi-Fi/LAN IPv4 (192.168.x.x / 10.x.x.x)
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


def unique_path(filename: str) -> pathlib.Path:
    base = SHARE_DIR / filename
    if not base.exists():
        return base
    stem = base.stem
    suf = base.suffix
    idx = 2
    while True:
        cand = SHARE_DIR / f"{stem} ({idx}){suf}"
        if not cand.exists():
            return cand
        idx += 1


def safe_resolve(filename: str):
    if not filename or "/" in filename or "\\" in filename or filename in (".", ".."):
        return None
    target = (SHARE_DIR / filename).resolve()
    try:
        if target.parent != SHARE_DIR.resolve():
            return None
    except Exception:
        return None
    return target


def list_shared_files():
    items = []
    for p in SHARE_DIR.iterdir():
        if not p.is_file() or p.name.endswith(".uploading.part"):
            continue
        try:
            st = p.stat()
            ext = p.suffix.lower().lstrip(".")
            items.append({
                "name": p.name,
                "size": st.st_size,
                "mtime": int(st.st_mtime),
                "date": datetime.datetime.fromtimestamp(st.st_mtime).strftime("%d/%m %H:%M"),
                "ext": ext,
            })
        except OSError:
            continue
    items.sort(key=lambda x: x["mtime"], reverse=True)
    return items


HTML_PAGE = r"""<!doctype html>
<html lang="pt-BR">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<title>HomeTransfer · PC ↔ Celular</title>
<link rel="icon" href="data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 64 64'%3E%3Cdefs%3E%3ClinearGradient id='g' x1='0' y1='0' x2='1' y2='1'%3E%3Cstop offset='0' stop-color='%232563eb'/%3E%3Cstop offset='1' stop-color='%230d9488'/%3E%3C/linearGradient%3E%3C/defs%3E%3Crect width='64' height='64' rx='16' fill='url(%23g)'/%3E%3Cpath d='M16 24h26l-7-7 3-3 12 12-12 12-3-3 7-7H16v-4zm32 16H22l7 7-3 3-12-12 12-12 3 3-7 7h26v4z' fill='%23fff'/%3E%3C/svg%3E">
<style>
  :root {
    --bg: #0b1120;
    --surface: #121b2f;
    --surface2: #19253f;
    --border: rgba(148,163,184,.18);
    --text: #f1f5f9;
    --muted: #94a3b8;
    --primary: #3b82f6;
    --primary-hover: #2563eb;
    --teal: #14b8a6;
    --danger: #ef4444;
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
  .logo {
    width: 40px; height: 40px; border-radius: 12px; flex: 0 0 40px;
    background: linear-gradient(135deg, #2563eb, #0d9488);
    display: grid; place-items: center; font-size: 20px; font-weight: 800; color: #fff;
    box-shadow: 0 6px 18px rgba(37,99,235,.32);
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
  .btn:hover { background: #223254; border-color: rgba(148,163,184,.35); }
  .btn:active { transform: scale(.98); }
  .btn.primary { background: var(--primary); border-color: #60a5fa; color: #fff; }
  .btn.primary:hover { background: var(--primary-hover); }
  .btn.teal { background: #0f766e; border-color: #14b8a6; color: #fff; }
  .btn.teal:hover { background: #0d9488; }
  .btn.danger { background: rgba(239,68,68,.12); border-color: rgba(239,68,68,.35); color: #fca5a5; }
  .btn.danger:hover { background: rgba(239,68,68,.22); }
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

  /* Dropzone */
  .dropzone {
    display: flex; flex-direction: column; align-items: center; justify-content: center;
    text-align: center; gap: 6px; padding: 24px 16px; border-radius: 14px;
    border: 2px dashed rgba(59,130,246,.55); background: rgba(37,99,235,.09);
    cursor: pointer; transition: all .16s ease;
  }
  .dropzone:hover, .dropzone.drag {
    background: rgba(37,99,235,.18); border-color: #60a5fa; transform: translateY(-1px);
  }
  .dropzone .big { font-size: 16px; font-weight: 700; color: #fff; }
  .dropzone .hint { font-size: 12.5px; color: var(--muted); }
  #fileInput { display: none; }

  .prog-wrap { margin-top: 12px; display: none; }
  .prog-wrap.show { display: block; }
  .prog-meta { display: flex; justify-content: space-between; font-size: 12.5px; color: var(--muted); margin-bottom: 6px; }
  .prog-bar { height: 9px; border-radius: 999px; background: var(--surface2); overflow: hidden; }
  .prog-fill { height: 100%; width: 0%; background: linear-gradient(90deg, #3b82f6, #14b8a6); transition: width .12s linear; }

  /* Files list */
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

  /* QR Card */
  .qr-card { text-align: center; }
  .qr-box {
    display: inline-block; background: #fff; padding: 10px; border-radius: 14px;
    margin: 4px 0 10px; box-shadow: 0 8px 24px rgba(0,0,0,.32);
  }
  .qr-box canvas { display: block; }
  .url-chip {
    display: block; font-family: ui-monospace, SFMono-Regular, Consolas, monospace;
    font-size: 12.5px; color: #93c5fd; background: var(--surface2);
    border: 1px solid var(--border); border-radius: 10px; padding: 8px 10px;
    word-break: break-all; margin-bottom: 8px; user-select: all;
  }
  .folder-info { font-size: 11.5px; color: var(--muted); margin-top: 10px; word-break: break-word; }

  /* Quick notes */
  .note-form { display: flex; gap: 8px; margin-bottom: 10px; }
  .note-form input {
    flex: 1; min-width: 0; font: inherit; font-size: 14px; color: var(--text);
    background: var(--surface2); border: 1px solid var(--border); border-radius: 11px;
    padding: 10px 12px; outline: none;
  }
  .note-form input:focus { border-color: var(--primary); }
  .note-list { display: flex; flex-direction: column; gap: 7px; }
  .note-row {
    display: flex; align-items: center; justify-content: space-between; gap: 10px;
    background: var(--surface2); border: 1px solid var(--border); border-radius: 11px; padding: 9px 11px;
    font-size: 13.5px;
  }
  .note-txt { flex: 1; min-width: 0; word-break: break-word; }
  .note-txt a { color: #93c5fd; }

  .toast {
    position: fixed; left: 50%; bottom: 18px; transform: translateX(-50%) translateY(90px);
    background: #0f172a; color: #fff; border: 1px solid rgba(59,130,246,.45);
    padding: 10px 18px; border-radius: 999px; font-size: 13.5px; font-weight: 600;
    box-shadow: 0 12px 30px rgba(0,0,0,.5); transition: transform .2s ease; z-index: 50;
  }
  .toast.show { transform: translateX(-50%) translateY(0); }
  .hidden { display: none !important; }
</style>
</head>
<body>
<div class="shell">
  <div class="topbar">
    <div class="brand">
      <div class="logo">⇄</div>
      <div>
        <h1>HomeTransfer</h1>
        <div class="sub" id="subLine">PC ↔ Celular direto no Wi-Fi (qualidade original)</div>
      </div>
    </div>
    <div class="top-actions">
      <span class="pill"><span class="dot"></span><span id="countPill">0 arquivos</span></span>
      <button class="btn sm hidden" id="openFolderBtn" type="button">📂 Abrir pasta no PC</button>
      <button class="btn sm" id="toggleQrBtn" type="button">📱 QR Code</button>
      <button class="btn sm danger hidden" id="stopServerBtn" type="button" title="Encerrar servidor em segundo plano">⏻</button>
    </div>
  </div>

  <div class="grid with-qr" id="mainGrid">
    <div style="display:flex;flex-direction:column;gap:16px;min-width:0">
      <div class="card">
        <label class="dropzone" id="dropzone" for="fileInput">
          <div class="big">＋ Enviar arquivos (Celular ↔ PC)</div>
          <div class="hint">Toque para escolher ou arraste aqui · fotos, vídeos, PDFs, qualquer arquivo</div>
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
            <a class="btn sm teal hidden" id="zipAllBtn" href="/download-all.zip">📦 Baixar tudo (.zip)</a>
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
      <div class="folder-info" id="folderInfo">Pasta: Downloads\Transferir-Celular</div>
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

  // Built-in pure JS QR encoder (Versions 1..5, ECC Level M)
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
    ctx.fillStyle = '#0A0F1A';
    for (i = 0; i < n; i++) for (j = 0; j < n; j++) if (best[i][j]) ctx.fillRect((j+quiet)*cell, (i+quiet)*cell, cell, cell);
  }

  function render() {
    const files = state.files || [];
    $('countPill').textContent = files.length + (files.length === 1 ? ' arquivo' : ' arquivos');
    $('zipAllBtn').classList.toggle('hidden', files.length < 2);
    $('openFolderBtn').classList.toggle('hidden', !state.isLocalPc);
    $('stopServerBtn').classList.toggle('hidden', !state.isLocalPc);
    $('urlChip').textContent = state.url;
    $('folderInfo').textContent = 'Pasta no PC: ' + (state.folder || '');
    drawQr($('qrCanvas'), state.url);

    const fl = $('fileList');
    if (!files.length) {
      fl.innerHTML = '<div class="empty">Nenhum arquivo ainda. Envie do celular ou arraste do PC aqui em cima!</div>';
    } else {
      fl.innerHTML = files.map(f => {
        const enc = encodeURIComponent(f.name);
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
            <a class="btn sm primary" href="/download/${enc}">⬇ Baixar</a>
            <a class="btn sm" href="/view/${enc}" target="_blank" title="Abrir no navegador">👁</a>
            <button class="btn sm danger" type="button" data-del="${esc(f.name)}" title="Apagar">🗑</button>
          </div>
        </div>`;
      }).join('');
      fl.querySelectorAll('[data-del]').forEach(btn => {
        btn.addEventListener('click', () => deleteFile(btn.dataset.del));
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
      notify(ok === 1 ? 'Arquivo enviado!' : `${ok} arquivos enviados!`);
      await refresh(true);
    }
  }

  async function deleteFile(name) {
    if (!confirm(`Apagar "${name}" da pasta compartilhada?`)) return;
    const r = await fetch('/api/file/' + encodeURIComponent(name), {
      method: 'DELETE',
      headers: { 'X-Local-App': '1' },
    });
    if (r.ok) { notify('Arquivo apagado'); refresh(true); }
    else notify('Não foi possível apagar');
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

  // Events
  $('fileInput').addEventListener('change', e => handleFiles(e.target.files));
  const dz = $('dropzone');
  ['dragenter', 'dragover'].forEach(ev => dz.addEventListener(ev, e => { e.preventDefault(); dz.classList.add('drag'); }));
  ['dragleave', 'drop'].forEach(ev => dz.addEventListener(ev, e => { e.preventDefault(); dz.classList.remove('drag'); }));
  dz.addEventListener('drop', e => handleFiles(e.dataTransfer.files));

  $('refreshBtn').addEventListener('click', () => { refresh(true); notify('Lista atualizada'); });
  $('copyUrlBtn').addEventListener('click', () => copyText(state.url));

  // Hide QR by default on narrow phone screens (keep visible on PC)
  let qrVisible = window.innerWidth >= 780;
  function syncQr() {
    $('qrCard').classList.toggle('hidden', !qrVisible);
    $('mainGrid').classList.toggle('with-qr', qrVisible);
  }
  syncQr();
  $('toggleQrBtn').addEventListener('click', () => { qrVisible = !qrVisible; syncQr(); });

  $('openFolderBtn').addEventListener('click', async () => {
    const r = await fetch('/api/open-folder', { method: 'POST', headers: { 'X-Local-App': '1' } });
    if (r.ok) notify('Pasta aberta no Windows!');
  });

  $('stopServerBtn').addEventListener('click', async () => {
    if (!confirm('Desligar o servidor de transferência? (Basta clicar no ícone da área de trabalho para abrir de novo.)')) return;
    await fetch('/api/shutdown', { method: 'POST', headers: { 'X-Local-App': '1' } }).catch(() => {});
    notify('Servidor encerrado');
    setTimeout(() => window.close(), 600);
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

        if path == "/api/ping":
            self._send_json(200, {
                "ok": True,
                "app": "HomeTransfer",
                "url": base_url,
                "folder": str(SHARE_DIR),
            })
            return

        if path == "/api/files":
            with LOCK:
                notes_copy = list(NOTES)
            self._send_json(200, {
                "ok": True,
                "url": base_url,
                "folder": str(SHARE_DIR),
                "isLocalPc": is_local_pc(self.client_address[0], lan_ip),
                "files": list_shared_files(),
                "notes": notes_copy,
            })
            return

        if path == "/download-all.zip":
            tmp_zip = SHARE_DIR / f".bundle-{uuid.uuid4().hex[:8]}.uploading.part"
            try:
                with zipfile.ZipFile(tmp_zip, "w", zipfile.ZIP_DEFLATED) as zf:
                    for p in SHARE_DIR.iterdir():
                        if p.is_file() and not p.name.endswith(".uploading.part"):
                            zf.write(p, arcname=p.name)
                sz = tmp_zip.stat().st_size
                self.send_response(200)
                self.send_header("Content-Type", "application/zip")
                self.send_header("Content-Disposition", 'attachment; filename="Arquivos-Transferidos.zip"')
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
            mode, _, raw_name = path.lstrip("/").partition("/")
            fname = urllib.parse.unquote(raw_name)
            target = safe_resolve(fname)
            if not target or not target.exists() or not target.is_file():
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
            part = SHARE_DIR / f".{uuid.uuid4().hex[:10]}.uploading.part"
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
                    dest = unique_path(fname)
                    shutil.move(str(part), str(dest))
                self._send_json(200, {"ok": True, "name": dest.name, "size": length})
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
                txt = str(body.get("text", "")).strip()
                if not txt:
                    self._send_text(400, "Texto vazio.")
                    return
                entry = {
                    "id": uuid.uuid4().hex[:8],
                    "text": txt[:4000],
                    "at": datetime.datetime.now().strftime("%H:%M"),
                }
                with LOCK:
                    NOTES.insert(0, entry)
                    del NOTES[12:]
                self._send_json(200, {"ok": True, "note": entry})
            except Exception as exc:
                self._send_text(400, str(exc))
            return

        if path == "/api/open-folder":
            if not is_local_pc(self.client_address[0], lan_ip):
                self._send_text(403, "Somente no PC.")
                return
            try:
                os.startfile(str(SHARE_DIR))
                self._send_json(200, {"ok": True})
            except Exception as exc:
                self._send_text(500, str(exc))
            return

        if path == "/api/shutdown":
            if not is_local_pc(self.client_address[0], lan_ip):
                self._send_text(403, "Somente no PC.")
                return
            self._send_json(200, {"ok": True})
            if SERVER_REF:
                threading.Thread(target=SERVER_REF.shutdown, daemon=True).start()
            return

        self._send_text(404, "Rota não encontrada.")

    def do_DELETE(self):
        if not self._guard_lan() or not self._guard_csrf():
            return
        path = urllib.parse.urlparse(self.path).path

        if path.startswith("/api/file/"):
            fname = urllib.parse.unquote(path[len("/api/file/"):])
            target = safe_resolve(fname)
            if not target or not target.exists():
                self._send_text(404, "Arquivo não encontrado.")
                return
            try:
                target.unlink()
                self._send_json(200, {"ok": True})
            except Exception as exc:
                self._send_text(500, str(exc))
            return

        if path.startswith("/api/note/"):
            nid = path[len("/api/note/"):]
            with LOCK:
                NOTES[:] = [n for n in NOTES if n["id"] != nid]
            self._send_json(200, {"ok": True})
            return

        self._send_text(404, "Rota não encontrada.")


def main():
    global SERVER_REF
    lan_ip = detect_lan_ip()
    srv = ReusableThreadingHTTPServer(("0.0.0.0", PORT), Handler)
    SERVER_REF = srv
    print(f"HomeTransfer rodando em http://{lan_ip}:{PORT}/ (Pasta: {SHARE_DIR})", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()


if __name__ == "__main__":
    main()
