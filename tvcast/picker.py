"""Selettore d'area: velo scuro sul monitor, trascina un rettangolo."""
import tkinter as tk

ACCENT = "#00e676"


def pick_region(master, mon, lock_16_9=True):
    """Ritorna (x, y, w, h) relativi al monitor, oppure None se annullato.
    16:9 bloccato di default (Shift = forma libera). Invio/rilascio+Invio conferma, Esc annulla."""
    top = tk.Toplevel(master)
    top.overrideredirect(True)
    top.geometry(f"{mon['w']}x{mon['h']}+{mon['x']}+{mon['y']}")
    top.attributes("-topmost", True, "-alpha", 0.4)
    top.configure(bg="black", cursor="crosshair")
    cv = tk.Canvas(top, bg="black", highlightthickness=0)
    cv.pack(fill="both", expand=True)
    W, H = mon["w"], mon["h"]
    hint = ("Trascina per scegliere l'area" + (" (16:9 — tieni Shift per forma libera)" if lock_16_9 else "")
            + "   ·   Invio conferma   ·   Esc annulla")
    cv.create_rectangle(W // 2 - 520, 18, W // 2 + 520, 70, fill="#202020", outline="")
    cv.create_text(W // 2, 44, fill="white", font=("Segoe UI", 15), text=hint)
    st = {"x0": 0, "y0": 0, "items": [], "res": None, "ok": False}

    def down(e):
        st["x0"], st["y0"] = e.x, e.y

    def drag(e):
        x0, y0 = st["x0"], st["y0"]
        w, h = e.x - x0, e.y - y0
        if lock_16_9 and not (e.state & 0x0001):
            h = int(abs(w) * 9 / 16) * (1 if h >= 0 else -1)
        L, T = max(0, min(x0, x0 + w)), max(0, min(y0, y0 + h))
        R, B = min(W, max(x0, x0 + w)), min(H, max(y0, y0 + h))
        st["res"] = (L, T, (R - L) // 2 * 2, (B - T) // 2 * 2)
        for i in st["items"]:
            cv.delete(i)
        st["items"] = [
            cv.create_rectangle(L, T, R, B, outline=ACCENT, width=3, fill="white", stipple="gray25"),
            cv.create_text(L + 10, T + 10, anchor="nw", fill=ACCENT, font=("Segoe UI", 14, "bold"),
                           text=f"{st['res'][2]} × {st['res'][3]}"),
        ]

    def ok(e=None):
        st["ok"] = True
        top.destroy()

    cv.bind("<ButtonPress-1>", down)
    cv.bind("<B1-Motion>", drag)
    cv.bind("<Double-Button-1>", ok)
    top.bind("<Return>", ok)
    top.bind("<KP_Enter>", ok)
    top.bind("<Escape>", lambda e: top.destroy())
    top.focus_force()
    top.grab_set()
    master.wait_window(top)
    r = st["res"]
    if not st["ok"] or not r or r[2] < 64 or r[3] < 64:
        return None
    return r
