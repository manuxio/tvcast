"""Funzioni Windows: DPI, monitor, finestre, avvio automatico, istanza singola."""
import ctypes
import os
import sys
from ctypes import wintypes

user32 = ctypes.windll.user32
kernel32 = ctypes.windll.kernel32


def set_dpi_aware():
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)  # per-monitor: coordinate in pixel reali
    except Exception:
        try:
            user32.SetProcessDPIAware()
        except Exception:
            pass


class _MONITORINFOEXW(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT), ("rcWork", wintypes.RECT),
                ("dwFlags", wintypes.DWORD), ("szDevice", wintypes.WCHAR * 32)]


def monitors():
    """Monitor ordinati: principale per primo (stesso ordine usato da ddagrab nella maggior parte dei casi)."""
    res = []
    proto = ctypes.WINFUNCTYPE(ctypes.c_int, wintypes.HMONITOR, wintypes.HDC,
                               ctypes.POINTER(wintypes.RECT), wintypes.LPARAM)

    def cb(h, hdc, rc, lp):
        mi = _MONITORINFOEXW()
        mi.cbSize = ctypes.sizeof(mi)
        user32.GetMonitorInfoW(h, ctypes.byref(mi))
        r = mi.rcMonitor
        res.append({"x": r.left, "y": r.top, "w": r.right - r.left, "h": r.bottom - r.top,
                    "primary": bool(mi.dwFlags & 1), "device": mi.szDevice})
        return 1

    user32.EnumDisplayMonitors(None, None, proto(cb), 0)
    res.sort(key=lambda m: (not m["primary"], m["x"], m["y"]))
    return res


def windows():
    """Titoli delle finestre visibili (non minimizzate) catturabili."""
    titles = []
    proto = ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)

    def cb(h, lp):
        if user32.IsWindowVisible(h) and not user32.IsIconic(h):
            n = user32.GetWindowTextLengthW(h)
            if n:
                b = ctypes.create_unicode_buffer(n + 1)
                user32.GetWindowTextW(h, b, n + 1)
                t = b.value.strip()
                ex = user32.GetWindowLongW(h, -20)  # GWL_EXSTYLE
                if t and not ex & 0x80 and t not in ("Program Manager", "TVCast"):  # WS_EX_TOOLWINDOW
                    titles.append(t)
        return True

    user32.EnumWindows(proto(cb), 0)
    return sorted(set(titles), key=str.lower)


def find_window(title):
    """HWND della finestra con quel titolo (esatto, altrimenti la prima che lo contiene)."""
    if not title:
        return 0
    h = user32.FindWindowW(None, title)
    if h:
        return h
    found = []
    proto = ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)

    def cb(hw, lp):
        n = user32.GetWindowTextLengthW(hw)
        if n and user32.IsWindowVisible(hw):
            b = ctypes.create_unicode_buffer(n + 1)
            user32.GetWindowTextW(hw, b, n + 1)
            if title.lower() in b.value.lower():
                found.append(hw)
                return False
        return True

    user32.EnumWindows(proto(cb), 0)
    return found[0] if found else 0


def bring_to_front(hwnd):
    """Ripristina (se ridotta a icona) e porta in primo piano la finestra."""
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, 9)  # SW_RESTORE
    # trucco ALT: Windows consente SetForegroundWindow solo dopo un input recente
    user32.keybd_event(0x12, 0, 0, 0)
    user32.keybd_event(0x12, 0, 2, 0)
    user32.SetForegroundWindow(hwnd)


def is_window(hwnd):
    return bool(hwnd) and bool(user32.IsWindow(hwnd))


def is_minimized(hwnd):
    return bool(user32.IsIconic(hwnd))


def client_rect(hwnd):
    """Area interna della finestra in coordinate schermo (pixel reali): (x, y, w, h)."""
    r = wintypes.RECT()
    user32.GetClientRect(hwnd, ctypes.byref(r))
    p = wintypes.POINT(0, 0)
    user32.ClientToScreen(hwnd, ctypes.byref(p))
    return p.x, p.y, r.right, r.bottom


def monitor_at(x, y):
    """Indice (nell'ordine di monitors()) del monitor che contiene il punto."""
    for i, m in enumerate(monitors()):
        if m["x"] <= x < m["x"] + m["w"] and m["y"] <= y < m["y"] + m["h"]:
            return i
    return 0


def window_at(x, y):
    """Finestra principale sotto il punto (coordinate schermo)."""
    h = user32.WindowFromPoint(wintypes.POINT(x, y))
    return user32.GetAncestor(h, 2) if h else 0  # GA_ROOT


def window_title(hwnd):
    n = user32.GetWindowTextLengthW(hwnd)
    b = ctypes.create_unicode_buffer(n + 1)
    user32.GetWindowTextW(hwnd, b, n + 1)
    return b.value


# ---------------------------------------------------------------- istantanea finestra (anche se coperta)
gdi32 = ctypes.windll.gdi32


class _BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [("biSize", wintypes.DWORD), ("biWidth", wintypes.LONG), ("biHeight", wintypes.LONG),
                ("biPlanes", wintypes.WORD), ("biBitCount", wintypes.WORD), ("biCompression", wintypes.DWORD),
                ("biSizeImage", wintypes.DWORD), ("biXPelsPerMeter", wintypes.LONG),
                ("biYPelsPerMeter", wintypes.LONG), ("biClrUsed", wintypes.DWORD), ("biClrImportant", wintypes.DWORD)]


def snapshot(hwnd):
    """Immagine PIL dell'area interna della finestra, anche se coperta da altre (PrintWindow)."""
    from PIL import Image
    _, _, w, h = client_rect(hwnd)
    if w <= 0 or h <= 0:
        return None
    hdc = user32.GetDC(hwnd)
    mem = gdi32.CreateCompatibleDC(hdc)
    bmp = gdi32.CreateCompatibleBitmap(hdc, w, h)
    old = gdi32.SelectObject(mem, bmp)
    try:
        user32.PrintWindow(hwnd, mem, 3)  # PW_CLIENTONLY | PW_RENDERFULLCONTENT (serve per Chrome)
        bi = _BITMAPINFOHEADER(ctypes.sizeof(_BITMAPINFOHEADER), w, -h, 1, 32, 0, 0, 0, 0, 0, 0)
        buf = ctypes.create_string_buffer(w * h * 4)
        gdi32.GetDIBits(mem, bmp, 0, h, buf, ctypes.byref(bi), 0)
        return Image.frombuffer("RGB", (w, h), buf, "raw", "BGRX", 0, 1)
    finally:
        gdi32.SelectObject(mem, old)
        gdi32.DeleteObject(bmp)
        gdi32.DeleteDC(mem)
        user32.ReleaseDC(hwnd, hdc)


# ---------------------------------------------------------------- input simulato
_ULONG_PTR = ctypes.c_size_t


class _MOUSEINPUT(ctypes.Structure):
    _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG), ("mouseData", wintypes.DWORD),
                ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD), ("dwExtraInfo", _ULONG_PTR)]


class _KEYBDINPUT(ctypes.Structure):
    _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD), ("dwFlags", wintypes.DWORD),
                ("time", wintypes.DWORD), ("dwExtraInfo", _ULONG_PTR)]


class _INPUTUNION(ctypes.Union):
    _fields_ = [("mi", _MOUSEINPUT), ("ki", _KEYBDINPUT)]


class _INPUT(ctypes.Structure):
    _fields_ = [("type", wintypes.DWORD), ("u", _INPUTUNION)]


def _send(*inputs):
    arr = (_INPUT * len(inputs))(*inputs)
    user32.SendInput(len(inputs), arr, ctypes.sizeof(_INPUT))


def _key(vk=0, scan=0, flags=0):
    return _INPUT(1, _INPUTUNION(ki=_KEYBDINPUT(vk, scan, flags, 0, 0)))


def _mouse(flags, data=0):
    return _INPUT(0, _INPUTUNION(mi=_MOUSEINPUT(0, 0, data & 0xFFFFFFFF, flags, 0, 0)))


def focus(hwnd):
    if user32.GetForegroundWindow() != hwnd:
        bring_to_front(hwnd)


def click_at(hwnd, fx, fy, right=False):
    """Clic nel punto (fx, fy) espresso in frazione 0..1 dell'area interna della finestra."""
    focus(hwnd)
    x, y, w, h = client_rect(hwnd)
    user32.SetCursorPos(x + int(fx * w), y + int(fy * h))
    down, up = (0x0008, 0x0010) if right else (0x0002, 0x0004)
    _send(_mouse(down), _mouse(up))


def scroll(hwnd, notches, fx=0.5, fy=0.5):
    focus(hwnd)
    x, y, w, h = client_rect(hwnd)
    user32.SetCursorPos(x + int(fx * w), y + int(fy * h))
    _send(_mouse(0x0800, int(notches * 120)))  # MOUSEEVENTF_WHEEL


def press(vk, *mods, hwnd=None):
    """Preme un tasto (virtual key) con eventuali modificatori, es. press(0x25, 0x12) = Alt+Freccia sinistra."""
    if hwnd:
        focus(hwnd)
    seq = [_key(m) for m in mods] + [_key(vk), _key(vk, flags=2)] + [_key(m, flags=2) for m in reversed(mods)]
    _send(*seq)


def type_text(text, hwnd=None):
    if hwnd:
        focus(hwnd)
    seq = []
    raw = text.encode("utf-16-le")
    for i in range(0, len(raw), 2):  # unità UTF-16 (gestisce anche emoji/coppie surrogate)
        u = raw[i] | raw[i + 1] << 8
        seq += [_key(0, u, 4), _key(0, u, 4 | 2)]  # KEYEVENTF_UNICODE
    if seq:
        _send(*seq)


# ---------------------------------------------------------------- avvio con Windows
_RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
_APP = "TVCast"


def _launch_cmd():
    exe = sys.executable
    pyw = os.path.join(os.path.dirname(exe), "pythonw.exe")
    script = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "TVCast.pyw")
    return f'"{pyw if os.path.exists(pyw) else exe}" "{script}" --tray'


def autostart_enabled():
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN_KEY) as k:
            winreg.QueryValueEx(k, _APP)
            return True
    except OSError:
        return False


def set_autostart(on):
    import winreg
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN_KEY, 0, winreg.KEY_SET_VALUE) as k:
        if on:
            winreg.SetValueEx(k, _APP, 0, winreg.REG_SZ, _launch_cmd())
        else:
            try:
                winreg.DeleteValue(k, _APP)
            except OSError:
                pass


# ---------------------------------------------------------------- istanza singola
_mutex = None


def single_instance():
    global _mutex
    _mutex = kernel32.CreateMutexW(None, False, "Local\\TVCast_single_instance")
    return kernel32.GetLastError() != 183  # ERROR_ALREADY_EXISTS
