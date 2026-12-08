"""TVCast: app nella system tray per trasmettere schermo + audio a una TV DLNA."""
import json
import logging
import os
import queue
import sys
import threading
import time
import tkinter as tk
from logging.handlers import RotatingFileHandler
from tkinter import messagebox, ttk

import pystray
from PIL import Image, ImageDraw, ImageTk

from . import core, remote, winutil
from .picker import pick_region

log = logging.getLogger("tvcast")

APPDIR = os.path.join(os.environ.get("APPDATA", os.path.expanduser("~")), "TVCast")
CFG_PATH = os.path.join(APPDIR, "config.json")
DEFAULTS = {
    "adapter": "", "scan_interval": 30, "tv_udns": None,
    "mode": "screen", "monitor": 0, "region": None, "window": "", "wcrop": None,
    "audio": True, "fps": 50, "bitrate": "12M", "max_height": 1080, "encoder": "auto",
    "remote_enabled": True, "remote_token": "", "remote_port": 47810,
}
QUALITY = [("Bassa · 4 Mbit/s", "4M"), ("Media · 8 Mbit/s", "8M"),
           ("Alta · 12 Mbit/s", "12M"), ("Massima · 20 Mbit/s", "20M")]
FPS = [25, 30, 50, 60]
RES = [("720p", 720), ("1080p", 1080)]
INTERVALS = [15, 30, 60, 120, 300]
COLORS = {"idle": "#8a8f98", "starting": "#f5a623", "waiting": "#f5a623", "playing": "#2ecc71", "error": "#e74c3c"}
LABELS = {"idle": "Pronto", "starting": "Avvio…", "waiting": "In attesa della TV", "playing": "In onda", "error": "Errore"}
BUSY = ("starting", "waiting", "playing")


def make_icon(color, size=64):
    k = 4
    img = Image.new("RGBA", (64 * k, 64 * k), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle((3 * k, 7 * k, 61 * k, 47 * k), radius=7 * k, fill="#23272e", outline="white", width=3 * k)
    d.rounded_rectangle((8 * k, 12 * k, 56 * k, 42 * k), radius=3 * k, fill=color)
    d.rectangle((28 * k, 47 * k, 36 * k, 53 * k), fill="white")
    d.rounded_rectangle((17 * k, 53 * k, 47 * k, 58 * k), radius=2 * k, fill="white")
    for r in (8, 14, 20):  # onde "cast"
        d.arc(((13 - r) * k, (37 - r) * k, (13 + r) * k, (37 + r) * k), 270, 360, fill="white", width=3 * k)
    d.ellipse((11 * k, 35 * k, 16 * k, 40 * k), fill="white")
    return img.resize((size, size), Image.LANCZOS)


def load_cfg():
    cfg = dict(DEFAULTS)
    try:
        with open(CFG_PATH, encoding="utf-8") as f:
            cfg.update(json.load(f))
    except (OSError, ValueError):
        pass
    if cfg.get("tv_udn") and not cfg["tv_udns"]:  # vecchio formato: una sola TV
        cfg["tv_udns"] = [cfg["tv_udn"]]
    cfg.pop("tv_udn", None)
    return cfg


class _QueueLog(logging.Handler):
    def __init__(self, q):
        super().__init__(logging.INFO)
        self.q = q
        self.setFormatter(logging.Formatter("%(asctime)s  %(message)s", "%H:%M:%S"))

    def emit(self, record):
        self.q.put(("log", self.format(record)))


class App:
    def __init__(self, hidden=False):
        os.makedirs(APPDIR, exist_ok=True)
        self.cfg = load_cfg()
        self.ev = queue.Queue()
        self._setup_logging()

        self.tvs, self._misses, self.adapters = [], {}, []
        self.monitors = winutil.monitors()
        self.state, self.status_msg = "idle", "Pronto"
        self.streamer = core.Streamer(lambda s, m: self.ev.put(("status", s, m)))
        self._scan_now, self._quit = threading.Event(), False
        self._restart_job, self._hide_tip_shown, self._last_scan = None, False, None
        self.full_page = False  # dal telefono: mostra sulla TV la finestra intera invece del ritaglio
        self._win_hwnd = 0  # finestra scelta: resta agganciata anche se il titolo cambia (navigazione)
        self.remote = None
        self._qr_win = None

        self.root = tk.Tk()
        self.root.title("TVCast")
        self._themed = False
        try:
            import sv_ttk
            sv_ttk.set_theme("dark")
            self._themed = True
        except Exception:
            pass
        self.icons = {k: make_icon(c) for k, c in COLORS.items()}
        self._tkicon = ImageTk.PhotoImage(make_icon(COLORS["playing"], 64))
        self.root.iconphoto(True, self._tkicon)
        self._build()
        self.root.protocol("WM_DELETE_WINDOW", self.hide)
        self._place_window()
        if hidden:
            self.root.withdraw()

        self.tray = pystray.Icon("TVCast", self.icons["idle"], "TVCast", self._menu())
        self.tray.run_detached()
        threading.Thread(target=self._scanner, daemon=True, name="scanner").start()
        if self.cfg["remote_enabled"]:
            self._start_remote()
        self.root.after(100, self._poll)
        log.info("TVCast avviato")

    # ------------------------------------------------------------ setup
    def _setup_logging(self):
        log.setLevel(logging.DEBUG)
        fh = RotatingFileHandler(os.path.join(APPDIR, "tvcast.log"), maxBytes=1_000_000, backupCount=1,
                                 encoding="utf-8")
        fh.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
        log.addHandler(fh)
        log.addHandler(_QueueLog(self.ev))

    def save(self):
        try:
            with open(CFG_PATH, "w", encoding="utf-8") as f:
                json.dump(self.cfg, f, indent=2)
        except OSError as e:
            log.warning("Impossibile salvare la configurazione: %s", e)

    # ------------------------------------------------------------ UI
    def _section(self, parent, title):
        f = ttk.LabelFrame(parent, text=title, padding=(12, 8))
        f.pack(fill="x", pady=(10, 0))
        return f

    def _build(self):
        r = self.root
        r.minsize(560, 0)
        st = ttk.Style()
        bg = st.lookup("TFrame", "background") or "#1c1c1c"
        fg = st.lookup("TLabel", "foreground") or "#ffffff"
        out = ttk.Frame(r, padding=16)
        out.pack(fill="both", expand=True)

        # header
        hdr = ttk.Frame(out)
        hdr.pack(fill="x")
        self._logo = ImageTk.PhotoImage(make_icon(COLORS["playing"], 40))
        ttk.Label(hdr, image=self._logo).pack(side="left")
        ttk.Label(hdr, text="TVCast", font=("Segoe UI Semibold", 20)).pack(side="left", padx=(10, 0))
        self.lbl_status = ttk.Label(hdr, text="Pronto", font=("Segoe UI", 11))
        self.lbl_status.pack(side="right")
        self.dot = tk.Canvas(hdr, width=16, height=16, highlightthickness=0, bg=bg)
        self.dot.pack(side="right", padx=(0, 6))
        self._dot = self.dot.create_oval(2, 2, 14, 14, fill=COLORS["idle"], outline="")
        self.lbl_detail = ttk.Label(out, text="", foreground="#9aa0a6", wraplength=520)
        self.lbl_detail.pack(fill="x", pady=(4, 0))

        # rete
        s = self._section(out, "Rete")
        s.columnconfigure(1, weight=1)
        ttk.Label(s, text="Scheda").grid(row=0, column=0, sticky="w")
        self.cb_adapter = ttk.Combobox(s, state="readonly")
        self.cb_adapter.grid(row=0, column=1, sticky="ew", padx=8)
        self.cb_adapter.bind("<<ComboboxSelected>>", self.on_adapter)
        ttk.Button(s, text="⟳  Cerca ora", command=self.scan_now).grid(row=0, column=2)
        ttk.Label(s, text="Cerca TV ogni").grid(row=1, column=0, sticky="w", pady=(8, 0))
        self.cb_interval = ttk.Combobox(s, state="readonly", width=10,
                                        values=[f"{i} s" if i < 60 else f"{i // 60} min" for i in INTERVALS])
        self.cb_interval.current(INTERVALS.index(self.cfg["scan_interval"]) if self.cfg["scan_interval"] in INTERVALS else 1)
        self.cb_interval.grid(row=1, column=1, sticky="w", padx=8, pady=(8, 0))
        self.cb_interval.bind("<<ComboboxSelected>>", self.on_interval)

        # TV
        s = self._section(out, "TV  (spunta una o più TV)")
        self.tree = ttk.Treeview(s, columns=("model", "ip"), show="tree headings", height=4, selectmode="none")
        self.tree.heading("#0", text="Nome")
        self.tree.heading("model", text="Modello")
        self.tree.heading("ip", text="IP")
        self.tree.column("#0", width=200)
        self.tree.column("model", width=190)
        self.tree.column("ip", width=110)
        self.tree.pack(fill="x")
        self.tree.bind("<ButtonRelease-1>", self.on_tree_click)
        self.lbl_scan = ttk.Label(s, text="Ricerca in corso…", foreground="#9aa0a6")
        self.lbl_scan.pack(fill="x", pady=(6, 0))

        # sorgente
        s = self._section(out, "Cosa trasmettere")
        s.columnconfigure(2, weight=1)
        self.v_mode = tk.StringVar(value=self.cfg["mode"])
        for i, (txt, val) in enumerate((("Schermo intero", "screen"), ("Area", "region"), ("Finestra", "window"))):
            ttk.Radiobutton(s, text=txt, variable=self.v_mode, value=val, command=self.on_opt).grid(
                row=i, column=0, sticky="w", pady=3)
        self.cb_monitor = ttk.Combobox(s, state="readonly", values=self._monitor_labels())
        self.cb_monitor.current(min(self.cfg["monitor"], len(self.monitors) - 1))
        self.cb_monitor.grid(row=0, column=1, columnspan=2, sticky="ew", padx=8)
        self.cb_monitor.bind("<<ComboboxSelected>>", self.on_monitor)
        self.lbl_area = ttk.Label(s, text="")
        self.lbl_area.grid(row=1, column=1, sticky="w", padx=8)
        ttk.Button(s, text="✚  Scegli area…", command=self.pick_area).grid(row=1, column=2, sticky="e", padx=8)
        self.cb_window = ttk.Combobox(s, state="readonly", postcommand=self._refresh_windows)
        self.cb_window.set(self.cfg["window"] or "seleziona una finestra…")
        self.cb_window.grid(row=2, column=1, columnspan=2, sticky="ew", padx=8)
        self.cb_window.bind("<<ComboboxSelected>>", self.on_window)
        wb = ttk.Frame(s)
        wb.grid(row=3, column=1, columnspan=2, sticky="ew", padx=8, pady=(6, 0))
        self.lbl_wcrop = ttk.Label(wb, text="", foreground="#9aa0a6")
        self.lbl_wcrop.pack(side="left")
        ttk.Button(wb, text="Intera", command=self.clear_wcrop).pack(side="right", padx=(6, 0))
        ttk.Button(wb, text="✂  Ritaglia sul player…", command=self.pick_wcrop).pack(side="right")
        ttk.Label(s, text="Spostabile e parzialmente copribile; non ridotta a icona (Chrome coperto del tutto si ferma).",
                  foreground="#9aa0a6").grid(row=4, column=1, columnspan=2, sticky="w", padx=8, pady=(4, 0))

        # opzioni
        s = self._section(out, "Opzioni")
        s.columnconfigure(1, weight=1)
        sw = "Switch.TCheckbutton" if self._themed else "TCheckbutton"
        self.v_audio = tk.BooleanVar(value=self.cfg["audio"])
        ttk.Checkbutton(s, text="Trasmetti l'audio del PC", variable=self.v_audio, style=sw,
                        command=self.on_opt).grid(row=0, column=0, columnspan=2, sticky="w")
        ttk.Label(s, text="Qualità").grid(row=1, column=0, sticky="w", pady=(8, 0))
        self.cb_quality = ttk.Combobox(s, state="readonly", values=[q[0] for q in QUALITY], width=22)
        self.cb_quality.current(next((i for i, q in enumerate(QUALITY) if q[1] == self.cfg["bitrate"]), 2))
        self.cb_quality.grid(row=1, column=1, sticky="w", padx=8, pady=(8, 0))
        ttk.Label(s, text="Fotogrammi").grid(row=2, column=0, sticky="w", pady=(8, 0))
        self.cb_fps = ttk.Combobox(s, state="readonly", values=[f"{f} fps" for f in FPS], width=22)
        self.cb_fps.current(FPS.index(self.cfg["fps"]) if self.cfg["fps"] in FPS else 2)
        self.cb_fps.grid(row=2, column=1, sticky="w", padx=8, pady=(8, 0))
        ttk.Label(s, text="Risoluzione max").grid(row=3, column=0, sticky="w", pady=(8, 0))
        self.cb_res = ttk.Combobox(s, state="readonly", values=[x[0] for x in RES], width=22)
        self.cb_res.current(1 if self.cfg["max_height"] >= 1080 else 0)
        self.cb_res.grid(row=3, column=1, sticky="w", padx=8, pady=(8, 0))
        for cb in (self.cb_quality, self.cb_fps, self.cb_res):
            cb.bind("<<ComboboxSelected>>", self.on_opt)
        self.v_auto = tk.BooleanVar(value=winutil.autostart_enabled())
        ttk.Checkbutton(s, text="Avvia con Windows (nella barra)", variable=self.v_auto, style=sw,
                        command=self.on_autostart).grid(row=4, column=0, columnspan=2, sticky="w", pady=(10, 0))

        # telecomando
        s = self._section(out, "Telecomando dal telefono")
        self.v_remote = tk.BooleanVar(value=self.cfg["remote_enabled"])
        ttk.Checkbutton(s, text="Attivo", variable=self.v_remote, style=sw,
                        command=self.on_remote).pack(side="left")
        ttk.Button(s, text="📱  Mostra QR code", command=self.show_qr).pack(side="right")

        # pulsante principale
        self.btn = ttk.Button(out, text="▶   Avvia streaming", command=self.toggle,
                              style="Accent.TButton" if self._themed else "TButton")
        self.btn.pack(fill="x", pady=(16, 8), ipady=8)

        # log
        self.txt = tk.Text(out, height=5, width=60, bg=bg, fg="#9aa0a6", relief="flat", font=("Consolas", 9),
                           state="disabled", wrap="none", highlightthickness=0, insertbackground=fg)
        self.txt.pack(fill="both", expand=True)
        self._refresh_mode_widgets()

    def _place_window(self):
        """Dimensione compatta, centrata sul monitor principale."""
        self.root.update_idletasks()
        w, h = 640, self.root.winfo_reqheight()
        m = self.monitors[0] if self.monitors else {"x": 0, "y": 0, "w": 1920, "h": 1080}
        x, y = m["x"] + (m["w"] - w) // 2, m["y"] + max(0, (m["h"] - h) // 2 - 40)
        self.root.geometry(f"{w}x{h}+{x}+{y}")

    def _monitor_labels(self):
        return [f"Monitor {i + 1}  ·  {m['w']}×{m['h']}" + ("  (principale)" if m["primary"] else "")
                for i, m in enumerate(self.monitors)]

    def _refresh_windows(self):
        self.cb_window.configure(values=winutil.windows())

    def _refresh_mode_widgets(self):
        r = self.cfg["region"]
        self.lbl_area.configure(text=f"{r[2]}×{r[3]}  da ({r[0]}, {r[1]})" if r else "nessuna area scelta")
        wc = self.cfg.get("wcrop")
        self.lbl_wcrop.configure(text=f"solo ritaglio {wc[2]}×{wc[3]}" if wc else "intera finestra")

    # ------------------------------------------------------------ tray
    def _t(self, fn):
        """Esegue fn nel thread della UI (le callback della tray arrivano da un altro thread)."""
        return lambda icon=None, item=None: self.ev.put(("call", fn))

    def _menu(self):
        I, M = pystray.MenuItem, pystray.Menu

        def tv_items():
            if not self.tvs:
                return (I("Nessuna TV trovata", None, enabled=False),)
            return tuple(I(t["name"], self._t(lambda u=t["udn"]: self.toggle_tv(u)),
                           checked=lambda i, u=t["udn"]: u in (self.cfg["tv_udns"] or [])) for t in self.tvs)

        def mode_item(txt, val, enabled=lambda i: True):
            return I(txt, self._t(lambda: self.set_mode(val)), checked=lambda i: self.cfg["mode"] == val,
                     radio=True, enabled=enabled)

        return M(
            I(lambda i: "⏹  Ferma streaming" if self.state in BUSY else "▶  Avvia streaming", self._t(self.toggle)),
            M.SEPARATOR,
            I("TV", M(tv_items)),
            I("Cosa trasmettere", M(
                mode_item("Schermo intero", "screen"),
                mode_item("Area scelta", "region", lambda i: bool(self.cfg["region"])),
                mode_item("Finestra", "window", lambda i: bool(self.cfg["window"])),
                M.SEPARATOR,
                I("Scegli nuova area…", self._t(self.pick_area)),
                I("Ritaglia finestra sul player…", self._t(self.pick_wcrop),
                  enabled=lambda i: bool(self.cfg["window"])),
            )),
            I("Audio del PC", self._t(self.toggle_audio), checked=lambda i: self.cfg["audio"]),
            I("Telecomando dal telefono (QR code)…", self._t(self.show_qr)),
            I("Cerca TV ora", self._t(self.scan_now)),
            M.SEPARATOR,
            I("Apri TVCast", self._t(self.show), default=True),
            I("Esci", self._t(self.quit)),
        )

    # ------------------------------------------------------------ ricerca TV
    def _scanner(self):
        while not self._quit:
            try:
                ads = core.list_adapters()
                self.ev.put(("adapters", ads))
                ip = self.cfg["adapter"]
                ips = [ip] if ip and any(a["ip"] == ip for a in ads) else [a["ip"] for a in ads]
                self.ev.put(("scanning",))
                self.ev.put(("tvs", core.discover(ips)))
            except Exception:
                log.exception("Errore nella ricerca TV")
            self._scan_now.wait(self.cfg["scan_interval"])
            self._scan_now.clear()

    def scan_now(self):
        self._scan_now.set()

    def _merge_tvs(self, found):
        # una TV sparisce dalla lista solo dopo 2 ricerche consecutive senza risposta
        by = {t["udn"]: t for t in self.tvs}
        for t in found:
            by[t["udn"]] = t
            self._misses[t["udn"]] = 0
        seen = {t["udn"] for t in found}
        for u in list(by):
            if u not in seen:
                self._misses[u] = self._misses.get(u, 0) + 1
                busy_tv = self.state in BUSY and any(t["udn"] == u for t in self.streamer.tvs)
                if self._misses[u] >= 2 and not busy_tv:
                    del by[u]
        self.tvs = sorted(by.values(), key=lambda t: t["name"].lower())

    def _update_tree(self):
        if self.cfg["tv_udns"] is None and self.tvs:  # primo avvio: spunta la prima TV
            self.cfg["tv_udns"] = [self.tvs[0]["udn"]]
            self.save()
        sel = self.cfg["tv_udns"] or []
        self.tree.delete(*self.tree.get_children())
        for t in self.tvs:
            self.tree.insert("", "end", iid=t["udn"], text=("☑  " if t["udn"] in sel else "☐  ") + t["name"],
                             values=(t["model"] or t["maker"], t["ip"]))
        n = len(self.tvs)
        self.lbl_scan.configure(
            text=(f"{n} TV trovat{'a' if n == 1 else 'e'}  ·  ultimo controllo {time.strftime('%H:%M:%S')}"
                  if n else "Nessuna TV trovata: controlla che sia accesa e sulla stessa rete della scheda scelta."))

    # ------------------------------------------------------------ eventi UI
    def on_adapter(self, e=None):
        i = self.cb_adapter.current()
        self.cfg["adapter"] = "" if i <= 0 else self.adapters[i - 1]["ip"]
        self.save()
        self.tvs = []
        self._update_tree()
        self.scan_now()

    def on_interval(self, e=None):
        self.cfg["scan_interval"] = INTERVALS[self.cb_interval.current()]
        self.save()
        self.scan_now()

    def on_tree_click(self, e):
        row = self.tree.identify_row(e.y)
        if row:
            self.toggle_tv(row)

    def toggle_tv(self, udn):
        sel = list(self.cfg["tv_udns"] or [])
        sel.remove(udn) if udn in sel else sel.append(udn)
        self.cfg["tv_udns"] = sel
        self.save()
        self._update_tree()
        self.tray.update_menu()
        if self.state in BUSY:  # a caldo: le altre TV non si interrompono
            self.streamer.set_targets(self._selected_tvs())

    def on_monitor(self, e=None):
        self.cfg["monitor"] = self.cb_monitor.current()
        self.cfg["region"] = None
        if self.cfg["mode"] == "region":
            self.v_mode.set("screen")
        self.on_opt()

    def on_window(self, e=None):
        if self.cb_window.get() != self.cfg["window"]:
            self.cfg["wcrop"] = None  # il ritaglio vale solo per la finestra per cui è stato scelto
        self.cfg["window"] = self.cb_window.get()
        self._win_hwnd = winutil.find_window(self.cfg["window"])
        self.v_mode.set("window")
        self.on_opt()

    def on_opt(self, e=None):
        c = self.cfg
        mode = self.v_mode.get()
        if mode == "region" and not c["region"]:
            self.v_mode.set(c["mode"])
            self.pick_area()
            return
        if mode == "window" and not c["window"]:
            self.v_mode.set(c["mode"])
            self.cb_window.focus_set()
            self.cb_window.event_generate("<Down>")
            return
        c["mode"] = mode
        c["audio"] = self.v_audio.get()
        c["bitrate"] = QUALITY[self.cb_quality.current()][1]
        c["fps"] = FPS[self.cb_fps.current()]
        c["max_height"] = RES[self.cb_res.current()][1]
        self.save()
        self._refresh_mode_widgets()
        self.tray.update_menu()
        self._schedule_restart()

    def on_autostart(self):
        try:
            winutil.set_autostart(self.v_auto.get())
        except OSError as e:
            messagebox.showerror("TVCast", f"Impossibile modificare l'avvio automatico:\n{e}")

    def set_mode(self, m):
        self.v_mode.set(m)
        self.on_opt()

    def toggle_audio(self):
        self.v_audio.set(not self.v_audio.get())
        self.on_opt()

    def clear_wcrop(self):
        self.cfg["wcrop"] = None
        self.on_opt()

    def pick_wcrop(self):
        """Ritaglio dentro la finestra scelta: resta valido anche se la finestra viene spostata o coperta."""
        hwnd = self._window_hwnd()
        if not hwnd:
            self.show()
            messagebox.showinfo("TVCast", "Scegli prima una finestra aperta dall'elenco «Finestra».")
            return
        winutil.bring_to_front(hwnd)
        cx, cy, cw, ch = winutil.client_rect(hwnd)
        was_visible = self.root.state() != "withdrawn"
        self.root.withdraw()
        self.root.update()
        self.root.after(300)  # lascia il tempo alla finestra di venire in primo piano
        mons = winutil.monitors()
        mon = mons[winutil.monitor_at(cx + cw // 2, cy + ch // 2)]
        r = pick_region(self.root, mon)
        if was_visible:
            self.show()
        if not r:
            return
        x0, y0 = mon["x"] + r[0] - cx, mon["y"] + r[1] - cy  # da coordinate monitor a coordinate finestra
        x1, y1 = min(cw, x0 + r[2]), min(ch, y0 + r[3])
        x0, y0 = max(0, x0), max(0, y0)
        w, h = (x1 - x0) // 2 * 2, (y1 - y0) // 2 * 2
        if w < 64 or h < 64:
            messagebox.showinfo("TVCast", "Il ritaglio deve stare dentro la finestra scelta.")
            return
        self.cfg["wcrop"] = [x0, y0, w, h]
        self.v_mode.set("window")
        self.on_opt()

    # ------------------------------------------------------------ telecomando dal telefono
    def _start_remote(self):
        import secrets
        if not self.cfg["remote_token"]:
            self.cfg["remote_token"] = secrets.token_urlsafe(9)
            self.save()
        try:
            self.remote = remote.RemoteServer(self, self.cfg["remote_token"], self.cfg["remote_port"])
            self.remote.start()
        except Exception as e:
            self.remote = None
            log.error("Telecomando non avviato: %s", e)

    def on_remote(self):
        self.cfg["remote_enabled"] = self.v_remote.get()
        self.save()
        if self.cfg["remote_enabled"] and not self.remote:
            self._start_remote()
        elif not self.cfg["remote_enabled"] and self.remote:
            self.remote.stop()
            self.remote = None
            log.info("Telecomando disattivato")

    def _local_ip(self):
        if self.cfg["adapter"]:
            return self.cfg["adapter"]
        for t in self._selected_tvs() or self.tvs:
            if t.get("local_ip"):
                return t["local_ip"]
        try:
            return core.route_ip("8.8.8.8")
        except OSError:
            return self.adapters[0]["ip"] if self.adapters else "127.0.0.1"

    def show_qr(self):
        if not self.remote:
            self.v_remote.set(True)
            self.on_remote()
            if not self.remote:
                messagebox.showerror("TVCast", "Impossibile avviare il telecomando (vedi registro).")
                return
        import qrcode
        url = self.remote.url(self._local_ip())
        if self._qr_win and self._qr_win.winfo_exists():
            self._qr_win.destroy()
        w = self._qr_win = tk.Toplevel(self.root)
        w.title("TVCast · Telecomando")
        w.resizable(False, False)
        w.attributes("-topmost", True)
        f = ttk.Frame(w, padding=20)
        f.pack(fill="both", expand=True)
        ttk.Label(f, text="Inquadra con la fotocamera del telefono", font=("Segoe UI Semibold", 13)).pack()
        ttk.Label(f, text="Il telefono deve essere sulla stessa rete del PC.", foreground="#9aa0a6").pack(pady=(2, 12))
        img = qrcode.make(url, border=2).convert("RGB").resize((300, 300), Image.NEAREST)
        w._qr = ImageTk.PhotoImage(img)
        ttk.Label(f, image=w._qr).pack()
        e = ttk.Entry(f, width=46)
        e.insert(0, url)
        e.configure(state="readonly")
        e.pack(pady=(12, 6), fill="x")
        b = ttk.Frame(f)
        b.pack(fill="x")

        def copy():
            self.root.clipboard_clear()
            self.root.clipboard_append(url)

        def new_key():
            if messagebox.askyesno("TVCast", "Creo una nuova chiave? Il vecchio QR code smetterà di funzionare.",
                                   parent=w):
                self.cfg["remote_token"] = ""
                if self.remote:
                    self.remote.stop()
                self._start_remote()
                self.show_qr()

        ttk.Button(b, text="Copia indirizzo", command=copy).pack(side="left")
        ttk.Button(b, text="Nuova chiave", command=new_key).pack(side="right")
        w.update_idletasks()
        x = self.root.winfo_rootx() if self.root.state() != "withdrawn" else (self.monitors[0]["w"] - w.winfo_width()) // 2
        w.geometry(f"+{max(0, x)}+{max(0, self.root.winfo_rooty() if self.root.state() != 'withdrawn' else 200)}")
        w.focus_force()

    # api usata dal server del telecomando (chiamata da un altro thread: niente Tk qui)
    def _window_hwnd(self):
        """HWND della finestra scelta; se il titolo è cambiato (es. nuova pagina) lo aggiorna."""
        h = self._win_hwnd
        if not winutil.is_window(h):
            h = self._win_hwnd = winutil.find_window(self.cfg["window"])
        if h:
            t = winutil.window_title(h)
            if t and t != self.cfg["window"]:
                self.cfg["window"] = t
        return h

    def target_hwnd(self):
        c = self.cfg
        if c["mode"] == "window" and c["window"]:
            return self._window_hwnd()
        mons = self.monitors or winutil.monitors()
        m = mons[min(c["monitor"], len(mons) - 1)]
        if c["mode"] == "region" and c["region"]:
            x, y, w, h = c["region"]
            hw = winutil.window_at(m["x"] + x + w // 2, m["y"] + y + h // 2)
        else:
            hw = winutil.window_at(m["x"] + m["w"] // 2, m["y"] + m["h"] // 2)
        return 0 if hw and winutil.window_title(hw) == "TVCast" else hw

    def status(self):
        hw = self.target_hwnd()
        return {"state": self.state, "msg": self.status_msg, "busy": self.state in BUSY,
                "title": winutil.window_title(hw) if hw else "", "full_page": self.full_page,
                "can_crop": self.cfg["mode"] == "window" and bool(self.cfg["wcrop"])}

    def toggle_stream(self):
        self.ev.put(("call", self.toggle))

    def set_full_page(self, on):
        def apply():
            if self.full_page != on:
                self.full_page = on
                log.info("Sulla TV: %s", "pagina intera" if on else "solo player")
                self._schedule_restart()
        self.ev.put(("call", apply))

    def pick_area(self):
        was_visible = self.root.state() != "withdrawn"
        self.root.withdraw()
        self.root.update()
        self.monitors = winutil.monitors()
        mon = self.monitors[min(self.cfg["monitor"], len(self.monitors) - 1)]
        r = pick_region(self.root, mon)
        if was_visible:
            self.show()
        if r:
            self.cfg["region"] = list(r)
            self.v_mode.set("region")
            self.on_opt()

    # ------------------------------------------------------------ streaming
    def _selected_tvs(self):
        sel = self.cfg["tv_udns"] or []
        return [t for t in self.tvs if t["udn"] in sel]

    def toggle(self):
        if self.state in BUSY:
            self._set_status("idle", "Arresto…")
            threading.Thread(target=self.streamer.stop, daemon=True).start()
        else:
            self.start()

    def start(self):
        tvs = self._selected_tvs()
        if not tvs:
            self.show()
            messagebox.showinfo("TVCast", "Spunta almeno una TV dalla lista.")
            return
        opts = {k: self.cfg[k] for k in ("mode", "monitor", "region", "window", "wcrop", "audio", "fps",
                                         "bitrate", "max_height", "encoder")}
        if self.full_page:
            opts["wcrop"] = None
        if opts["mode"] == "window":
            opts["hwnd"] = self._window_hwnd()
        threading.Thread(target=self.streamer.start, args=(tvs, opts), daemon=True).start()

    def _schedule_restart(self):
        if self.state not in BUSY:
            return
        if self._restart_job:
            self.root.after_cancel(self._restart_job)
        self._restart_job = self.root.after(1200, self._do_restart)

    def _do_restart(self):
        self._restart_job = None
        log.info("Impostazioni cambiate: riavvio lo streaming")
        self.start()

    def _set_status(self, state, msg):
        prev = self.state
        self.state, self.status_msg = state, msg
        self.dot.itemconfigure(self._dot, fill=COLORS[state])
        self.lbl_status.configure(text=LABELS[state])
        self.lbl_detail.configure(text=msg)
        self.btn.configure(text="⏹   Ferma streaming" if state in BUSY else "▶   Avvia streaming")
        self.tray.icon = self.icons[state]
        self.tray.title = f"TVCast — {msg}"[:120]
        self.tray.update_menu()
        if state != prev and state in ("playing", "error"):
            try:
                self.tray.notify(msg, "TVCast")
            except Exception:
                pass

    # ------------------------------------------------------------ loop eventi
    def _poll(self):
        try:
            while True:
                ev = self.ev.get_nowait()
                kind = ev[0]
                if kind == "status":
                    self._set_status(ev[1], ev[2])
                elif kind == "log":
                    self._append_log(ev[1])
                elif kind == "tvs":
                    self._merge_tvs(ev[1])
                    self._update_tree()
                    self.tray.update_menu()
                elif kind == "scanning":
                    if not self.tvs:
                        self.lbl_scan.configure(text="Ricerca in corso…")
                elif kind == "adapters":
                    self._update_adapters(ev[1])
                elif kind == "call":
                    ev[1]()
        except queue.Empty:
            pass
        if not self._quit:
            self.root.after(100, self._poll)

    def _update_adapters(self, ads):
        if ads == self.adapters:
            return
        self.adapters = ads
        vals = ["Automatico (tutte le schede)"] + [f"{a['name']}  ·  {a['ip']}" for a in ads]
        self.cb_adapter.configure(values=vals)
        idx = next((i + 1 for i, a in enumerate(ads) if a["ip"] == self.cfg["adapter"]), 0)
        self.cb_adapter.current(idx)

    def _append_log(self, line):
        t = self.txt
        t.configure(state="normal")
        t.insert("end", line + "\n")
        if int(t.index("end-1c").split(".")[0]) > 300:
            t.delete("1.0", "50.0")
        t.see("end")
        t.configure(state="disabled")

    # ------------------------------------------------------------ finestra
    def show(self):
        if self.root.state() == "withdrawn":
            self._place_window()
        self.root.deiconify()
        self.root.lift()
        self.root.attributes("-topmost", True)
        self.root.after(200, lambda: self.root.attributes("-topmost", False))
        self.root.focus_force()

    def hide(self):
        self.root.withdraw()
        if not self._hide_tip_shown:
            self._hide_tip_shown = True
            try:
                self.tray.notify("TVCast resta attivo nella barra delle applicazioni.", "TVCast")
            except Exception:
                pass

    def quit(self):
        self._quit = True
        if self.remote:
            self.remote.stop()
        self._scan_now.set()
        self.root.withdraw()
        self.streamer.stop()
        self.tray.stop()
        self.root.destroy()

    def run(self):
        self.root.mainloop()


def main():
    winutil.set_dpi_aware()
    if not winutil.single_instance():
        import ctypes
        ctypes.windll.user32.MessageBoxW(None, "TVCast è già in esecuzione: trovi l'icona nella barra.",
                                         "TVCast", 0x40)
        return
    App(hidden="--tray" in sys.argv).run()


if __name__ == "__main__":
    main()
