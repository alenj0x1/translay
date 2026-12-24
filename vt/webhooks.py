"""Webhooks: HTTP notices (POST JSON) to other apps when something happens (vt/events.py).

data/webhooks.json:  [{id, name, url, events: [...] (empty = all), vault: "all"|id,
                       secret, active, created, names: "en"}]
Those without `names` are from before 1.20: they keep receiving the names and values of that time, in Spanish.

Each delivery:
  POST <url>
  Content-Type: application/json
  X-VT-Event: video.processed
  X-VT-Delivery: <delivery id>
  X-VT-Signature: sha256=<HMAC-SHA256 of the body with the webhook's secret>
  {"event": "...", "time": 1730000000.0, "vault": "science", "data": {...}}

If it fails (no 2xx response) it is retried after 10 s, 1 min and 5 min. The latest
deliveries stay in memory to see them in Settings → Webhooks.
"""

import hashlib
import hmac
import json
import queue
import secrets
import threading
import time
import urllib.request
from collections import deque
from pathlib import Path

from . import events, i18n, jsonio, values

RETRIES = (10, 60, 300)
TIMEOUT_S = 8


def _old(data: dict) -> dict:
    """An event's data with the words from before 1.20 (vt/values.py)."""
    out = {k: values.old(v) if k in ("access", "kind") else v for k, v in data.items()}
    if isinstance(out.get("counts"), dict):  # videos by state
        out["counts"] = {values.old(k): n for k, n in out["counts"].items()}
    return out


class Webhooks:
    def __init__(self, path: Path, notify=lambda m: None):
        self.path, self.notify = path, notify
        self._lock = threading.Lock()
        # without a .bak backup: an earlier version could revive a removed webhook (and send it the events)
        # held by another program: the app doesn't start (Unreadable) instead of saving the empty list over it
        self.hooks: list[dict] = jsonio.load_or_fail(path, [], use_bak=False,
                                             check=lambda d: isinstance(d, list) and all(isinstance(h, dict) for h in d))[0]
        new = {old: name for name, old in events.OLD_NAMES.items()}
        for h in self.hooks:  # the chosen events, with today's names; which names they are sent with is told by `names`
            h["events"] = [new.get(e, e) for e in h.get("events") or []]
        self.log: deque = deque(maxlen=60)
        self._q: queue.Queue = queue.Queue()
        self._pending: dict = {}  # (webhook, event) coalesced → most recent data
        threading.Thread(target=self._sender, daemon=True).start()
        threading.Thread(target=self._flusher, daemon=True).start()
        events.subscribe(self.on_event)

    def _save(self):
        with self._lock:
            jsonio.write_json(self.path, self.hooks, backup=False)

    # ----------------------------------------------------------------- manage
    def public(self) -> dict:
        return {"type": "webhooks", "hooks": self.hooks, "log": list(self.log)[::-1],
                "catalog": events.catalog()}

    def upsert(self, h: dict) -> dict:
        url = str(h.get("url", "")).strip()
        if not url.startswith(("http://", "https://")):
            raise ValueError(i18n.t("the URL must start with http:// or https://"))
        evs = [e for e in h.get("events", []) if e in events.CATALOG]
        cur = next((x for x in self.hooks if x["id"] == h.get("id")), None)
        if cur is None:
            cur = {"id": secrets.token_hex(4), "secret": "whsec_" + secrets.token_urlsafe(24), "created": time.time(),
                   "names": "en"}
            self.hooks.append(cur)
        cur.update(name=str(h.get("name", "")).strip()[:60] or url[:60], url=url, events=evs,
                   vault=str(h.get("vault") or "all"), active=bool(h.get("active", True)))
        if h.get("names") == "en":  # one from before that moves to today's names
            cur["names"] = "en"
        self._save()
        return cur

    def remove(self, hid: str):
        self.hooks = [x for x in self.hooks if x["id"] != hid]
        self._save()

    def test(self, hid: str):
        h = next((x for x in self.hooks if x["id"] == hid), None)
        if h:
            self._q.put((h, "test", None, {"message": i18n.t("Translay test webhook")}, 0))

    # ------------------------------------------------------------- delivery
    def _wants(self, h, name, vault) -> bool:
        if not h.get("active", True):
            return False
        if h.get("events") and name not in h["events"]:
            return False
        return h.get("vault", "all") == "all" or vault in (None, h["vault"])

    def on_event(self, name: str, vault, data: dict):
        for h in self.hooks:
            if not self._wants(h, name, vault):
                continue
            if name in events.COALESCE:
                self._pending[(h["id"], name)] = (h, vault, data)
            else:
                self._q.put((h, name, vault, data, 0))

    def _flusher(self):
        while True:
            time.sleep(events.COALESCE_S)
            items, self._pending = self._pending, {}
            for (_, name), (h, vault, data) in items.items():
                self._q.put((h, name, vault, data, 0))

    def _sender(self):
        while True:
            h, name, vault, data, attempt = self._q.get()
            if attempt and not any(x["id"] == h["id"] for x in self.hooks):
                continue  # deleted while waiting for the retry
            sent, payload = name, data
            if h.get("names") != "en":  # created before 1.20: the names and words it was born with
                sent = events.OLD_NAMES.get(name, name)
                payload = {"mensaje": data["message"]} if name == "test" else _old(data)  # language-guard: ok
            body = json.dumps({"event": sent, "time": time.time(), "vault": vault, "data": payload},
                              ensure_ascii=False).encode()
            did = secrets.token_hex(6)
            sig = hmac.new(h["secret"].encode(), body, hashlib.sha256).hexdigest()
            req = urllib.request.Request(h["url"], data=body, method="POST", headers={
                "Content-Type": "application/json", "User-Agent": "video-translator-webhooks/1",
                "X-VT-Event": sent, "X-VT-Delivery": did, "X-VT-Signature": f"sha256={sig}"})
            status, err = 0, ""
            try:
                with urllib.request.urlopen(req, timeout=TIMEOUT_S) as r:
                    status = r.status
            except urllib.error.HTTPError as e:
                status, err = e.code, str(e.reason)
            except Exception as e:
                err = str(e)[:160]
            ok = 200 <= status < 300
            self.log.append({"id": did, "hook": h["id"], "event": sent, "time": time.time(), "status": status,
                             "ok": ok, "error": err, "attempt": attempt + 1})
            if not ok and attempt < len(RETRIES):
                delay = RETRIES[attempt]
                threading.Timer(delay, self._q.put, ((h, name, vault, data, attempt + 1),)).start()
            self.notify({"type": "webhooks_log", "log": list(self.log)[::-1]})
