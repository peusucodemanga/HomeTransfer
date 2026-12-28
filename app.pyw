#!/usr/bin/env python3
"""
HomeTransfer — Aplicativo Desktop Independente (PC <-> Celular)
Roda o app nativo Windows e o servidor Wi-Fi local no mesmo processo (funciona em um único .exe):
- Anexar qualquer tipo de arquivo (PDF, foto, vídeo, ZIP, APK, EXE, etc.)
- Arquivos recebidos do celular vão direto para a pasta Downloads
- QR Code nativo para abrir o link local no celular
- Botão único assíncrono (Ligar servidor -> Ligando servidor… -> Desligar servidor) sem travar
- Envio rápido de links/textos entre PC e celular
"""
import ctypes
import os
import pathlib
import queue
import shutil
import subprocess
import sys
import threading
import time
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
import webbrowser

import server as ht_server

PORT = ht_server.PORT
DOWNLOADS_DIR = ht_server.DOWNLOADS_DIR
DOWNLOADS_DIR.mkdir(parents=True, exist_ok=True)


def resource_path(filename: str) -> pathlib.Path:
    base = pathlib.Path(getattr(sys, "_MEIPASS", pathlib.Path(__file__).resolve().parent))
    p = base / filename
    if p.exists():
        return p
    return pathlib.Path(__file__).resolve().parent / filename


ICON_PATH = resource_path("hometransfer.ico")
ICON_PNG_PATH = resource_path("hometransfer.png")
ICON_BADGE_PATH = resource_path("hometransfer-40.png")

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


def fmt_size(b: int) -> str:
    if b < 1024:
        return f"{b} B"
    if b < 1024 * 1024:
        return f"{b / 1024:.1f} KB"
    if b < 1024 * 1024 * 1024:
        return f"{b / (1024 * 1024):.1f} MB"
    return f"{b / (1024 * 1024 * 1024):.2f} GB"


# ── Ultra-Dark Obsidian / Carbon Palette ──
BG = "#070709"
CARD = "#0F0F12"
CARD2 = "#17171C"
CARD2_H = "#22222A"
BORDER = "#24242C"
FG = "#F4F4F5"
MUTED = "#A1A1AA"
SUBTLE = "#6B6B76"
BLUE = "#1D4ED8"
BLUE_H = "#2563EB"
GREEN = "#166534"
GREEN_H = "#15803D"
RED = "#991B1B"
RED_H = "#B91C1C"
BUSY_BG = "#26262E"
DANGER_BG = "#1E1012"
DANGER_H = "#33161B"


class HomeTransferApp(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("HomeTransfer · PC ↔ Celular")
        self.configure(bg=BG)
        self.geometry("1040x680")
        self.minsize(860, 560)

        self._icon_img = None
        self._badge_img = None
        self._apply_windows_polish()

        self._ui_q = queue.Queue()
        self.srv = ht_server.EmbeddedServer(port=PORT)
        self.srv.on_state_change = lambda running: self._ui_q.put(lambda r=running: self._on_srv_callback(r))
        self.server_url = f"http://127.0.0.1:{PORT}/"
        self.last_sig = None
        self._items_by_iid = {}
        self._notes_packed = False
        self._server_busy = False

        self._setup_styles()
        self._build_ui()
        self._refresh_files(force=True)
        self.protocol("WM_DELETE_WINDOW", self._on_close)

        self.after(40, self._drain_ui_queue)
        self.after(60, self._apply_win32_icon)
        # Start embedded server asynchronously (zero UI freeze!)
        self.after(30, self._start_server)
        self.after(1500, self._poll_loop)

    def _drain_ui_queue(self):
        while True:
            try:
                fn = self._ui_q.get_nowait()
            except queue.Empty:
                break
            try:
                fn()
            except Exception:
                pass
        self.after(40, self._drain_ui_queue)

    def _apply_windows_polish(self):
        if os.name == "nt":
            try:
                ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("HomeTransfer.DesktopApp.3")
            except Exception:
                pass
        if ICON_PNG_PATH.exists():
            try:
                self._icon_img = tk.PhotoImage(file=str(ICON_PNG_PATH))
                self.iconphoto(True, self._icon_img)
            except Exception:
                pass
        if ICON_BADGE_PATH.exists():
            try:
                self._badge_img = tk.PhotoImage(file=str(ICON_BADGE_PATH))
            except Exception:
                pass
        if ICON_PATH.exists():
            try:
                self.iconbitmap(default=str(ICON_PATH))
            except Exception:
                try:
                    self.iconbitmap(str(ICON_PATH))
                except Exception:
                    pass
        self.update_idletasks()
        if os.name == "nt":
            try:
                hwnd = ctypes.windll.user32.GetParent(self.winfo_id())
                val = ctypes.c_int(1)
                ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, 20, ctypes.byref(val), ctypes.sizeof(val))
            except Exception:
                pass

    def _apply_win32_icon(self):
        if os.name != "nt" or not ICON_PATH.exists():
            return
        try:
            user32 = ctypes.windll.user32
            hwnd = user32.GetParent(self.winfo_id()) or self.winfo_id()
            IMAGE_ICON = 1
            LR_LOADFROMFILE = 0x0010
            WM_SETICON = 0x0080
            h_big = user32.LoadImageW(None, str(ICON_PATH), IMAGE_ICON, 48, 48, LR_LOADFROMFILE)
            h_small = user32.LoadImageW(None, str(ICON_PATH), IMAGE_ICON, 16, 16, LR_LOADFROMFILE)
            if h_big:
                user32.SendMessageW(hwnd, WM_SETICON, 1, h_big)
            if h_small:
                user32.SendMessageW(hwnd, WM_SETICON, 0, h_small)
        except Exception:
            pass

    def _setup_styles(self):
        st = ttk.Style(self)
        try:
            st.theme_use("clam")
        except Exception:
            pass
        st.layout("Dark.Treeview", [("Treeview.treearea", {"sticky": "nswe"})])
        st.configure(
            "Dark.Treeview",
            background=CARD2,
            foreground=FG,
            fieldbackground=CARD2,
            borderwidth=0,
            relief="flat",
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
            background=[("selected", "#272738")],
            foreground=[("selected", "#FFFFFF")],
        )
        st.map("Dark.Treeview.Heading", background=[("active", CARD2)])
        st.configure(
            "Dark.Vertical.TScrollbar",
            background="#26262E",
            darkcolor="#26262E",
            lightcolor="#26262E",
            troughcolor=CARD,
            bordercolor=CARD,
            arrowcolor=MUTED,
            relief="flat",
        )
        st.map("Dark.Vertical.TScrollbar", background=[("active", "#3A3A46")])

    def _mk_btn(self, parent, text, cmd, bg=CARD2, hover=CARD2_H, fg=FG, padx=14, pady=8, font=("Segoe UI Semibold", 10)):
        b = tk.Button(
            parent,
            text=text,
            command=cmd,
            bg=bg,
            fg=fg,
            activebackground=hover,
            activeforeground="#FFFFFF",
            disabledforeground="#A1A1AA",
            relief="flat",
            bd=0,
            cursor="hand2",
            padx=padx,
            pady=pady,
            font=font,
        )
        b._base_bg = bg
        b._hover_bg = hover
        b.bind("<Enter>", lambda _e: b.configure(bg=b._hover_bg) if str(b["state"]) != "disabled" else None)
        b.bind("<Leave>", lambda _e: b.configure(bg=b._base_bg) if str(b["state"]) != "disabled" else None)
        return b

    def _style_btn(self, btn, text: str, bg: str, hover: str, fg: str = "#FFFFFF", enabled: bool = True):
        btn._base_bg = bg
        btn._hover_bg = hover
        btn.configure(
            text=text,
            bg=bg,
            fg=fg,
            activebackground=hover,
            state="normal" if enabled else "disabled",
            cursor="hand2" if enabled else "arrow",
        )

    def _build_ui(self):
        # ── Top Header ──
        top = tk.Frame(self, bg=BG, padx=20, pady=14)
        top.pack(fill="x")

        brand = tk.Frame(top, bg=BG)
        brand.pack(side="left")
        # Exact same icon image everywhere (transferir-40.png)
        if self._badge_img is not None:
            tk.Label(brand, image=self._badge_img, bg=BG, bd=0).pack(side="left", padx=(0, 12))
        else:
            tk.Label(
                brand, text="⇄", bg="#FFFFFF", fg="#09090B", font=("Segoe UI Bold", 16), width=2, height=1, padx=6, pady=2
            ).pack(side="left", padx=(0, 12))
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

        # Status pill + ONE smooth async toggle button
        right_top = tk.Frame(top, bg=BG)
        right_top.pack(side="right")

        self.pill_lbl = tk.Label(
            right_top,
            text="● Ligando servidor…",
            bg="#261E0F",
            fg="#FCD34D",
            font=("Segoe UI Semibold", 9),
            padx=12,
            pady=6,
        )
        self.pill_lbl.pack(side="left", padx=(0, 8))

        self.toggle_srv_btn = self._mk_btn(
            right_top,
            "⏳ Ligando servidor…",
            self._toggle_server,
            bg=BUSY_BG,
            hover=BUSY_BG,
            fg=MUTED,
            padx=14,
            pady=6,
            font=("Segoe UI Semibold", 9),
        )
        self.toggle_srv_btn.configure(state="disabled", cursor="arrow")
        self.toggle_srv_btn.pack(side="left")

        tk.Frame(self, bg=BORDER, height=1).pack(fill="x", padx=20)

        # ── Main Content ──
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
        self._mk_btn(btn_row, "📂 Abrir Downloads", self._open_folder, padx=12, pady=9).pack(side="left", padx=(0, 8))
        self._mk_btn(btn_row, "↻ Atualizar", lambda: self._refresh_files(force=True), padx=12, pady=9).pack(side="left")

        # Files list card
        files_card = tk.Frame(left, bg=CARD, highlightbackground=BORDER, highlightthickness=1, padx=14, pady=12)
        files_card.grid(row=1, column=0, sticky="nsew", pady=(0, 12))
        files_card.rowconfigure(1, weight=1)
        files_card.columnconfigure(0, weight=1)

        hdr = tk.Frame(files_card, bg=CARD)
        hdr.grid(row=0, column=0, sticky="ew", pady=(0, 8))
        self.files_title = tk.Label(hdr, text="Arquivos disponíveis (0)", bg=CARD, fg=FG, font=("Segoe UI Semibold", 11))
        self.files_title.pack(side="left")
        tk.Label(hdr, text="Duplo clique para abrir", bg=CARD, fg=SUBTLE, font=("Segoe UI", 9)).pack(side="right")

        tree_wrap = tk.Frame(files_card, bg=CARD2, highlightbackground=BORDER, highlightthickness=1)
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
        self.tree.heading("date", text="Data", anchor="center")
        self.tree.column("name", width=330, anchor="w", stretch=True)
        self.tree.column("ext", width=70, anchor="center", stretch=False)
        self.tree.column("size", width=95, anchor="e", stretch=False)
        self.tree.column("date", width=110, anchor="center", stretch=False)

        sb = ttk.Scrollbar(tree_wrap, orient="vertical", command=self.tree.yview, style="Dark.Vertical.TScrollbar")
        self.tree.configure(yscrollcommand=sb.set)
        self.tree.grid(row=0, column=0, sticky="nsew")
        sb.grid(row=0, column=1, sticky="ns")
        self.tree.bind("<Double-1>", lambda _e: self._open_selected())

        # File action bar (Salvar cópia como… in BLUE!)
        fbar = tk.Frame(files_card, bg=CARD)
        fbar.grid(row=2, column=0, sticky="ew", pady=(10, 0))
        self._mk_btn(fbar, "Abrir", self._open_selected, padx=12, pady=6, font=("Segoe UI Semibold", 9)).pack(side="left", padx=(0, 6))
        self._mk_btn(fbar, "Salvar cópia como…", self._save_copy_selected, bg=BLUE, hover=BLUE_H, fg="#FFFFFF", padx=12, pady=6, font=("Segoe UI Semibold", 9)).pack(side="left", padx=(0, 6))
        self._mk_btn(fbar, "Mostrar na pasta", self._reveal_selected, padx=12, pady=6, font=("Segoe UI Semibold", 9)).pack(side="left", padx=(0, 6))
        self._mk_btn(fbar, "Remover", self._delete_selected, bg=DANGER_BG, hover=DANGER_H, fg="#FCA5A5", padx=12, pady=6, font=("Segoe UI Semibold", 9)).pack(side="right")

        # Quick notes/links card (auto-collapses to 0 extra gap when empty!)
        self.note_card = tk.Frame(left, bg=CARD, highlightbackground=BORDER, highlightthickness=1, padx=14, pady=12)
        self.note_card.grid(row=2, column=0, sticky="ew")
        tk.Label(self.note_card, text="Texto / Link rápido (PC ↔ Celular)", bg=CARD, fg=FG, font=("Segoe UI Semibold", 10)).pack(anchor="w", pady=(0, 8))

        nrow = tk.Frame(self.note_card, bg=CARD)
        nrow.pack(fill="x")
        self.note_entry = tk.Entry(
            nrow, bg=CARD2, fg=FG, insertbackground=FG, relief="flat", bd=0, font=("Segoe UI", 10)
        )
        self.note_entry.pack(side="left", fill="x", expand=True, ipady=7, padx=(0, 8))
        self.note_entry.bind("<Return>", lambda _e: self._send_note())
        self._mk_btn(nrow, "Enviar", self._send_note, bg=BLUE, hover=BLUE_H, fg="#FFFFFF", padx=14, pady=6, font=("Segoe UI Semibold", 9)).pack(side="left")

        self.notes_box = tk.Frame(self.note_card, bg=CARD)

        # RIGHT COLUMN (QR Code + Mobile access — clean, no extra tip text!)
        right = tk.Frame(body, bg=CARD, highlightbackground=BORDER, highlightthickness=1, padx=16, pady=16, width=278)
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
            text="Detectando endereço…",
            bg=CARD2,
            fg="#E4E4E7",
            font=("Consolas", 10),
            padx=10,
            pady=8,
            wraplength=232,
        )
        self.url_lbl.pack(fill="x", pady=(0, 8))

        self._mk_btn(
            right, "📋 Copiar endereço", self._copy_url, bg=BLUE, hover=BLUE_H, fg="#FFFFFF", pady=8
        ).pack(fill="x", pady=(0, 6))
        self._mk_btn(
            right, "🌐 Abrir site no navegador", lambda: webbrowser.open(self.server_url), pady=7, font=("Segoe UI", 9)
        ).pack(fill="x")

        tk.Label(
            right,
            text=f"Arquivos recebidos em:\n{DOWNLOADS_DIR}",
            bg=CARD,
            fg=SUBTLE,
            font=("Segoe UI", 8),
            justify="left",
            wraplength=242,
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
                    self.qr_canvas.create_rectangle(x0, y0, x0 + cell, y0 + cell, fill="#09090B", outline="")

    def _set_status(self, msg: str):
        self.status_lbl.configure(text=msg)

    def _on_srv_callback(self, running: bool):
        if not self._server_busy:
            self._sync_server_button(running)

    def _sync_server_button(self, running: bool, url: str = None):
        self._server_busy = False
        if running:
            if url:
                self.server_url = url
            self.url_lbl.configure(text=self.server_url, fg="#E4E4E7")
            self._draw_qr(self.server_url)
            self.pill_lbl.configure(text="● Servidor ligado", bg="#0F2418", fg="#86EFAC")
            self._style_btn(self.toggle_srv_btn, "■ Desligar servidor", RED, RED_H, enabled=True)
        else:
            self.url_lbl.configure(fg=SUBTLE)
            self.pill_lbl.configure(text="● Servidor desligado", bg=DANGER_BG, fg="#FCA5A5")
            self._style_btn(self.toggle_srv_btn, "► Ligar servidor", GREEN, GREEN_H, enabled=True)

    def _toggle_server(self):
        if self._server_busy:
            return
        if self.srv.running:
            self._stop_server()
        else:
            self._start_server()

    def _start_server(self):
        if self.srv.running or self._server_busy:
            return
        self._server_busy = True
        self.pill_lbl.configure(text="● Ligando servidor…", bg="#261E0F", fg="#FCD34D")
        self._style_btn(self.toggle_srv_btn, "⏳ Ligando servidor…", BUSY_BG, BUSY_BG, fg=MUTED, enabled=False)
        self._set_status("Ligando servidor na rede Wi-Fi…")

        def worker():
            t0 = time.monotonic()
            ok, info = self.srv.start()
            # Brief minimum transition so the user clearly sees "Ligando servidor…" -> "Desligar servidor"
            rem = 0.22 - (time.monotonic() - t0)
            if rem > 0:
                time.sleep(rem)

            def done():
                if ok:
                    self._sync_server_button(True, url=info)
                    self._set_status(f"Servidor ligado! Acesse {info} no celular ou anexe arquivos aqui.")
                else:
                    self._sync_server_button(False)
                    self._set_status(f"Não foi possível ligar o servidor: {info}")
                    messagebox.showwarning("Servidor não iniciado", str(info))

            self._ui_q.put(done)

        threading.Thread(target=worker, daemon=True).start()

    def _stop_server(self):
        if not self.srv.running or self._server_busy:
            return
        self._server_busy = True
        self.pill_lbl.configure(text="● Desligando…", bg="#261E0F", fg="#FCD34D")
        self._style_btn(self.toggle_srv_btn, "⏳ Desligando servidor…", BUSY_BG, BUSY_BG, fg=MUTED, enabled=False)
        self._set_status("Desligando servidor…")

        def worker():
            self.srv.stop()
            self._ui_q.put(lambda: (
                self._sync_server_button(False),
                self._set_status("Servidor desligado. Clique em 'Ligar servidor' para religar."),
            ))

        threading.Thread(target=worker, daemon=True).start()

    def _copy_url(self):
        self.clipboard_clear()
        self.clipboard_append(self.server_url)
        self._set_status(f"Endereço copiado: {self.server_url}")

    def _open_folder(self):
        try:
            os.startfile(str(DOWNLOADS_DIR))
        except Exception as exc:
            messagebox.showerror("Erro", str(exc))

    def _attach_files(self):
        paths = filedialog.askopenfilenames(
            title="Escolher arquivos para enviar ao celular (qualquer tipo)",
            initialdir=str(DOWNLOADS_DIR),
            filetypes=[("Todos os arquivos", "*.*")],
        )
        if not paths:
            return
        ok = 0
        for src_str in paths:
            p = pathlib.Path(src_str)
            if p.is_file():
                ht_server.register_file(p, source="pc")
                ok += 1
        self._refresh_files(force=True)
        self._set_status(f"{ok} arquivo(s) pronto(s) para baixar no celular!")

    def _selected_items(self):
        out = []
        for iid in self.tree.selection():
            it = self._items_by_iid.get(iid)
            if it:
                out.append(it)
        return out

    def _open_selected(self):
        items = self._selected_items()
        if not items:
            return
        p = pathlib.Path(items[0]["path"])
        if p.exists():
            os.startfile(str(p))

    def _reveal_selected(self):
        items = self._selected_items()
        if not items:
            self._open_folder()
            return
        p = pathlib.Path(items[0]["path"])
        if p.exists():
            subprocess.Popen(["explorer.exe", f"/select,{p}"])

    def _save_copy_selected(self):
        items = self._selected_items()
        if not items:
            self._set_status("Selecione um arquivo na lista primeiro.")
            return
        src = pathlib.Path(items[0]["path"])
        if not src.exists():
            return
        dst = filedialog.asksaveasfilename(
            title="Salvar cópia em…",
            initialdir=str(DOWNLOADS_DIR),
            initialfile=src.name,
            defaultextension=src.suffix,
            filetypes=[("Todos os arquivos", "*.*")],
        )
        if dst:
            shutil.copy2(src, dst)
            self._set_status(f"Salvo em: {dst}")

    def _delete_selected(self):
        items = self._selected_items()
        if not items:
            return
        msg = f'Remover "{items[0]["name"]}" da lista do HomeTransfer?' if len(items) == 1 else f"Remover {len(items)} arquivos da lista do HomeTransfer?"
        if not messagebox.askyesno("Remover da lista", msg):
            return
        for it in items:
            ht_server.unregister_file(it["id"], delete_from_disk=False)
        self._refresh_files(force=True)
        self._set_status("Removido da lista (os arquivos originais continuam salvos no PC).")

    def _send_note(self):
        txt = self.note_entry.get().strip()
        if not txt:
            return
        ht_server.add_note(txt)
        self.note_entry.delete(0, "end")
        self._set_status("Texto adicionado!")
        self._refresh_files(force=True)

    def _delete_note(self, nid: str):
        ht_server.delete_note(nid)
        self._refresh_files(force=True)

    def _render_notes(self, notes):
        for w in self.notes_box.winfo_children():
            w.destroy()
        if not notes:
            if self._notes_packed:
                self.notes_box.pack_forget()
                self._notes_packed = False
            self.notes_box.configure(height=1)
            return
        if not self._notes_packed:
            self.notes_box.pack(fill="x", pady=(8, 0))
            self._notes_packed = True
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
                bg=DANGER_BG,
                hover=RED,
                fg="#FCA5A5",
                padx=6,
                pady=2,
                font=("Segoe UI", 8),
            ).pack(side="left")

    def _refresh_files(self, force=False):
        items = ht_server.list_shared_files()
        notes = ht_server.get_notes()
        sig = ([(i["id"], i["mtime"], i["size"]) for i in items], notes)
        if not force and sig == self.last_sig:
            return

        prev_ids = {x[0] for x in self.last_sig[0]} if self.last_sig else set()
        new_items = [i for i in items if i["id"] not in prev_ids]
        self.last_sig = sig

        sel_ids = {it["id"] for it in self._selected_items()}
        self.tree.delete(*self.tree.get_children())
        self._items_by_iid = {}
        for it in items:
            ext = (it["ext"].upper() or "ARQ")[:6]
            iid = self.tree.insert("", "end", values=(it["name"], ext, fmt_size(it["size"]), it["date"]))
            self._items_by_iid[iid] = it
            if it["id"] in sel_ids:
                self.tree.selection_add(iid)

        self.files_title.configure(text=f"Arquivos disponíveis ({len(items)})")
        self._render_notes(notes)
        if prev_ids and new_items:
            self._set_status(f"Novo arquivo salvo em Downloads: {new_items[0]['name']}")

    def _poll_loop(self):
        self._refresh_files(force=False)
        self.after(1500, self._poll_loop)

    def _on_close(self):
        if self.srv.running:
            self.srv.stop()
        self.destroy()


if __name__ == "__main__":
    if os.name == "nt":
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except Exception:
            pass
    app = HomeTransferApp()
    app.mainloop()
