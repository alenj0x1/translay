"""Access: who can see and do what.

  · Owner: from this same computer, gets in without signing in; from another computer, with
    the owner's password (Settings → Access).
  · Each library has its visibility (libraries.json → "access"; Main's is in its vault.json):
        private      only the owner
        password     anyone with the link and the library's password
        public       anyone with the link
    and what whoever gets in can do: "view" (watch, search, export) or "import"
    (also add videos and send them to the queue).
  · API keys (Authorization: Bearer vt_…): for all libraries or one,
    "read" or "write".

Passwords and keys are stored hashed (scrypt / sha256), never in the clear.
Sessions are a cookie with a random token (30 days).

"This computer" = the connection comes from 127.0.0.1 without proxy headers: a tunnel
(Cloudflare, ngrok) runs on the computer but adds X-Forwarded-For and the like,
so whatever arrives through it counts as remote.

Other sites: the owner's browser sends its cookies (and, from this computer, they aren't
even needed) to any page that requests something from localhost:8765. That's why the
WebSocket and every request that changes something require the Origin header to be the
app itself (same_origin); scripts with an API key don't need it.
"""

import hashlib
import hmac
import secrets
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit

from . import i18n, jsonio, values

SESSION_DAYS = 30
_PROXY_HEADERS = ("x-forwarded-for", "x-real-ip", "forwarded", "cf-connecting-ip", "x-forwarded-host")
MODES = ("private", "password", "public")
PERMS = ("view", "import")


def hash_pw(pw: str, salt: str | None = None) -> dict:
    salt = salt or secrets.token_hex(16)
    h = hashlib.scrypt(pw.encode(), salt=bytes.fromhex(salt), n=2 ** 14, r=8, p=1, dklen=32).hex()
    return {"salt": salt, "hash": h}


def check_pw(pw: str, rec: dict | None) -> bool:
    if not rec or not pw:
        return False
    return hmac.compare_digest(hash_pw(pw, rec["salt"])["hash"], rec["hash"])


def _sha(t: str) -> str:
    return hashlib.sha256(t.encode()).hexdigest()


def same_origin(headers: dict, allowed: tuple = ()) -> bool:
    """Does the request come from the app itself? No Origin = not a browser (curl, scripts).
    It passes if the Origin matches the Host (or a proxy's X-Forwarded-Host) or is in
    `allowed` (--allow-origin). "null" (isolated iframes, local files) never passes."""
    origin = headers.get("origin")
    if origin is None:
        return True
    origin = origin.strip().rstrip("/").lower()
    if origin in allowed:
        return True
    netloc = urlsplit(origin).netloc
    hosts = {headers.get("host", "").lower(), headers.get("x-forwarded-host", "").split(",")[0].strip().lower()}
    return bool(netloc) and netloc in hosts


def _loopback_host(host: str) -> bool:
    """Is the Host this same computer? (localhost, 127.0.0.1, [::1], *.localhost or its name).
    A page on another domain whose DNS points to 127.0.0.1 (DNS rebinding) brings its own Host."""
    import socket

    name = host.strip().lower()
    name = name[1:name.index("]")] if name.startswith("[") and "]" in name else name.rsplit(":", 1)[0] if name.count(":") == 1 else name
    return (name in ("localhost", "127.0.0.1", "::1") or name.endswith(".localhost")
            or name == socket.gethostname().lower())


def is_local(req) -> bool:
    return (req.peer in ("127.0.0.1", "::1", "::ffff:127.0.0.1") and not any(h in req.headers for h in _PROXY_HEADERS)
            and _loopback_host(req.headers.get("host", "")))


class Access:
    """What a connection can do: owner (everything) or per-library permissions."""

    def __init__(self, owner: bool = False, perms: dict | None = None, key: dict | None = None, local: bool = False):
        self.owner = owner
        self.perms = perms or {}  # library → "view" | "import" (| "write" for keys)
        self.key = key
        self.local = local

    def perm(self, vault_id: str) -> str | None:
        if self.owner:
            return "owner"
        return self.perms.get(vault_id)

    def can_view(self, vault_id: str) -> bool:
        return self.perm(vault_id) is not None

    def can_import(self, vault_id: str) -> bool:
        return self.perm(vault_id) in ("owner", "import", "write")

    @property
    def any(self) -> bool:
        return self.owner or bool(self.perms)

    def public(self) -> dict:
        return {"owner": self.owner, "perms": self.perms, "local": self.local}


class Auth:
    def __init__(self, path: Path, vaults):
        self.path, self.vaults = path, vaults
        self._lock = threading.Lock()
        self.data = {"owner": None, "sessions": {}, "keys": []}
        self.broken = False  # it was damaged: everything got closed (vt/session.py tells the owner)
        saved, how = self._load(path)
        if how == "broken":
            # fails closed: no owner password, no sessions, keys or network access. From another computer nobody
            # gets in as owner until the password is set again on this computer (vt/jsonio.py)
            self.broken = True
            jsonio.note(path, "broken", jsonio.aside.get(str(path)), kind="auth",
                        detail="no owner password, sessions, API keys or network access")
        self.data.update(saved or {})
        for k in self.data["keys"]:
            k["perm"] = values.of(values.PERMS, k.get("perm"))
        now = time.time()
        self.data["sessions"] = {k: s for k, s in self.data["sessions"].items() if s.get("exp", 0) > now}

    @staticmethod
    def _load(path: Path) -> tuple[dict | None, str]:
        """No .bak backup: an earlier version could bring back a revoked key, a changed password or network
        access that was already turned off. If another program is holding it, it retries and, if it stays that way,
        the app doesn't start: starting without it and saving over it would erase the password."""
        def ok(d):
            owner = d.get("owner") if isinstance(d, dict) else None
            return (isinstance(d, dict) and isinstance(d.get("sessions", {}), dict) and isinstance(d.get("keys", []), list)
                    and all(isinstance(k, dict) and isinstance(k.get("hash"), str) for k in d.get("keys", []))
                    and (owner is None or isinstance(owner, dict) and isinstance(owner.get("salt"), str)
                         and isinstance(owner.get("hash"), str)))
        return jsonio.load_or_fail(path, None, check=ok, report=False, use_bak=False, wait=5.0)

    def _save(self):
        with self._lock:
            jsonio.write_json(self.path, self.data, backup=False)

    # ------------------------------------------------------------ owner
    @property
    def owner_set(self) -> bool:
        return bool(self.data.get("owner"))

    def set_owner_password(self, pw: str):
        """Changing the password closes the owner sessions open on other computers."""
        self.data["owner"] = hash_pw(pw) if pw else None
        self.data["sessions"] = {k: s for k, s in self.data["sessions"].items() if not s.get("owner")}
        self._save()

    # ----------------------------------------------------------- sessions
    def verify(self, password: str, vault_id: str = ""):
        """Is the password valid? False, or what it grants: None (owner) or the library's permission.
        It only computes the hash (slow): it can be called from another thread."""
        if vault_id:
            v = self.vaults.get(vault_id)
            acc = (v.meta.get("access") or {}) if v else {}
            if not v or acc.get("mode") != "password" or not check_pw(password, acc.get("pw")):
                return False
            return {"vault": vault_id, "pv": acc.get("pv", 0)}
        return None if check_pw(password, self.data.get("owner")) else False

    def login(self, password: str, vault_id: str = "", token: str = "", grant=False) -> str | None:
        """Owner password (no library) or a library's. Returns the session token.
        grant: the result of verify() if it was already checked."""
        if grant is False:
            grant = self.verify(password, vault_id)
            if grant is False:
                return None
        # always a new token (the permissions the session already had move to it): a token
        # planted before signing in doesn't work to slip into someone else's session
        old = self.data["sessions"].pop(_sha(token), None) if token else None
        token = secrets.token_urlsafe(32)
        s = {"owner": bool(old and old.get("owner")), "grants": list((old or {}).get("grants", [])), "exp": 0}
        self.data["sessions"][_sha(token)] = s
        if grant:
            s["grants"] = [g for g in s["grants"] if g["vault"] != vault_id] + [grant]
        else:
            s["owner"] = True
        s["exp"] = time.time() + SESSION_DAYS * 86400
        self._save()
        return token

    def logout(self, token: str):
        if self.data["sessions"].pop(_sha(token or ""), None) is not None:
            self._save()

    # ---------------------------------------------------------- API keys
    def create_key(self, name: str, scope: str, perm: str) -> tuple[dict, str]:
        token = "vt_" + secrets.token_urlsafe(30)
        k = {"id": secrets.token_hex(4), "name": name.strip()[:60] or i18n.t("Key"), "hash": _sha(token),
             "hint": token[:7] + "…" + token[-4:], "scope": scope if scope == "all" or self.vaults.get(scope) else "all",
             "perm": perm if perm in ("read", "write") else "read", "created": time.time(), "used": 0}
        self.data["keys"].append(k)
        self._save()
        return k, token

    def revoke_key(self, kid: str):
        self.data["keys"] = [k for k in self.data["keys"] if k["id"] != kid]
        self._save()

    def keys_public(self) -> list[dict]:
        return [{k: v for k, v in key.items() if k != "hash"} for key in self.data["keys"]]

    # ------------------------------------------------------------- permissions
    def access(self, req) -> Access:
        local = is_local(req)
        bearer = req.headers.get("authorization", "")
        if bearer.lower().startswith("bearer "):
            h = _sha(bearer[7:].strip())
            key = next((k for k in self.data["keys"] if hmac.compare_digest(k["hash"], h)), None)
            if not key:
                return Access(local=local)
            if time.time() - key.get("used", 0) > 60:
                key["used"] = time.time()
                # in another thread: access() runs on the asyncio loop and saving waits for the disk (fsync)
                threading.Thread(target=self._save, daemon=True, name="auth-used").start()
            ids = [v.id for v in self.vaults.all()] if key["scope"] == "all" else [key["scope"]]
            perm = "write" if key["perm"] == "write" else "view"
            return Access(perms={i: perm for i in ids if self.vaults.get(i)}, key=key, local=local)
        if local:
            return Access(owner=True, local=True)
        s = self.data["sessions"].get(_sha(req.cookies.get("vt_s", "")))
        if s and s.get("exp", 0) < time.time():
            s = None
        if s and s.get("owner") and self.owner_set:
            return Access(owner=True)
        perms = {}
        for v in self.vaults.all():
            acc = v.meta.get("access") or {}
            mode, perm = acc.get("mode", "private"), acc.get("perm", "view")
            if perm not in PERMS:
                continue
            if mode == "public":
                perms[v.id] = perm
            elif mode == "password" and s and any(g["vault"] == v.id and g.get("pv", 0) == acc.get("pv", 0)
                                                for g in s.get("grants", [])):
                perms[v.id] = perm
        return Access(perms=perms)

    def set_vault_access(self, vault_id: str, mode: str, perm: str, password: str = ""):
        v = self.vaults.get(vault_id)
        if v is None or mode not in MODES or perm not in PERMS:
            raise ValueError(i18n.t("invalid access"))
        acc = dict(v.meta.get("access") or {})
        if mode == "password":
            if password:
                acc["pw"] = hash_pw(password)
                acc["pv"] = acc.get("pv", 0) + 1  # new password: whoever got in with the old one no longer gets in
            elif not acc.get("pw"):
                raise ValueError(i18n.t("the library password is missing"))
            elif acc.get("mode") != "password":
                acc["pv"] = acc.get("pv", 0) + 1  # asks for the password again: earlier sessions don't come back to life
        acc.update(mode=mode, perm=perm)
        v.meta["access"] = acc
        if v.main:
            v.save_meta()
        else:
            self.vaults._save()  # on this computer, not in the folder

    @staticmethod
    def vault_access_public(v) -> dict:
        acc = v.meta.get("access") or {}
        return {"mode": acc.get("mode", "private"), "perm": acc.get("perm", "view"), "has_pw": bool(acc.get("pw"))}
