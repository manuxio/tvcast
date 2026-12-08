"""Motore di TVCast: ricerca TV (DLNA/UPnP), controllo AVTransport, cattura con ffmpeg, server HTTP.

Usa solo standard DLNA/UPnP, quindi funziona con qualsiasi TV/renderer DLNA
(Samsung, LG, Sony, Philips, Panasonic...), non solo Samsung.
"""
import collections
import html
import logging
import os
import queue
import re
import select
import shutil
import socket
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

log = logging.getLogger("tvcast")

AVT = "urn:schemas-upnp-org:service:AVTransport:1"
RENDERER = "urn:schemas-upnp-org:device:MediaRenderer:1"
PROTO = "DLNA.ORG_OP=00;DLNA.ORG_CI=0;DLNA.ORG_FLAGS=01700000000000000000000000000000"
NO_WINDOW = 0x08000000 if os.name == "nt" else 0


# ================================================================ rete
def list_adapters():
    """Schede di rete attive con IPv4: [{'name': 'Ethernet 2', 'ip': '192.168.1.10'}, ...]"""
    import psutil
    stats = psutil.net_if_stats()
    out = []
    for name, addrs in psutil.net_if_addrs().items():
        st = stats.get(name)
        if st is not None and not st.isup:
            continue
        for a in addrs:
            if a.family == socket.AF_INET and not a.address.startswith(("127.", "169.254.")):
                out.append({"name": name, "ip": a.address})
    return sorted(out, key=lambda a: a["name"].lower())


def route_ip(target):
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect((target, 9))
        return s.getsockname()[0]
    finally:
        s.close()


def _xml(tag, text):
    m = re.search(rf"<(?:\w+:)?{tag}>(.*?)</(?:\w+:)?{tag}>", text, re.S)
    return html.unescape(m.group(1).strip()) if m else ""


def discover(local_ips, timeout=3.0):
    """Cerca renderer DLNA inviando M-SEARCH da ciascuna delle interfacce indicate."""
    socks = {}
    for ip in local_ips:
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.bind((ip, 0))
            s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF, socket.inet_aton(ip))
            s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 2)
            for st in (AVT, RENDERER):
                msg = ("M-SEARCH * HTTP/1.1\r\nHOST: 239.255.255.250:1900\r\nMAN: \"ssdp:discover\"\r\n"
                       f"MX: 2\r\nST: {st}\r\n\r\n").encode()
                s.sendto(msg, ("239.255.255.250", 1900))
                s.sendto(msg, ("239.255.255.250", 1900))
            socks[s] = ip
        except OSError as e:
            log.debug("discovery su %s fallita: %s", ip, e)
    locs, end = {}, time.time() + timeout
    while socks and time.time() < end:
        r, _, _ = select.select(list(socks), [], [], 0.3)
        for s in r:
            try:
                data, addr = s.recvfrom(65507)
            except OSError:
                continue
            m = re.search(rb"(?i)location:\s*(\S+)", data)
            if m:
                locs.setdefault(m.group(1).decode(), (addr[0], socks[s]))
    for s in socks:
        s.close()

    tvs = {}
    for loc, (ip, local) in locs.items():
        try:
            x = urllib.request.urlopen(loc, timeout=3).read().decode("utf-8", "ignore")
        except OSError:
            continue
        for svc in re.findall(r"<service>(.*?)</service>", x, re.S):
            if AVT in svc:
                udn = _xml("UDN", x) or loc
                tvs[udn] = {
                    "udn": udn, "ip": ip, "local_ip": local,
                    "name": _xml("friendlyName", x) or ip,
                    "maker": _xml("manufacturer", x), "model": _xml("modelName", x),
                    "control": urllib.parse.urljoin(loc, _xml("controlURL", svc)),
                }
    return sorted(tvs.values(), key=lambda t: t["name"].lower())


# ================================================================ controllo UPnP
def soap(tv, action, args="", timeout=5):
    body = (f'<?xml version="1.0" encoding="utf-8"?><s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/" '
            f's:encodingStyle="http://schemas.xmlsoap.org/soap/encoding/"><s:Body><u:{action} xmlns:u="{AVT}">'
            f"<InstanceID>0</InstanceID>{args}</u:{action}></s:Body></s:Envelope>").encode()
    req = urllib.request.Request(tv["control"], body, {
        "Content-Type": 'text/xml; charset="utf-8"', "SOAPAction": f'"{AVT}#{action}"'})
    try:
        return urllib.request.urlopen(req, timeout=timeout).read().decode("utf-8", "ignore")
    except urllib.error.HTTPError as e:
        detail = _xml("errorDescription", e.read().decode("utf-8", "ignore"))
        raise RuntimeError(f"{action}: HTTP {e.code} {detail}".strip())


def tv_state(tv):
    return _xml("CurrentTransportState", soap(tv, "GetTransportInfo", timeout=3))


def play_on_tv(tv, url, title="TVCast"):
    try:
        soap(tv, "Stop")
    except Exception:
        pass
    didl = ('<DIDL-Lite xmlns="urn:schemas-upnp-org:metadata-1-0/DIDL-Lite/" '
            'xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:upnp="urn:schemas-upnp-org:metadata-1-0/upnp/">'
            f'<item id="0" parentID="-1" restricted="1"><dc:title>{html.escape(title)}</dc:title>'
            '<upnp:class>object.item.videoItem</upnp:class>'
            f'<res protocolInfo="http-get:*:video/mp2t:{PROTO}">{html.escape(url)}</res></item></DIDL-Lite>')
    soap(tv, "SetAVTransportURI",
         f"<CurrentURI>{html.escape(url)}</CurrentURI><CurrentURIMetaData>{html.escape(didl)}</CurrentURIMetaData>")
    soap(tv, "Play", "<Speed>1</Speed>")


# ================================================================ audio di sistema
class LoopbackAudio:
    """Audio di sistema via WASAPI loopback, scritto a ritmo costante (silenzio se non suona niente,
    altrimenti ffmpeg si blocca in attesa dell'audio)."""

    def __init__(self):
        import pyaudiowpatch as pa
        self._pa = pa
        self.p = pa.PyAudio()
        wasapi = self.p.get_host_api_info_by_type(pa.paWASAPI)
        out = self.p.get_device_info_by_index(wasapi["defaultOutputDevice"])
        dev = out if out.get("isLoopbackDevice") else next(
            (d for d in self.p.get_loopback_device_info_generator() if out["name"] in d["name"]), None)
        if dev is None:
            self.p.terminate()
            raise RuntimeError("dispositivo audio loopback non trovato")
        self.dev, self.name = dev, out["name"]
        self.rate, self.ch = int(dev["defaultSampleRate"]), max(1, dev["maxInputChannels"])
        self.sink, self.stream = None, None
        self.buf, self.lock, self.running = bytearray(), threading.Lock(), False

    def start(self, sink=None, max_buffer=1.0):
        """sink: file-like su cui scrivere a ritmo costante (DLNA). None = modalità a richiesta con read()."""
        self.sink = sink
        self.max_buffer = max_buffer
        if self.stream:
            return
        self.running = True
        self.stream = self.p.open(format=self._pa.paInt16, channels=self.ch, rate=self.rate, input=True,
                                  input_device_index=self.dev["index"], frames_per_buffer=480,
                                  stream_callback=self._cb)
        if sink is not None:
            threading.Thread(target=self._pump, daemon=True, name="audio-pump").start()

    def read(self, nbytes):
        """Legge nbytes di PCM (riempie con silenzio se non c'è audio)."""
        with self.lock:
            chunk = bytes(self.buf[:nbytes])
            del self.buf[:nbytes]
        return chunk + b"\x00" * (nbytes - len(chunk))

    def _cb(self, data, frames, info, status):
        with self.lock:
            self.buf += data
            cap = int(self.rate * self.ch * 2 * getattr(self, "max_buffer", 1.0))  # ritardo max accumulato
            if len(self.buf) > cap:
                del self.buf[:len(self.buf) - cap // 4 // (self.ch * 2) * (self.ch * 2)]
        return (None, self._pa.paContinue)

    def _pump(self):
        fb = self.ch * 2
        start, sent = time.perf_counter(), 0
        while self.running:
            time.sleep(0.01)
            due = int((time.perf_counter() - start) * self.rate) - sent
            if due <= 0:
                continue
            need = due * fb
            with self.lock:
                chunk = bytes(self.buf[:need])
                del self.buf[:need]
            chunk += b"\x00" * (need - len(chunk))
            sent += due
            try:
                self.sink.write(chunk)
            except (OSError, ValueError, AttributeError):
                pass  # ffmpeg chiuso o in riavvio

    def close(self):
        self.running = False
        try:
            if self.stream:
                self.stream.stop_stream()
                self.stream.close()
            self.p.terminate()
        except Exception:
            pass


# ================================================================ ffmpeg
_encoder_cache = {}


def find_ffmpeg():
    exe = shutil.which("ffmpeg")
    if exe:
        return exe
    here = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "ffmpeg.exe")
    if os.path.exists(here):
        return here
    base = os.path.expandvars(r"%LOCALAPPDATA%\Microsoft\WinGet\Packages")
    for root, _, files in os.walk(base):
        if "ffmpeg.exe" in files:
            return os.path.join(root, "ffmpeg.exe")
    raise RuntimeError("ffmpeg non trovato: installalo con  winget install Gyan.FFmpeg")


def pick_encoder(ff, wanted="auto"):
    if wanted != "auto":
        return wanted
    if ff not in _encoder_cache:
        _encoder_cache[ff] = "libx264"
        for enc in ("h264_nvenc", "h264_qsv", "h264_amf"):
            r = subprocess.run([ff, "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i",
                                "color=s=640x360:d=0.2", "-c:v", enc, "-f", "null", "-"],
                               capture_output=True, creationflags=NO_WINDOW)
            if r.returncode == 0:
                _encoder_cache[ff] = enc
                break
    return _encoder_cache[ff]


def capture_spec(o):
    """Ingresso ffmpeg per la sorgente scelta -> (args, prefiltro, larghezza, altezza) della sorgente.
    - screen/region: Desktop Duplication (ddagrab)
    - window: Windows Graphics Capture (gfxcapture) -> funziona anche con la finestra coperta da altre,
      con ritaglio opzionale (o['wcrop'] = [x, y, w, h] relativo all'area interna della finestra)."""
    from . import winutil
    fps = int(o["fps"])
    if o["mode"] == "window":
        hwnd = o.get("hwnd") if winutil.is_window(o.get("hwnd")) else winutil.find_window(o["window"])
        if not hwnd:
            raise RuntimeError(f"finestra non trovata: {o['window']}")
        if winutil.is_minimized(hwnd):
            raise RuntimeError("la finestra è ridotta a icona: ripristinala")
        _, _, cw, ch = winutil.client_rect(hwnd)
        src = f"gfxcapture=hwnd={hwnd}:max_framerate={fps}:capture_cursor=0"
        sw, sh = cw, ch
        if o.get("wcrop"):
            x, y, w, h = o["wcrop"]
            x, y = max(0, min(x, cw - 64)), max(0, min(y, ch - 64))
            w, h = min(w, cw - x), min(h, ch - y)
            src += f":crop_left={x}:crop_top={y}:crop_right={cw - x - w}:crop_bottom={ch - y - h}"
            sw, sh = w, h
        return ["-f", "lavfi", "-i", src], f"hwdownload,format=bgra,fps={fps},", sw, sh
    mons = winutil.monitors()
    mi = int(o.get("monitor", 0))
    mon = mons[min(mi, len(mons) - 1)]
    src = f"ddagrab=output_idx={mi}:framerate={fps}:draw_mouse=1"
    sw, sh = mon["w"], mon["h"]
    if o["mode"] == "region" and o.get("region"):
        x, y, w, h = o["region"]
        src += f":offset_x={x}:offset_y={y}:video_size={w}x{h}"
        sw, sh = w, h
    return ["-f", "lavfi", "-i", src], "hwdownload,format=bgra,", sw, sh


def out_size(sw, sh, max_h):
    """Ridimensiona (sw, sh) per stare in un riquadro 16:9 alto max_h, mantenendo le proporzioni; lati pari."""
    mh, mw = int(max_h), int(max_h) * 16 // 9
    k = min(1.0, mw / sw, mh / sh)
    return max(2, int(sw * k) // 2 * 2), max(2, int(sh * k) // 2 * 2)


def build_raw_cmd(ff, o):
    """ffmpeg che produce fotogrammi grezzi yuv420p su stdout (per WebRTC). -> (cmd, w, h)"""
    v, pre, sw, sh = capture_spec(o)
    w, h = out_size(sw, sh, o.get("max_height", 1080))
    cmd = [ff, "-hide_banner", "-loglevel", "warning", "-nostats"] + v + [
        "-vf", pre + f"scale={w}:{h}:flags=bicubic,format=yuv420p", "-f", "rawvideo", "-pix_fmt", "yuv420p", "pipe:1"]
    return cmd, w, h


def build_cmd(ff, o, enc, audio):
    fps = int(o["fps"])
    v, pre, sw, sh = capture_spec(o)
    cmd = [ff, "-hide_banner", "-loglevel", "warning", "-nostats"] + v
    if audio:
        cmd += ["-f", "s16le", "-ar", str(audio.rate), "-ac", str(audio.ch), "-i", "pipe:0"]
    w, h = out_size(sw, sh, o.get("max_height", 1080))
    vf = pre + f"scale={w}:{h}:flags=bicubic,format=yuv420p"
    br = o["bitrate"]
    cmd += ["-vf", vf, "-c:v", enc, "-b:v", br, "-maxrate", br, "-bufsize", br,
            "-g", str(fps * 2), "-bf", "0", "-profile:v", "high",
            "-bsf:v", "dump_extra=freq=keyframe"]  # SPS/PPS a ogni keyframe: la TV si aggancia sempre
    if enc == "libx264":
        cmd += ["-preset", "veryfast", "-tune", "zerolatency"]
    elif enc == "h264_nvenc":
        cmd += ["-preset", "p3", "-tune", "ll", "-rc", "cbr"]
    if audio:
        cmd += ["-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2"]
    else:
        cmd += ["-an"]
    cmd += ["-f", "mpegts", "-muxdelay", "0", "-flush_packets", "1", "pipe:1"]
    return cmd


# ================================================================ server HTTP
class Broadcaster:
    def __init__(self):
        self.clients, self.lock = set(), threading.Lock()

    def add(self):
        q = queue.Queue(maxsize=3000)
        with self.lock:
            self.clients.add(q)
        return q

    def remove(self, q):
        with self.lock:
            self.clients.discard(q)

    def feed(self, data):
        with self.lock:
            for q in list(self.clients):
                try:
                    q.put_nowait(data)
                except queue.Full:
                    self.clients.discard(q)
                    q.put(None)


def make_server(ip, bc):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def _headers(self):
            self.send_response(200)
            self.send_header("Content-Type", "video/mp2t")
            self.send_header("transferMode.dlna.org", "Streaming")
            self.send_header("contentFeatures.dlna.org", PROTO)
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Connection", "close")
            self.end_headers()

        def do_HEAD(self):
            self._headers()

        def do_GET(self):
            log.info("TV collegata (%s)", self.client_address[0])
            self._headers()
            q, sent = bc.add(), 0
            try:
                while True:
                    d = q.get()
                    if d is None:
                        break
                    self.wfile.write(d)
                    sent += len(d)
            except OSError:
                pass
            finally:
                bc.remove(q)
                log.info("TV scollegata (%s), %.1f MB inviati", self.client_address[0], sent / 1e6)

        def log_message(self, *a):
            pass

    for port in list(range(52000, 52100)) + [0]:
        try:
            srv = ThreadingHTTPServer((ip, port), Handler)
            srv.daemon_threads = True
            return srv
        except OSError:  # porta occupata o riservata (Hyper-V/WSL)
            continue
    raise RuntimeError("nessuna porta libera per il server HTTP")


# ================================================================ streamer
class Streamer:
    """Una sessione di streaming verso una o più TV: una sola cattura/codifica, più TV collegate.
    Le TV si possono aggiungere/togliere a caldo con set_targets().
    on_status(state, message) con state in idle | starting | waiting | playing | error."""

    def __init__(self, on_status):
        self.on_status = on_status
        self.state = "idle"
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._lock = threading.Lock()
        self._wanted = {}
        self._thread = None
        self._last = None

    @property
    def active(self):
        return self._thread is not None and self._thread.is_alive()

    @property
    def tvs(self):
        with self._lock:
            return list(self._wanted.values())

    def _set(self, state, msg):
        if (state, msg) == self._last:
            return
        self._last = (state, msg)
        self.state = state
        (log.error if state == "error" else log.info)(msg)
        self.on_status(state, msg)

    def start(self, tvs, opts):
        self.stop()
        self._stop.clear()
        with self._lock:
            self._wanted = {t["udn"]: t for t in tvs}
        self._thread = threading.Thread(target=self._run, args=(dict(opts),), daemon=True, name="streamer")
        self._thread.start()

    def set_targets(self, tvs):
        """Cambia le TV di destinazione senza interrompere lo stream sulle altre."""
        with self._lock:
            self._wanted = {t["udn"]: t for t in tvs}
        self._wake.set()

    def stop(self):
        if self.active:
            self._stop.set()
            self._wake.set()
            self._thread.join(10)

    def _run(self, o):
        srv = proc = audio = None
        targets = {}  # udn -> {"tv", "seen", "t0", "dead", "why"}
        final = ("idle", "Streaming fermato")
        try:
            names = ", ".join(t["name"] for t in self.tvs)
            self._set("starting", f"Avvio verso {names}…")
            bc = Broadcaster()
            srv = make_server("0.0.0.0", bc)  # tutte le schede: le TV possono stare su reti diverse
            port = srv.server_address[1]
            threading.Thread(target=srv.serve_forever, daemon=True, name="http").start()

            ff = find_ffmpeg()
            if o.get("audio"):
                try:
                    audio = LoopbackAudio()
                    log.info("Audio da: %s", audio.name)
                except Exception as e:
                    log.warning("Audio non disponibile (%s): proseguo senza", e)
            encs = [pick_encoder(ff, o.get("encoder", "auto"))]
            if encs[0] != "libx264":
                encs.append("libx264")
            errlines = collections.deque(maxlen=8)
            for enc in encs:
                cmd = build_cmd(ff, o, enc, audio)
                log.debug(" ".join(cmd))
                proc = subprocess.Popen(cmd, stdin=subprocess.PIPE if audio else subprocess.DEVNULL,
                                        stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                        bufsize=0, creationflags=NO_WINDOW)
                threading.Thread(target=self._stderr, args=(proc, errlines), daemon=True).start()
                if audio:
                    audio.start(proc.stdin)
                if self._stop.wait(1.5):
                    return
                if proc.poll() is None:
                    log.info("Encoder %s, %s fps, %s", enc, o["fps"], o["bitrate"])
                    break
                log.warning("ffmpeg con %s non è partito, provo il successivo", enc)
            if proc.poll() is not None:
                raise RuntimeError("ffmpeg non parte: " + " | ".join(errlines))

            def reader(p=proc):
                while True:
                    d = p.stdout.read(188 * 64)
                    if not d:
                        break
                    bc.feed(d)
            threading.Thread(target=reader, daemon=True, name="ts-reader").start()

            ever_played, last_why = False, ""
            while not self._stop.is_set():
                if proc.poll() is not None:
                    raise RuntimeError("ffmpeg si è fermato: " + " | ".join(errlines))
                with self._lock:
                    wanted = dict(self._wanted)

                # TV tolte dall'utente
                for u in [u for u in targets if u not in wanted]:
                    t = targets.pop(u)
                    if not t["dead"]:
                        self._tv_stop(t["tv"])
                    log.info("Tolta %s", t["tv"]["name"])
                # TV aggiunte
                for u, tv in wanted.items():
                    if u in targets:
                        continue
                    t = targets[u] = {"tv": tv, "seen": False, "t0": time.time(), "dead": False, "why": ""}
                    try:
                        ip = tv.get("local_ip") or route_ip(tv["ip"])
                        url = f"http://{ip}:{port}/stream.ts"
                        play_on_tv(tv, url)
                        log.info("Invio a %s (%s)", tv["name"], url)
                    except Exception as e:
                        t["dead"], t["why"] = True, f"{tv['name']}: {e}"
                        log.error("Impossibile avviare %s: %s", tv["name"], e)

                # stato di ogni TV
                for t in targets.values():
                    if t["dead"]:
                        continue
                    try:
                        st = tv_state(t["tv"])
                    except Exception:
                        continue
                    if st == "PLAYING" and not t["seen"]:
                        t["seen"] = ever_played = True
                        log.info("In onda su %s", t["tv"]["name"])
                    elif t["seen"] and st in ("STOPPED", "NO_MEDIA_PRESENT"):
                        t["dead"], t["why"] = True, f"{t['tv']['name']} fermata dalla TV"
                        log.info(t["why"])
                    elif not t["seen"] and time.time() - t["t0"] > 60:
                        t["dead"] = True
                        t["why"] = f"{t['tv']['name']} non ha avviato lo stream (permesso negato?)"
                        log.warning(t["why"])
                    if t["dead"]:
                        last_why = t["why"]

                alive = [t for t in targets.values() if not t["dead"]]
                if not alive:
                    if not wanted:
                        final = ("idle", "Nessuna TV selezionata: streaming fermato")
                    elif ever_played:
                        final = ("idle", last_why or "Streaming fermato")
                    else:
                        final = ("error", last_why or "Nessuna TV ha avviato lo stream")
                    return
                on = [t["tv"]["name"] for t in alive if t["seen"]]
                wait = [t["tv"]["name"] for t in alive if not t["seen"]]
                if on:
                    self._set("playing", "In onda su " + ", ".join(on)
                              + (f"  ·  in attesa: {', '.join(wait)}" if wait else ""))
                else:
                    self._set("waiting", f"In attesa di {', '.join(wait)}… (se la TV chiede il permesso, accetta)")
                self._wake.wait(2)
                self._wake.clear()
        except Exception as e:
            final = ("error", f"Errore: {e}")
        finally:
            for t in targets.values():
                if not t["dead"]:
                    self._tv_stop(t["tv"])
            if audio:
                audio.close()
            if proc and proc.poll() is None:
                proc.kill()
            if srv:
                srv.shutdown()
                srv.server_close()
            self._last = None
            self._set(*final)

    @staticmethod
    def _tv_stop(tv):
        try:
            soap(tv, "Stop", timeout=2)
        except Exception:
            pass

    @staticmethod
    def _stderr(proc, sink):
        for line in iter(proc.stderr.readline, b""):
            t = line.decode("utf-8", "ignore").strip()
            if t and "Guessed Channel Layout" not in t:
                sink.append(t)
                log.debug("ffmpeg: %s", t)
