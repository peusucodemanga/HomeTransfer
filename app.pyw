#!/usr/bin/env python3
"""
HomeTransfer — Aplicativo Nativo Desktop (PC <-> Celular)
Abre uma janela nativa do Windows (sem navegador) com:
- Anexar qualquer tipo de arquivo (PDF, foto, vídeo, ZIP, APK, EXE, etc.)
- Lista em tempo real dos arquivos recebidos do celular e enviados do PC
- QR Code nativo para abrir o link local no celular
- Envio rápido de links/textos entre PC e celular
- Controle do servidor local Wi-Fi
"""
import ctypes
import datetime
import json
import os
import pathlib
import shutil
import subprocess
import sys
import threading
import time
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
import urllib.parse
import urllib.request
import webbrowser

PORT = int(os.environ.get("TRANSFER_PORT", "8766"))
APP_DIR = pathlib.Path(__file__).resolve().parent
SERVER_PY = APP_DIR / "server.py"
ICON_PATH = APP_DIR / "transferir.ico"
SHARE_DIR = pathlib.Path(os.environ.get("TRANSFER_DIR") or (pathlib.Path.home() / "Downloads" / "Transferir-Celular"))
SHARE_DIR.mkdir(parents=True, exist_ok=True)


def find_python_exe() -> str:
    cur = pathlib.Path(sys.executable)
    if cur.name.lower() == "pythonw.exe":
        sib = cur.with_name("python.exe")
        if sib.exists():
            return str(sib)
    return str(cur)

# ── Pure-Python ISO/IEC 18004 QR Code Encoder (Versions 1..5, ECC Level M) ──
_QR_VER = [
    None,
    (16, 10, 1, 16, []),
    (28, 16, 1, 28, [6, 18]),
    (44, 26, 1, 44, [6, 22]),
    (64, 18, 2, 32, [6, 26]),
    (86, 24, 2, 43, [6, 30]),
]
_EXP = [0] * 512
_LOG = [0] * 256
_x = 1
for _i in range(255):
    _EXP[_i] = _x
    _LOG[_x] = _i
    _x <<= 1
    if _x & 0x100:
        _x ^= 0x11D
for _i in range(255, 512):
    _EXP[_i] = _EXP[_i - 255]


def _gf_mul(a: int, b: int) -> int:
    return 0 if (a == 0 or b == 0) else _EXP[_LOG[a] + _LOG[b]]


def _rs_gen(deg: int):
    poly = [1]
    for i in range(deg):
        nx = [0] * (len(poly) + 1)
        for j, p in enumerate(poly):
            nx[j] ^= p
            nx[j + 1] ^= _gf_mul(p, _EXP[i])
        poly = nx
    return poly


def _rs_rem(data, deg: int):
    g = _rs_gen(deg)
    r = [0] * deg
    for d in data:
        f = d ^ r[0]
        r = r[1:] + [0]
        if f:
            for j in range(deg):
                r[j] ^= _gf_mul(g[j + 1], f)
    return r


def qr_matrix(text: str):
    raw = text.encode("utf-8")
    v = 1
    while v < len(_QR_VER) - 1 and (len(raw) + 2) > _QR_VER[v][0]:
        v += 1
    total_data, ec_len, g1_n, g1_d, align = _QR_VER[v]

    bits = []
    def push_bits(val, ln):
        for k in range(ln - 1, -1, -1):
            bits.append((val >> k) & 1)

    push_bits(4, 4)
    push_bits(len(raw), 8)
    for b in raw:
        push_bits(b, 8)
    for _ in range(min(4, total_data * 8 - len(bits))):
        bits.append(0)
    while len(bits) % 8:
        bits.append(0)

    data = []
    for i in range(0, len(bits), 8):
        val = 0
        for j in range(8):
            val = (val << 1) | bits[i + j]
        data.append(val)
    pad = (0xEC, 0x11)
    pi = 0
    while len(data) < total_data:
        data.append(pad[pi])
        pi ^= 1

    blocks, ecs = [], []
    pos = 0
    for _ in range(g1_n):
        blk = data[pos : pos + g1_d]
        pos += g1_d
        blocks.append(blk)
        ecs.append(_rs_rem(blk, ec_len))

    cw = []
    for i in range(g1_d):
        for blk in blocks:
            cw.append(blk[i])
    for i in range(ec_len):
        for ec in ecs:
            cw.append(ec[i])

    n = v * 4 + 17
    mat = [[0] * n for _ in range(n)]
    is_fn = [[False] * n for _ in range(n)]

    def set_fn(r, c, dark):
        if 0 <= r < n and 0 <= c < n:
            mat[r][c] = 1 if dark else 0
            is_fn[r][c] = True

    def finder(r0, c0):
        for dr in range(-1, 8):
            for dc in range(-1, 8):
                dk = (0 <= dr <= 6 and 0 <= dc <= 6) and (
                    dr in (0, 6) or dc in (0, 6) or (2 <= dr <= 4 and 2 <= dc <= 4)
                )
                set_fn(r0 + dr, c0 + dc, dk)

    finder(0, 0)
    finder(0, n - 7)
    finder(n - 7, 0)

    for ar in align:
        for ac in align:
            if is_fn[ar][ac]:
                continue
            for dr in range(-2, 3):
                for dc in range(-2, 3):
                    set_fn(ar + dr, ac + dc, max(abs(dr), abs(dc)) != 1)

    for i in range(8, n - 8):
        set_fn(6, i, i % 2 == 0)
        set_fn(i, 6, i % 2 == 0)
    set_fn(4 * v + 9, 8, True)
    for i in range(9):
        if not is_fn[8][i]:
            set_fn(8, i, False)
        if not is_fn[i][8]:
            set_fn(i, 8, False)
    for i in range(8):
        set_fn(8, n - 1 - i, False)
        if i < 7:
            set_fn(n - 1 - i, 8, False)

    bi = 0
    tb = len(cw) * 8
    col = n - 1
    while col >= 1:
        if col == 6:
            col = 5
        up = ((col + 1) & 2) == 0
        for step in range(n):
            row = (n - 1 - step) if up else step
            for dx in range(2):
                cc = col - dx
                if not is_fn[row][cc]:
                    mat[row][cc] = ((cw[bi >> 3] >> (7 - (bi & 7))) & 1) if bi < tb else 0
                    bi += 1
        col -= 2

    def fmt_bits(mask):
        r = mask
        for _ in range(10):
            r = (r << 1) ^ ((r >> 9) * 0x537)
        return ((mask << 10) | r) ^ 0x5412

    def apply_fmt(m, mask):
        fb = fmt_bits(mask)
        for k in range(6):
            m[8][k] = (fb >> (14 - k)) & 1
        m[8][7] = (fb >> 8) & 1
        m[8][8] = (fb >> 7) & 1
        m[7][8] = (fb >> 6) & 1
        for k in range(9, 15):
            m[14 - k][8] = (fb >> (14 - k)) & 1
        for k in range(8):
            m[8][n - 1 - k] = (fb >> k) & 1
        for k in range(7):
            m[n - 1 - k][8] = (fb >> (14 - k)) & 1

    def mfn(mk, r, c):
        if mk == 0: return (r + c) % 2 == 0
        if mk == 1: return r % 2 == 0
        if mk == 2: return c % 3 == 0
        if mk == 3: return (r + c) % 3 == 0
        if mk == 4: return ((r // 2) + (c // 3)) % 2 == 0
        if mk == 5: return ((r * c) % 2) + ((r * c) % 3) == 0
        if mk == 6: return (((r * c) % 2) + ((r * c) % 3)) % 2 == 0
        return (((r + c) % 2) + ((r * c) % 3)) % 2 == 0

    def penalty(m):
        sc = 0
        dk = 0
        for r in range(n):
            run = 1
            for c in range(n):
                if m[r][c]:
                    dk += 1
                if c > 0 and m[r][c] == m[r][c - 1]:
                    run += 1
                    sc += 3 if run == 5 else (1 if run > 5 else 0)
                else:
                    run = 1
        for c in range(n):
            run = 1
            for r in range(1, n):
                if m[r][c] == m[r - 1][c]:
                    run += 1
                    sc += 3 if run == 5 else (1 if run > 5 else 0)
                else:
                    run = 1
        for r in range(n - 1):
            for c in range(n - 1):
                s = m[r][c] + m[r][c + 1] + m[r + 1][c] + m[r + 1][c + 1]
                if s in (0, 4):
                    sc += 3
        pct = abs(round(dk * 100 / (n * n)) - 50)
        sc += (pct // 5) * 10
        return sc

    best, best_s = None, 10**9
    for mk in range(8):
        cand = [
            [mat[r][c] if is_fn[r][c] else (mat[r][c] ^ (1 if mfn(mk, r, c) else 0)) for c in range(n)]
            for r in range(n)
        ]
        apply_fmt(cand, mk)
        sc = penalty(cand)
        if sc < best_s:
            best_s = sc
            best = cand
    return best


# ── Server helpers ──
def ping_server():
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{PORT}/api/ping", timeout=1.2) as r:
            if r.status == 200:
                return json.loads(r.read().decode("utf-8"))
    except Exception:
        return None
    return None


def start_server_bg():
    info = ping_server()
    if info and info.get("ok"):
        return info
    flags = (0x08000000 | 0x00000200) if os.name == "nt" else 0  # CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP
    exe = find_python_exe()
    log_file = open(APP_DIR / "server.log", "a", encoding="utf-8")
    subprocess.Popen(
        [exe, str(SERVER_PY)],
        cwd=str(APP_DIR),
        stdin=subprocess.DEVNULL,
        stdout=log_file,
        stderr=log_file,
        creationflags=flags,
        close_fds=True,
    )
    for _ in range(30):
        time.sleep(0.15)
        info = ping_server()
        if info and info.get("ok"):
            return info
    return {"ok": False, "url": f"http://127.0.0.1:{PORT}/"}


def stop_server_bg():
    try:
        req = urllib.request.Request(
            f"http://127.0.0.1:{PORT}/api/shutdown",
            method="POST",
            headers={"X-Local-App": "1"},
        )
        urllib.request.urlopen(req, timeout=2)
        return True
    except Exception:
        return False


def fmt_size(b: int) -> str:
    if b < 1024:
        return f"{b} B"
    if b < 1024 * 1024:
        return f"{b / 1024:.1f} KB"
    if b < 1024 * 1024 * 1024:
        return f"{b / (1024 * 1024):.1f} MB"
    return f"{b / (1024 * 1024 * 1024):.2f} GB"


def unique_dest(name: str) -> pathlib.Path:
    base = SHARE_DIR / name
    if not base.exists():
        return base
    stem, suf = base.stem, base.suffix
    idx = 2
    while True:
        cand = SHARE_DIR / f"{stem} ({idx}){suf}"
        if not cand.exists():
            return cand
        idx += 1


# ── Native Windows Desktop App ──
BG = "#0B1120"
CARD = "#121B2F"
CARD2 = "#19253F"
BORDER = "#24324D"
FG = "#F1F5F9"
MUTED = "#94A3B8"
BLUE = "#2563EB"
BLUE_H = "#3B82F6"
TEAL = "#0F766E"
TEAL_H = "#14B8A6"
RED = "#B91C1C"
RED_H = "#DC2626"
OK = "#22C55E"


class TransferApp(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("HomeTransfer · PC ↔ Celular")
        self.configure(bg=BG)
        self.geometry("1040x700")
        self.minsize(860, 580)

        # Windows taskbar grouping & dark titlebar
        self._apply_windows_polish()

        self.server_url = f"http://127.0.0.1:{PORT}/"
        self.server_online = False
        self.last_sig = None
        self.notes_data = []
        self.keep_alive_var = tk.BooleanVar(value=True)

        self._setup_styles()
        self._build_ui()
        self._refresh_files(force=True)
        self.protocol("WM_DELETE_WINDOW", self._on_close)

        # Start server in background thread so window opens instantaneously
        self._set_status("Iniciando servidor local na rede Wi-Fi…")
        threading.Thread(target=self._boot_server, daemon=True).start()
        self.after(200, self._poll_loop)

    def _apply_windows_polish(self):
        try:
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("TransferirArquivos.DesktopApp.1")
        except Exception:
            pass
        if ICON_PATH.exists():
            try:
                self.iconbitmap(str(ICON_PATH))
            except Exception:
                pass
        self.update_idletasks()
        try:
            hwnd = ctypes.windll.user32.GetParent(self.winfo_id())
            val = ctypes.c_int(1)
            # DWMWA_USE_IMMERSIVE_DARK_MODE = 20 (Win11 / Win10 20H1+)
            ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, 20, ctypes.byref(val), ctypes.sizeof(val))
        except Exception:
            pass

    def _setup_styles(self):
        st = ttk.Style(self)
        try:
            st.theme_use("clam")
        except Exception:
            pass
        st.configure(
            "Dark.Treeview",
            background=CARD2,
            foreground=FG,
            fieldbackground=CARD2,
            borderwidth=0,
            rowheight=34,
            font=("Segoe UI", 10),
        )
        st.configure(
            "Dark.Treeview.Heading",
            background=CARD,
            foreground=MUTED,
            borderwidth=0,
            relief="flat",
            font=("Segoe UI Semibold", 9),
        )
        st.map(
            "Dark.Treeview",
            background=[("selected", "#1E3A8A")],
            foreground=[("selected", "#FFFFFF")],
        )
        st.map("Dark.Treeview.Heading", background=[("active", CARD2)])
        st.configure(
            "Dark.Vertical.TScrollbar",
            background=CARD2,
            troughcolor=CARD,
            bordercolor=CARD,
            arrowcolor=MUTED,
        )
        st.configure(
            "Blue.Horizontal.TProgressbar",
            troughcolor=CARD2,
            background=BLUE_H,
            bordercolor=CARD2,
            lightcolor=BLUE_H,
            darkcolor=BLUE,
        )

    def _mk_btn(self, parent, text, cmd, bg=CARD2, hover="#25365A", fg=FG, padx=14, pady=8, font=("Segoe UI Semibold", 10)):
        b = tk.Button(
            parent,
            text=text,
            command=cmd,
            bg=bg,
            fg=fg,
            activebackground=hover,
            activeforeground="#FFFFFF",
            relief="flat",
            bd=0,
            cursor="hand2",
            padx=padx,
            pady=pady,
            font=font,
        )
        b.bind("<Enter>", lambda _e: b.configure(bg=hover))
        b.bind("<Leave>", lambda _e: b.configure(bg=bg))
        return b

    def _build_ui(self):
        # ── Top Header ──
        top = tk.Frame(self, bg=BG, padx=20, pady=14)
        top.pack(fill="x")

        brand = tk.Frame(top, bg=BG)
        brand.pack(side="left")
        badge = tk.Label(
            brand, text="⇄", bg=BLUE, fg="#FFFFFF", font=("Segoe UI Bold", 16), width=2, height=1, padx=6, pady=2
        )
        badge.pack(side="left", padx=(0, 12))
        titles = tk.Frame(brand, bg=BG)
        titles.pack(side="left")
        tk.Label(titles, text="HomeTransfer", bg=BG, fg=FG, font=("Segoe UI Semibold", 15)).pack(anchor="w")
        tk.Label(
            titles,
            text="PC ↔ Celular no Wi-Fi · qualquer tipo de arquivo em qualidade original",
            bg=BG,
            fg=MUTED,
            font=("Segoe UI", 9),
        ).pack(anchor="w")

        right_top = tk.Frame(top, bg=BG)
        right_top.pack(side="right")
        self.pill_lbl = tk.Label(
            right_top,
            text="● Conectando…",
            bg="#142921",
            fg="#86EFAC",
            font=("Segoe UI Semibold", 9),
            padx=12,
            pady=6,
        )
        self.pill_lbl.pack(side="left", padx=(0, 8))
        self.srv_toggle_btn = self._mk_btn(
            right_top, "⏻ Parar site", self._toggle_server, bg="#2A161D", hover="#451C28", fg="#FCA5A5", padx=12, pady=6, font=("Segoe UI Semibold", 9)
        )
        self.srv_toggle_btn.pack(side="left")

        tk.Frame(self, bg=BORDER, height=1).pack(fill="x", padx=20)

        # ── Main Content (Left: Files + Notes, Right: QR Code + Link) ──
        body = tk.Frame(self, bg=BG, padx=20, pady=16)
        body.pack(fill="both", expand=True)
        body.columnconfigure(0, weight=1)
        body.columnconfigure(1, weight=0)
        body.rowconfigure(0, weight=1)

        # LEFT COLUMN
        left = tk.Frame(body, bg=BG)
        left.grid(row=0, column=0, sticky="nsew", padx=(0, 16))
        left.rowconfigure(1, weight=1)
        left.columnconfigure(0, weight=1)

        # Action toolbar card
        act_card = tk.Frame(left, bg=CARD, highlightbackground=BORDER, highlightthickness=1, padx=14, pady=12)
        act_card.grid(row=0, column=0, sticky="ew", pady=(0, 12))

        btn_row = tk.Frame(act_card, bg=CARD)
        btn_row.pack(fill="x")
        self._mk_btn(
            btn_row, "＋ Anexar arquivos (qualquer tipo)", self._attach_files, bg=BLUE, hover=BLUE_H, fg="#FFFFFF", padx=16, pady=9
        ).pack(side="left", padx=(0, 8))
        self._mk_btn(btn_row, "📂 Abrir pasta", self._open_folder, padx=12, pady=9).pack(side="left", padx=(0, 8))
        self._mk_btn(btn_row, "↻ Atualizar", lambda: self._refresh_files(force=True), padx=12, pady=9).pack(side="left")

        self.prog_frame = tk.Frame(act_card, bg=CARD)
        self.prog_lbl = tk.Label(self.prog_frame, text="", bg=CARD, fg=MUTED, font=("Segoe UI", 9))
        self.prog_lbl.pack(anchor="w", pady=(8, 3))
        self.prog_bar = ttk.Progressbar(self.prog_frame, style="Blue.Horizontal.TProgressbar", mode="determinate", maximum=100)
        self.prog_bar.pack(fill="x")

        # Files list card
        files_card = tk.Frame(left, bg=CARD, highlightbackground=BORDER, highlightthickness=1, padx=14, pady=12)
        files_card.grid(row=1, column=0, sticky="nsew", pady=(0, 12))
        files_card.rowconfigure(1, weight=1)
        files_card.columnconfigure(0, weight=1)

        hdr = tk.Frame(files_card, bg=CARD)
        hdr.grid(row=0, column=0, sticky="ew", pady=(0, 8))
        self.files_title = tk.Label(hdr, text="Arquivos disponíveis (0)", bg=CARD, fg=FG, font=("Segoe UI Semibold", 11))
        self.files_title.pack(side="left")
        tk.Label(hdr, text="Duplo clique para abrir", bg=CARD, fg=MUTED, font=("Segoe UI", 9)).pack(side="right")

        tree_wrap = tk.Frame(files_card, bg=CARD2)
        tree_wrap.grid(row=1, column=0, sticky="nsew")
        tree_wrap.rowconfigure(0, weight=1)
        tree_wrap.columnconfigure(0, weight=1)

        self.tree = ttk.Treeview(
            tree_wrap,
            columns=("name", "ext", "size", "date"),
            show="headings",
            style="Dark.Treeview",
            selectmode="extended",
        )
        self.tree.heading("name", text="Arquivo", anchor="w")
        self.tree.heading("ext", text="Tipo", anchor="center")
        self.tree.heading("size", text="Tamanho", anchor="e")
        self.tree.heading("date", text="Recebido em", anchor="center")
        self.tree.column("name", width=330, anchor="w", stretch=True)
        self.tree.column("ext", width=70, anchor="center", stretch=False)
        self.tree.column("size", width=95, anchor="e", stretch=False)
        self.tree.column("date", width=110, anchor="center", stretch=False)

        sb = ttk.Scrollbar(tree_wrap, orient="vertical", command=self.tree.yview, style="Dark.Vertical.TScrollbar")
        self.tree.configure(yscrollcommand=sb.set)
        self.tree.grid(row=0, column=0, sticky="nsew")
        sb.grid(row=0, column=1, sticky="ns")
        self.tree.bind("<Double-1>", lambda _e: self._open_selected())

        # File action bar
        fbar = tk.Frame(files_card, bg=CARD)
        fbar.grid(row=2, column=0, sticky="ew", pady=(10, 0))
        self._mk_btn(fbar, "Abrir", self._open_selected, padx=12, pady=6, font=("Segoe UI Semibold", 9)).pack(side="left", padx=(0, 6))
        self._mk_btn(fbar, "Salvar cópia como…", self._save_copy_selected, bg=TEAL, hover=TEAL_H, fg="#FFFFFF", padx=12, pady=6, font=("Segoe UI Semibold", 9)).pack(side="left", padx=(0, 6))
        self._mk_btn(fbar, "Mostrar na pasta", self._reveal_selected, padx=12, pady=6, font=("Segoe UI Semibold", 9)).pack(side="left", padx=(0, 6))
        self._mk_btn(fbar, "Apagar", self._delete_selected, bg="#2A161D", hover="#451C28", fg="#FCA5A5", padx=12, pady=6, font=("Segoe UI Semibold", 9)).pack(side="right")

        # Quick notes/links card
        note_card = tk.Frame(left, bg=CARD, highlightbackground=BORDER, highlightthickness=1, padx=14, pady=12)
        note_card.grid(row=2, column=0, sticky="ew")
        tk.Label(note_card, text="Texto / Link rápido (PC ↔ Celular)", bg=CARD, fg=FG, font=("Segoe UI Semibold", 10)).pack(anchor="w", pady=(0, 8))

        nrow = tk.Frame(note_card, bg=CARD)
        nrow.pack(fill="x")
        self.note_entry = tk.Entry(
            nrow, bg=CARD2, fg=FG, insertbackground=FG, relief="flat", bd=0, font=("Segoe UI", 10)
        )
        self.note_entry.pack(side="left", fill="x", expand=True, ipady=7, padx=(0, 8))
        self.note_entry.bind("<Return>", lambda _e: self._send_note())
        self._mk_btn(nrow, "Enviar", self._send_note, bg=BLUE, hover=BLUE_H, fg="#FFFFFF", padx=14, pady=6, font=("Segoe UI Semibold", 9)).pack(side="left")

        self.notes_box = tk.Frame(note_card, bg=CARD)
        self.notes_box.pack(fill="x", pady=(8, 0))

        # RIGHT COLUMN (QR Code + Mobile access)
        right = tk.Frame(body, bg=CARD, highlightbackground=BORDER, highlightthickness=1, padx=16, pady=16, width=276)
        right.grid(row=0, column=1, sticky="ns")
        right.pack_propagate(False)

        tk.Label(right, text="Abrir no celular", bg=CARD, fg=FG, font=("Segoe UI Semibold", 12)).pack(pady=(0, 4))
        tk.Label(
            right,
            text="Aponte a câmera no mesmo Wi-Fi\npara baixar ou enviar arquivos",
            bg=CARD,
            fg=MUTED,
            font=("Segoe UI", 9),
            justify="center",
        ).pack(pady=(0, 12))

        qr_wrap = tk.Frame(right, bg="#FFFFFF", padx=8, pady=8)
        qr_wrap.pack(pady=(0, 12))
        self.qr_canvas = tk.Canvas(qr_wrap, width=198, height=198, bg="#FFFFFF", highlightthickness=0)
        self.qr_canvas.pack()

        self.url_lbl = tk.Label(
            right,
            text=self.server_url,
            bg=CARD2,
            fg="#93C5FD",
            font=("Consolas", 10),
            padx=10,
            pady=8,
            wraplength=230,
        )
        self.url_lbl.pack(fill="x", pady=(0, 8))

        self._mk_btn(
            right, "📋 Copiar endereço", self._copy_url, bg=BLUE, hover=BLUE_H, fg="#FFFFFF", pady=8
        ).pack(fill="x", pady=(0, 6))
        self._mk_btn(
            right, "🌐 Abrir no navegador", lambda: webbrowser.open(self.server_url), pady=7, font=("Segoe UI", 9)
        ).pack(fill="x", pady=(0, 14))

        tk.Frame(right, bg=BORDER, height=1).pack(fill="x", pady=(0, 12))

        chk = tk.Checkbutton(
            right,
            text="Manter link no celular ativo\nmesmo se eu fechar esta janela",
            variable=self.keep_alive_var,
            bg=CARD,
            fg=MUTED,
            selectcolor=CARD2,
            activebackground=CARD,
            activeforeground=FG,
            font=("Segoe UI", 9),
            justify="left",
            cursor="hand2",
        )
        chk.pack(anchor="w", pady=(0, 10))

        tk.Label(
            right,
            text=f"Pasta dos arquivos:\n{SHARE_DIR}",
            bg=CARD,
            fg="#64748B",
            font=("Segoe UI", 8),
            justify="left",
            wraplength=240,
        ).pack(anchor="w", side="bottom")

        # ── Bottom Status Bar ──
        bar = tk.Frame(self, bg=CARD, height=28, padx=16)
        bar.pack(fill="x", side="bottom")
        self.status_lbl = tk.Label(bar, text="Pronto.", bg=CARD, fg=MUTED, font=("Segoe UI", 9))
        self.status_lbl.pack(side="left", pady=4)

        self._draw_qr(self.server_url)

    def _draw_qr(self, url: str):
        mat = qr_matrix(url)
        n = len(mat)
        quiet = 4
        total = n + quiet * 2
        cell = max(4, 198 // total)
        real = cell * total
        self.qr_canvas.configure(width=real, height=real)
        self.qr_canvas.delete("all")
        self.qr_canvas.create_rectangle(0, 0, real, real, fill="#FFFFFF", outline="")
        for r in range(n):
            for c in range(n):
                if mat[r][c]:
                    x0 = (c + quiet) * cell
                    y0 = (r + quiet) * cell
                    self.qr_canvas.create_rectangle(x0, y0, x0 + cell, y0 + cell, fill="#0A0F1A", outline="")

    def _set_status(self, msg: str):
        self.status_lbl.configure(text=msg)

    def _boot_server(self):
        info = start_server_bg()
        self.after(0, lambda: self._on_server_state(info))

    def _on_server_state(self, info):
        if info and info.get("ok"):
            self.server_online = True
            self.server_url = info.get("url", self.server_url)
            self.url_lbl.configure(text=self.server_url)
            self._draw_qr(self.server_url)
            self.pill_lbl.configure(text="● Site online no Wi-Fi", bg="#142921", fg="#86EFAC")
            self.srv_toggle_btn.configure(text="⏻ Parar site")
            self._set_status(f"Pronto! Acesse {self.server_url} pelo celular ou anexe arquivos aqui.")
        else:
            self.server_online = False
            self.pill_lbl.configure(text="● Site desligado", bg="#2A161D", fg="#FCA5A5")
            self.srv_toggle_btn.configure(text="▶ Ligar site")
            self._set_status("Servidor local desligado. Clique em 'Ligar site' para usar no celular.")
        self._refresh_files(force=True)

    def _toggle_server(self):
        if self.server_online:
            stop_server_bg()
            self._on_server_state({"ok": False})
        else:
            self._set_status("Ligando servidor local…")
            threading.Thread(target=self._boot_server, daemon=True).start()

    def _copy_url(self):
        self.clipboard_clear()
        self.clipboard_append(self.server_url)
        self._set_status(f"Endereço copiado: {self.server_url}")

    def _open_folder(self):
        try:
            os.startfile(str(SHARE_DIR))
        except Exception as exc:
            messagebox.showerror("Erro", str(exc))

    def _attach_files(self):
        paths = filedialog.askopenfilenames(
            title="Escolher arquivos para enviar ao celular (qualquer tipo)",
            filetypes=[("Todos os arquivos", "*.*")],
        )
        if not paths:
            return
        self.prog_frame.pack(fill="x")
        threading.Thread(target=self._copy_worker, args=(list(paths),), daemon=True).start()

    def _copy_worker(self, paths):
        total = len(paths)
        ok = 0
        for idx, src_str in enumerate(paths, 1):
            src = pathlib.Path(src_str)
            if not src.is_file():
                continue
            dest = unique_dest(src.name)
            part = SHARE_DIR / f".copy-{idx}-{os.getpid()}.uploading.part"
            sz = src.stat().st_size
            copied = 0
            self.after(0, lambda i=idx, n=src.name: (self.prog_lbl.configure(text=f"Anexando ({i}/{total}): {n}"), self.prog_bar.configure(value=0)))
            try:
                with open(src, "rb") as fin, open(part, "wb") as fout:
                    while True:
                        buf = fin.read(512 * 1024)
                        if not buf:
                            break
                        fout.write(buf)
                        copied += len(buf)
                        if sz > 0:
                            pct = int(copied * 100 / sz)
                            self.after(0, lambda p=pct: self.prog_bar.configure(value=p))
                shutil.move(str(part), str(dest))
                ok += 1
            except Exception as exc:
                part.unlink(missing_ok=True)
                self.after(0, lambda e=str(exc): self._set_status(f"Erro ao anexar: {e}"))

        def finish():
            self.prog_frame.pack_forget()
            self._refresh_files(force=True)
            self._set_status(f"{ok} arquivo(s) pronto(s) para baixar no celular!")

        self.after(0, finish)

    def _selected_names(self):
        return [self.tree.item(iid, "values")[0] for iid in self.tree.selection()]

    def _open_selected(self):
        names = self._selected_names()
        if not names:
            return
        p = SHARE_DIR / names[0]
        if p.exists():
            os.startfile(str(p))

    def _reveal_selected(self):
        names = self._selected_names()
        if not names:
            self._open_folder()
            return
        p = SHARE_DIR / names[0]
        if p.exists():
            subprocess.Popen(["explorer.exe", f"/select,{p}"])

    def _save_copy_selected(self):
        names = self._selected_names()
        if not names:
            self._set_status("Selecione um arquivo na lista primeiro.")
            return
        src = SHARE_DIR / names[0]
        if not src.exists():
            return
        dst = filedialog.asksaveasfilename(
            title="Salvar cópia em…",
            initialfile=src.name,
            defaultextension=src.suffix,
            filetypes=[("Todos os arquivos", "*.*")],
        )
        if dst:
            shutil.copy2(src, dst)
            self._set_status(f"Salvo em: {dst}")

    def _delete_selected(self):
        names = self._selected_names()
        if not names:
            return
        msg = f'Apagar "{names[0]}"?' if len(names) == 1 else f"Apagar {len(names)} arquivos selecionados?"
        if not messagebox.askyesno("Confirmar exclusão", msg):
            return
        for name in names:
            p = SHARE_DIR / name
            try:
                if p.exists():
                    p.unlink()
            except Exception:
                pass
        self._refresh_files(force=True)
        self._set_status("Arquivo(s) apagado(s).")

    def _send_note(self):
        txt = self.note_entry.get().strip()
        if not txt:
            return
        if not self.server_online:
            self._set_status("Ligue o site primeiro para enviar textos ao celular.")
            return

        def worker():
            try:
                req = urllib.request.Request(
                    f"http://127.0.0.1:{PORT}/api/note",
                    data=json.dumps({"text": txt}).encode("utf-8"),
                    method="POST",
                    headers={"Content-Type": "application/json", "X-Local-App": "1"},
                )
                urllib.request.urlopen(req, timeout=3)
                self.after(0, lambda: (self.note_entry.delete(0, "end"), self._set_status("Texto enviado!"), self._refresh_files(force=True)))
            except Exception as exc:
                self.after(0, lambda e=str(exc): self._set_status(f"Erro ao enviar texto: {e}"))

        threading.Thread(target=worker, daemon=True).start()

    def _delete_note(self, nid: str):
        def worker():
            try:
                req = urllib.request.Request(
                    f"http://127.0.0.1:{PORT}/api/note/{urllib.parse.quote(nid)}",
                    method="DELETE",
                    headers={"X-Local-App": "1"},
                )
                urllib.request.urlopen(req, timeout=3)
                self.after(0, lambda: self._refresh_files(force=True))
            except Exception:
                pass
        threading.Thread(target=worker, daemon=True).start()

    def _render_notes(self, notes):
        for w in self.notes_box.winfo_children():
            w.destroy()
        for n in notes[:4]:
            row = tk.Frame(self.notes_box, bg=CARD2, padx=8, pady=5)
            row.pack(fill="x", pady=2)
            txt = n.get("text", "")
            short = txt if len(txt) <= 72 else txt[:69] + "…"
            tk.Label(row, text=short, bg=CARD2, fg=FG, font=("Segoe UI", 9), anchor="w").pack(side="left", fill="x", expand=True)
            self._mk_btn(
                row,
                "Copiar",
                lambda t=txt: (self.clipboard_clear(), self.clipboard_append(t), self._set_status("Texto copiado!")),
                bg=CARD,
                hover=BLUE,
                padx=8,
                pady=2,
                font=("Segoe UI", 8),
            ).pack(side="left", padx=(6, 4))
            self._mk_btn(
                row,
                "✕",
                lambda nid=n.get("id", ""): self._delete_note(nid),
                bg="#2A161D",
                hover=RED,
                fg="#FCA5A5",
                padx=6,
                pady=2,
                font=("Segoe UI", 8),
            ).pack(side="left")

    def _refresh_files(self, force=False):
        items = []
        for p in SHARE_DIR.iterdir():
            if not p.is_file() or p.name.endswith(".uploading.part"):
                continue
            try:
                st = p.stat()
                items.append((
                    p.name,
                    (p.suffix.lstrip(".").upper() or "ARQ")[:6],
                    fmt_size(st.st_size),
                    datetime.datetime.fromtimestamp(st.st_mtime).strftime("%d/%m %H:%M"),
                    int(st.st_mtime),
                    st.st_size,
                ))
            except OSError:
                continue
        items.sort(key=lambda x: x[4], reverse=True)

        notes = self.notes_data
        sig = ([(i[0], i[4], i[5]) for i in items], notes)
        if not force and sig == self.last_sig:
            return

        prev_names = {x[0] for x in self.last_sig[0]} if self.last_sig else set()
        new_names = [x[0] for x in items if x[0] not in prev_names]
        self.last_sig = sig

        sel = set(self._selected_names())
        self.tree.delete(*self.tree.get_children())
        for name, ext, sz, dt, _, _ in items:
            iid = self.tree.insert("", "end", values=(name, ext, sz, dt))
            if name in sel:
                self.tree.selection_add(iid)

        self.files_title.configure(text=f"Arquivos disponíveis ({len(items)})")
        self._render_notes(notes)
        if prev_names and new_names:
            self._set_status(f"Novo arquivo recebido: {new_names[0]}")

    def _poll_loop(self):
        def fetch():
            info = None
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{PORT}/api/files", timeout=1.2) as r:
                    if r.status == 200:
                        info = json.loads(r.read().decode("utf-8"))
            except Exception:
                info = None

            def apply():
                if info and info.get("ok"):
                    if not self.server_online:
                        self.server_online = True
                        self.pill_lbl.configure(text="● Site online no Wi-Fi", bg="#142921", fg="#86EFAC")
                        self.srv_toggle_btn.configure(text="⏻ Parar site")
                    url = info.get("url")
                    if url and url != self.server_url:
                        self.server_url = url
                        self.url_lbl.configure(text=url)
                        self._draw_qr(url)
                    self.notes_data = info.get("notes", [])
                else:
                    if self.server_online:
                        self.server_online = False
                        self.pill_lbl.configure(text="● Site desligado", bg="#2A161D", fg="#FCA5A5")
                        self.srv_toggle_btn.configure(text="▶ Ligar site")
                self._refresh_files(force=False)

            self.after(0, apply)

        threading.Thread(target=fetch, daemon=True).start()
        self.after(2200, self._poll_loop)

    def _on_close(self):
        if not self.keep_alive_var.get() and self.server_online:
            stop_server_bg()
        self.destroy()


if __name__ == "__main__":
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        pass
    app = TransferApp()
    app.mainloop()
