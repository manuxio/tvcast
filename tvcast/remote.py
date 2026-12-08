"""Telecomando dal telefono: pagina web (aperta col QR code) che comanda la finestra trasmessa.

Sicurezza: tutte le richieste devono contenere il token segreto nell'URL (/r/<token>/...),
altrimenti chiunque nella rete potrebbe muovere mouse e tastiera del PC.
"""
import io
import json
import logging
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import winutil

log = logging.getLogger("tvcast")
DEFAULT_PORT = 47810

# tasti virtuali Windows
VK = {"space": 0x20, "left": 0x25, "up": 0x26, "right": 0x27, "down": 0x28, "esc": 0x1B, "enter": 0x0D,
      "f5": 0x74, "alt": 0x12, "ctrl": 0x11, "l": 0x4C, "voldown": 0xAE, "volup": 0xAF, "mute": 0xAD}


def port_in_use(port):
    import psutil
    try:
        return any(c.laddr and c.laddr.port == port and c.status == psutil.CONN_LISTEN
                   for c in psutil.net_connections("tcp4"))
    except Exception:
        return False


class RemoteServer:
    """api: oggetto con target_hwnd(), status() -> dict, toggle_stream(), set_full_page(bool)."""

    def __init__(self, api, token, port=DEFAULT_PORT):
        self.api, self.token, self.port = api, token, port
        self.srv = None
        self._links = None

    @property
    def links(self):
        if self._links is None:
            from .links import LinkReader
            self._links = LinkReader()
        return self._links

    def list_links(self):
        hwnd = self.api.target_hwnd()
        if not hwnd:
            raise RuntimeError("nessuna finestra da leggere")
        return self.links.list_links(hwnd)

    def start(self):
        handler = _make_handler(self)
        for p in [self.port] + list(range(DEFAULT_PORT + 1, DEFAULT_PORT + 40)):
            if port_in_use(p):  # su Windows il bind su 0.0.0.0 "riesce" anche se la porta è già usata
                continue
            try:
                self.srv = ThreadingHTTPServer(("0.0.0.0", p), handler)
                self.port = p
                break
            except OSError:
                continue
        if not self.srv:
            raise RuntimeError("nessuna porta libera per il telecomando")
        self.srv.daemon_threads = True
        threading.Thread(target=self.srv.serve_forever, daemon=True, name="remote").start()
        log.info("Telecomando attivo sulla porta %d", self.port)

    def stop(self):
        if self.srv:
            self.srv.shutdown()
            self.srv.server_close()
            self.srv = None

    def url(self, ip):
        return f"http://{ip}:{self.port}/r/{self.token}/"

    # ------------------------------------------------------------ comandi
    def command(self, c):
        cmd = c.get("cmd")
        if cmd == "stream":
            self.api.toggle_stream()
            return
        if cmd == "fullpage":
            self.api.set_full_page(bool(c.get("on")))
            return
        hwnd = self.api.target_hwnd()
        if not hwnd:
            raise RuntimeError("nessuna finestra da comandare")
        if winutil.is_minimized(hwnd):
            winutil.bring_to_front(hwnd)
        if cmd == "click":
            winutil.click_at(hwnd, float(c["x"]), float(c["y"]), right=bool(c.get("right")))
        elif cmd == "scroll":
            winutil.scroll(hwnd, int(c.get("n", -3)))
        elif cmd == "key":
            k = c["key"]
            if k == "back":
                winutil.press(VK["left"], VK["alt"], hwnd=hwnd)
            elif k in ("volup", "voldown", "mute"):
                winutil.press(VK[k])  # volume del PC (finisce anche sulla TV)
            else:
                winutil.press(VK[k], hwnd=hwnd)
        elif cmd == "url":
            text = str(c.get("text", "")).strip()
            if text:
                winutil.press(VK["l"], VK["ctrl"], hwnd=hwnd)
                winutil.type_text(text)
                winutil.press(VK["enter"])
        elif cmd == "link":
            url = self.links.open(c["i"])
            if url:  # il link non si lascia attivare: lo apro digitandone l'indirizzo
                winutil.press(VK["l"], VK["ctrl"], hwnd=hwnd)
                winutil.type_text(url)
                winutil.press(VK["enter"])
        elif cmd == "type":
            winutil.type_text(str(c.get("text", "")), hwnd=hwnd)
        else:
            raise RuntimeError(f"comando sconosciuto: {cmd}")

    def snapshot_jpeg(self, max_w=1000):
        hwnd = self.api.target_hwnd()
        img = winutil.snapshot(hwnd) if hwnd else None
        if img is None:
            return None
        if img.width > max_w:
            img = img.resize((max_w, int(img.height * max_w / img.width)))
        b = io.BytesIO()
        img.save(b, "JPEG", quality=70)
        return b.getvalue()


def _make_handler(rs):
    class H(BaseHTTPRequestHandler):
        def _path(self):
            parts = self.path.split("?")[0].strip("/").split("/")
            if len(parts) < 2 or parts[0] != "r" or parts[1] != rs.token:
                return None
            return "/".join(parts[2:])

        def _send(self, code, body, ctype="application/json"):
            if isinstance(body, str):
                body = body.encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            p = self._path()
            if p is None:
                return self._send(403, "accesso negato: usa il QR code di TVCast", "text/plain; charset=utf-8")
            if p == "":
                return self._send(200, PAGE, "text/html; charset=utf-8")
            if p == "shot.jpg":
                try:
                    jpg = rs.snapshot_jpeg()
                except Exception as e:
                    log.debug("snapshot fallita: %s", e)
                    jpg = None
                return self._send(200, jpg, "image/jpeg") if jpg else self._send(204, b"")
            if p == "state":
                return self._send(200, json.dumps(rs.api.status()))
            if p == "links":
                try:
                    return self._send(200, json.dumps({"ok": True, "links": rs.list_links()}))
                except Exception as e:
                    log.warning("Lettura link fallita: %s", e)
                    return self._send(200, json.dumps({"ok": False, "error": str(e)}))
            self._send(404, "{}")

        def do_POST(self):
            p = self._path()
            if p is None:
                return self._send(403, "{}")
            if p != "cmd":
                return self._send(404, "{}")
            try:
                c = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
                log.debug("Telecomando: %s", c)
                rs.command(c)
                self._send(200, '{"ok":true}')
            except Exception as e:
                log.warning("Comando dal telefono fallito: %s", e)
                self._send(400, json.dumps({"ok": False, "error": str(e)}))

        def log_message(self, *a):
            pass
    return H


PAGE = r"""<!doctype html>
<html lang="it"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,maximum-scale=1,user-scalable=no">
<meta name="theme-color" content="#16181d"><title>TVCast · Telecomando</title>
<style>
*{box-sizing:border-box;-webkit-tap-highlight-color:transparent}
html,body{overflow-x:hidden;width:100%}
.row>*,.grid>*,form>*{min-width:0}
button{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
body{margin:0;background:#16181d;color:#e8eaed;font-family:system-ui,Segoe UI,Roboto,sans-serif;
     padding:12px 12px 28px;max-width:720px;margin:auto;user-select:none}
header{display:flex;align-items:center;gap:10px;margin-bottom:10px}
header h1{font-size:20px;margin:0;flex:1}
.dot{width:12px;height:12px;border-radius:50%;background:#8a8f98}
#msg{font-size:13px;color:#9aa0a6;margin:-4px 0 10px;min-height:16px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.row{display:flex;gap:8px;margin-bottom:8px}
button{flex:1;border:0;border-radius:14px;padding:14px 6px;font-size:16px;color:#e8eaed;background:#2a2e36;
       font-family:inherit;touch-action:manipulation}
button:active{background:#3a404b;transform:scale(.97)}
button.primary{background:#2e7df6;color:#fff;font-weight:600}
button.on{background:#2ecc71;color:#08130c;font-weight:600}
#shotwrap{position:relative;border-radius:12px;overflow:hidden;background:#000;margin-bottom:6px;min-height:120px}
#shot{width:100%;display:block}
#ring{position:absolute;width:34px;height:34px;margin:-17px 0 0 -17px;border:3px solid #2ecc71;border-radius:50%;
      pointer-events:none;opacity:0;transition:opacity .4s}
.hint{font-size:12px;color:#9aa0a6;text-align:center;margin-bottom:12px}
.grid{display:grid;grid-template-columns:repeat(3,1fr);gap:8px;margin-bottom:8px}
form{display:flex;gap:8px;margin-top:4px}
input{flex:1;min-width:0;border:0;border-radius:14px;padding:14px;font-size:16px;background:#2a2e36;color:#e8eaed}
#err{color:#ff8a80;font-size:13px;min-height:16px;text-align:center}
#lpanel{position:fixed;inset:0;background:#16181d;display:none;flex-direction:column;z-index:10}
#lpanel.open{display:flex}
#lhead{display:flex;gap:8px;padding:12px}
#lhead input{flex:1}
#lhead button{flex:0 0 52px}
#linfo{font-size:12px;color:#9aa0a6;padding:0 14px 6px}
#llist{flex:1;overflow-y:auto;padding:0 12px 20px;-webkit-overflow-scrolling:touch}
.li{padding:12px 12px;border-radius:12px;background:#2a2e36;margin-bottom:6px}
.li:active{background:#3a404b}
.li b{display:block;font-weight:500;font-size:15px;line-height:1.3;word-break:break-word}
.li small{display:block;color:#8ab4f8;font-size:12px;margin-top:3px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
</style></head><body>
<header><div class="dot" id="dot"></div><h1>TVCast</h1></header>
<div id="msg">…</div>
<div class="row">
  <button id="bstream" class="primary">▶ Avvia sulla TV</button>
  <button id="bfull">Sulla TV: solo player</button>
</div>
<div class="row"><button id="blinks">🔗 Link della pagina</button></div>
<div id="shotwrap"><img id="shot" alt=""><div id="ring"></div></div>
<div class="hint">Tocca l'immagine per cliccare · tieni premuto per il tasto destro</div>
<div class="grid">
  <button data-key="left">⏪ Indietro</button>
  <button data-key="space">⏯ Play / Pausa</button>
  <button data-key="right">Avanti ⏩</button>
  <button data-scroll="3">⬆ Scorri</button>
  <button data-key="f5">⟳ Ricarica</button>
  <button data-scroll="-3">⬇ Scorri</button>
  <button data-key="back">← Pagina prec.</button>
  <button data-key="esc">Esc</button>
  <button data-key="enter">Invio</button>
  <button data-key="voldown">🔉 Vol −</button>
  <button data-key="mute">🔇 Muto</button>
  <button data-key="volup">🔊 Vol +</button>
</div>
<form id="furl"><input id="url" placeholder="Indirizzo o ricerca…" autocomplete="off" autocapitalize="off"><button class="primary" style="flex:0 0 80px">Vai</button></form>
<form id="ftype"><input id="txt" placeholder="Scrivi testo nella pagina…" autocomplete="off"><button style="flex:0 0 80px">Scrivi</button></form>
<div id="err"></div>
<div id="lpanel">
  <div id="lhead"><input id="lq" placeholder="Cerca tra i link…" autocomplete="off"><button id="lref">⟳</button><button id="lclose">✕</button></div>
  <div id="linfo"></div>
  <div id="llist"></div>
</div>
<script>
const base = location.pathname.replace(/\/?$/, '/');
const $ = id => document.getElementById(id);
let state = {};
async function cmd(c) {
  $('err').textContent = '';
  try {
    const r = await fetch(base + 'cmd', {method: 'POST', body: JSON.stringify(c)});
    const j = await r.json();
    if (!j.ok) $('err').textContent = j.error || 'errore';
  } catch (e) { $('err').textContent = 'PC non raggiungibile'; }
  setTimeout(refresh, 250); setTimeout(poll, 400);
}
// anteprima finestra
let timer = null;
function refresh() {
  clearTimeout(timer);
  const img = new Image();
  img.onload = () => { if (img.naturalWidth) $('shot').src = img.src; timer = setTimeout(refresh, 900); };
  img.onerror = () => { timer = setTimeout(refresh, 2000); };
  img.src = base + 'shot.jpg?t=' + Date.now();
}
function at(e) {
  const r = $('shot').getBoundingClientRect(), p = e.changedTouches ? e.changedTouches[0] : e;
  return {x: (p.clientX - r.left) / r.width, y: (p.clientY - r.top) / r.height, px: p.clientX - r.left, py: p.clientY - r.top};
}
function ring(p) { const g = $('ring'); g.style.left = p.px + 'px'; g.style.top = p.py + 'px'; g.style.opacity = 1; setTimeout(() => g.style.opacity = 0, 400); }
let pressT = 0, longDone = false;
$('shot').addEventListener('pointerdown', e => { longDone = false; pressT = setTimeout(() => { longDone = true; const p = at(e); ring(p); cmd({cmd: 'click', x: p.x, y: p.y, right: true}); }, 600); });
$('shot').addEventListener('pointerup', e => { clearTimeout(pressT); if (longDone) return; const p = at(e); if (p.x < 0 || p.x > 1 || p.y < 0 || p.y > 1) return; ring(p); cmd({cmd: 'click', x: p.x, y: p.y}); });
$('shot').addEventListener('pointerleave', () => clearTimeout(pressT));
$('shot').addEventListener('contextmenu', e => e.preventDefault());
document.querySelectorAll('[data-key]').forEach(b => b.onclick = () => cmd({cmd: 'key', key: b.dataset.key}));
document.querySelectorAll('[data-scroll]').forEach(b => b.onclick = () => cmd({cmd: 'scroll', n: +b.dataset.scroll}));
$('bstream').onclick = () => cmd({cmd: 'stream'});
$('bfull').onclick = () => cmd({cmd: 'fullpage', on: !state.full_page});
$('furl').onsubmit = e => { e.preventDefault(); const v = $('url').value; if (v) { cmd({cmd: 'url', text: v}); $('url').value = ''; $('url').blur(); } };
$('ftype').onsubmit = e => { e.preventDefault(); const v = $('txt').value; if (v) { cmd({cmd: 'type', text: v}); $('txt').value = ''; } };
// stato
const COLORS = {idle: '#8a8f98', starting: '#f5a623', waiting: '#f5a623', playing: '#2ecc71', error: '#e74c3c'};
async function poll() {
  try {
    state = await (await fetch(base + 'state')).json();
    $('dot').style.background = COLORS[state.state] || '#8a8f98';
    $('msg').textContent = (state.title ? '🪟 ' + state.title + '  ·  ' : '') + state.msg;
    $('bstream').textContent = state.busy ? '⏹ Ferma la TV' : '▶ Avvia sulla TV';
    $('bstream').className = state.busy ? 'on' : 'primary';
    $('bfull').style.display = state.can_crop ? '' : 'none';
    $('bfull').textContent = state.full_page ? 'Sulla TV: pagina intera' : 'Sulla TV: solo player';
  } catch (e) { $('msg').textContent = 'PC non raggiungibile…'; }
}
// elenco link della pagina
let links = [];
function host(u) { try { const x = new URL(u); return x.host + x.pathname.replace(/\/$/, ''); } catch (e) { return u; } }
function renderLinks() {
  const q = $('lq').value.trim().toLowerCase();
  const list = q ? links.filter(l => (l.text + ' ' + l.url).toLowerCase().includes(q)) : links;
  $('linfo').textContent = list.length + ' link' + (q ? ' su ' + links.length : '') + ' · tocca per aprire';
  const box = $('llist'); box.innerHTML = '';
  list.forEach(l => {
    const d = document.createElement('div'); d.className = 'li';
    const b = document.createElement('b'); b.textContent = l.text;
    const s = document.createElement('small'); s.textContent = host(l.url);
    d.append(b, s);
    d.onclick = () => { closeLinks(); cmd({cmd: 'link', i: l.i}); };
    box.append(d);
  });
}
async function loadLinks() {
  $('linfo').textContent = 'Leggo i link della pagina…'; $('llist').innerHTML = '';
  try {
    const j = await (await fetch(base + 'links')).json();
    if (!j.ok) { $('linfo').textContent = 'Errore: ' + j.error; return; }
    links = j.links; renderLinks();
  } catch (e) { $('linfo').textContent = 'PC non raggiungibile'; }
}
function closeLinks() { $('lpanel').classList.remove('open'); if (location.hash) history.replaceState(null, '', base); }
$('blinks').onclick = () => { $('lpanel').classList.add('open'); $('lq').value = ''; loadLinks(); };
$('lref').onclick = loadLinks;
$('lclose').onclick = closeLinks;
$('lq').oninput = renderLinks;
setInterval(poll, 2000); poll(); refresh();
if (location.hash === '#link') $('blinks').click();
document.addEventListener('visibilitychange', () => { if (!document.hidden) { poll(); refresh(); } });
</script>
</body></html>
"""
