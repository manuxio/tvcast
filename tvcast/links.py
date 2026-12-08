"""Legge i link di una pagina web (Chrome, Edge, Firefox…) tramite UI Automation di Windows,
senza estensioni e senza scrollare, e li può attivare in background.

Tutte le chiamate COM avvengono in un thread dedicato (gli oggetti UIA non vanno passati tra thread).
"""
import logging
import queue
import threading
import time

log = logging.getLogger("tvcast")

UIA_ControlTypePropertyId = 30003
UIA_NamePropertyId = 30005
UIA_ValueValuePropertyId = 30045
UIA_HyperlinkControlTypeId = 50005
UIA_DocumentControlTypeId = 50030
UIA_InvokePatternId = 10000
UIA_LegacyIAccessiblePatternId = 10018
TreeScope_Descendants = 4


class LinkReader:
    def __init__(self):
        self._q = queue.Queue()
        self._elements = []
        threading.Thread(target=self._worker, daemon=True, name="uia").start()

    # ------------------------------------------------------------ thread COM
    def _worker(self):
        import comtypes
        import comtypes.client
        comtypes.CoInitialize()
        comtypes.client.GetModule("UIAutomationCore.dll")
        from comtypes.gen import UIAutomationClient as U
        self._U = U
        self._uia = comtypes.client.CreateObject(U.CUIAutomation, interface=U.IUIAutomation)
        while True:
            fn, args, box, done = self._q.get()
            try:
                box.append(("ok", fn(*args)))
            except Exception as e:
                box.append(("err", e))
            done.set()

    def _call(self, fn, *args, timeout=20):
        box, done = [], threading.Event()
        self._q.put((fn, args, box, done))
        if not done.wait(timeout):
            raise RuntimeError("la pagina non risponde (troppo grande?)")
        kind, val = box[0]
        if kind == "err":
            raise val
        return val

    # ------------------------------------------------------------ API
    def list_links(self, hwnd):
        """[{'i': indice, 'text': testo, 'url': indirizzo}] in ordine di pagina, senza duplicati."""
        return self._call(self._list, hwnd)

    def open(self, i):
        """Attiva il link i dell'ultimo elenco. Ritorna l'URL se non è stato possibile attivarlo
        (così il chiamante può aprirlo digitandolo nella barra degli indirizzi)."""
        return self._call(self._open, int(i))

    # ------------------------------------------------------------ implementazione (thread COM)
    def _list(self, hwnd):
        U, uia = self._U, self._uia
        root = uia.ElementFromHandle(hwnd)
        doc_cond = uia.CreatePropertyCondition(UIA_ControlTypePropertyId, UIA_DocumentControlTypeId)
        link_cond = uia.CreatePropertyCondition(UIA_ControlTypePropertyId, UIA_HyperlinkControlTypeId)
        cache = uia.CreateCacheRequest()
        cache.AddProperty(UIA_NamePropertyId)
        cache.AddProperty(UIA_ValueValuePropertyId)
        arr = None
        t0 = time.time()
        for attempt in range(4):  # il browser attiva l'accessibilità alla prima richiesta: può servire un attimo
            doc = root.FindFirst(TreeScope_Descendants, doc_cond) or root
            arr = doc.FindAllBuildCache(TreeScope_Descendants, link_cond, cache)
            if arr is not None and arr.Length:
                break
            time.sleep(0.7)
        out, seen, self._elements = [], set(), []
        n = arr.Length if arr is not None else 0
        for k in range(n):
            e = arr.GetElement(k)
            text = (e.CachedName or "").strip()
            try:
                url = e.GetCachedPropertyValue(UIA_ValueValuePropertyId) or ""
            except Exception:
                url = ""
            url = str(url).strip()
            if not text and not url:
                continue
            if not text:
                text = url.split("?")[0].rstrip("/").rsplit("/", 1)[-1] or url
            key = (text, url)
            if key in seen:
                continue
            seen.add(key)
            self._elements.append((e, url))
            out.append({"i": len(self._elements) - 1, "text": " ".join(text.split())[:160], "url": url})
        log.info("Letti %d link dalla pagina in %.1f s", len(out), time.time() - t0)
        return out

    def _open(self, i):
        U = self._U
        if not 0 <= i < len(self._elements):
            raise RuntimeError("elenco dei link scaduto: aggiornalo")
        e, url = self._elements[i]
        try:
            e.GetCurrentPatternAs(UIA_InvokePatternId, U.IUIAutomationInvokePattern._iid_) \
             .QueryInterface(U.IUIAutomationInvokePattern).Invoke()
            return None
        except Exception:
            pass
        try:
            e.GetCurrentPattern(UIA_LegacyIAccessiblePatternId) \
             .QueryInterface(U.IUIAutomationLegacyIAccessiblePattern).DoDefaultAction()
            return None
        except Exception:
            pass
        if url:
            return url
        raise RuntimeError("impossibile aprire questo link")
