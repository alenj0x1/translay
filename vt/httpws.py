"""Static HTTP server + WebSocket (RFC 6455) on asyncio, without dependencies.

Intentionally small scope: GET/HEAD of files (with Range so the
video can seek), WebSocket routes with text/binary messages, HTTP routes
of an API (JSON) and a guard that decides who may request each route (vt/auth.py).
"""

import asyncio
import base64
import hashlib
import re
import struct
from pathlib import Path
from urllib.parse import unquote, urlsplit

import numpy as np

from . import jsonio

_GUID = b"258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
_REASONS = {200: "OK", 201: "Created", 204: "No Content", 400: "Bad Request", 401: "Unauthorized",
            403: "Forbidden", 404: "Not Found", 405: "Method Not Allowed", 409: "Conflict", 429: "Too Many Requests"}
_MAX_MSG = 16 * 1024 * 1024
_MIME = {
    ".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8", ".json": "application/json",
    ".svg": "image/svg+xml", ".png": "image/png", ".ico": "image/x-icon",
    ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp", ".m4a": "audio/mp4",
    ".mp4": "video/mp4", ".webm": "video/webm", ".mkv": "video/x-matroska",
    ".mov": "video/quicktime", ".mp3": "audio/mpeg", ".wav": "audio/wav", ".woff2": "font/woff2",
}


# the page requests its styles and scripts with ?v=<fingerprint>: a proxy that caches the .js/.css (e.g. an
# Nginx Proxy Manager with «Cache Assets»), even though the app says no-store, still serves the new ones on update
_ASSET = re.compile(r'((?:src|href)=")((?:js|css)/[^"?#]+\.(?:js|css)|i18n\.js)(")')


def ui_version(root: Path, extra: str = "") -> str:
    """Interface fingerprint: changes if any of its files (or `extra`, e.g. the language) changes."""
    h = hashlib.sha1(extra.encode())
    for p in sorted(Path(root).rglob("*")):
        if p.suffix in (".js", ".css", ".json", ".html") and p.is_file():
            st = p.stat()
            h.update(f"{p.relative_to(root)}:{st.st_mtime_ns}:{st.st_size}".encode())
    return h.hexdigest()[:10]


def versioned_page(html: str, v: str) -> str:
    """index.html with ?v=<v> on each css/…, js/… and i18n.js."""
    return _ASSET.sub(lambda m: f"{m[1]}{m[2]}?v={v}{m[3]}", html)


class WebSocket:
    def __init__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
        self.reader = reader
        self.writer = writer
        self.closed = False
        self._lock = asyncio.Lock()

    async def recv(self) -> str | bytes | None:
        """Next complete message, or None if the connection was closed."""
        op_msg, parts = 0, []
        try:
            while True:
                b0, b1 = await self.reader.readexactly(2)
                fin, op, masked, n = b0 & 0x80, b0 & 0x0F, b1 & 0x80, b1 & 0x7F
                if n == 126:
                    n = struct.unpack("!H", await self.reader.readexactly(2))[0]
                elif n == 127:
                    n = struct.unpack("!Q", await self.reader.readexactly(8))[0]
                control = op >= 0x8
                # client frames come masked; control ones are short and whole;
                # a continuation without a started message (or a message inside another) is an error
                if not masked or (control and (n > 125 or not fin)) or (op == 0x0 and not op_msg) \
                        or (op in (0x1, 0x2) and op_msg):
                    await self.close(1002)
                    return None
                if n > _MAX_MSG or (not control and sum(map(len, parts)) + n > _MAX_MSG):
                    await self.close(1009)
                    return None
                mask = await self.reader.readexactly(4)
                data = await self.reader.readexactly(n)
                if n:
                    m = np.resize(np.frombuffer(mask, np.uint8), n)
                    data = (np.frombuffer(data, np.uint8) ^ m).tobytes()
                if op == 0x8:
                    await self.close()
                    return None
                if op == 0x9:
                    await self._frame(0xA, data)
                    continue
                if op == 0xA:
                    continue
                if op in (0x1, 0x2):
                    op_msg, parts = op, [data]
                elif op == 0x0:
                    parts.append(data)
                else:  # unknown operation code
                    await self.close(1002)
                    return None
                if fin:
                    payload = b"".join(parts)
                    return payload.decode("utf-8") if op_msg == 0x1 else payload
        except (asyncio.IncompleteReadError, ConnectionError):
            self.closed = True
            return None

    async def send_json(self, obj):
        await self._frame(0x1, jsonio.encode(obj).encode("utf-8"))

    async def close(self, code: int = 1000):
        if not self.closed:
            try:
                await self._frame(0x8, struct.pack("!H", code))
            except ConnectionError:
                pass
            self.closed = True

    async def _frame(self, op: int, data: bytes):
        if self.closed:
            return
        n = len(data)
        if n < 126:
            hdr = struct.pack("!BB", 0x80 | op, n)
        elif n < 65536:
            hdr = struct.pack("!BBH", 0x80 | op, 126, n)
        else:
            hdr = struct.pack("!BBQ", 0x80 | op, 127, n)
        async with self._lock:
            try:
                self.writer.write(hdr + data)
                await self.writer.drain()
            except ConnectionError:
                self.closed = True


class Request:
    """HTTP request for the API routes and the guard."""

    vault, owner = None, False  # set by the guard on an upload

    def __init__(self, method, path, query, headers, peer, body=b""):
        self.method, self.path, self.query, self.headers, self.peer, self.body = method, path, query, headers, peer, body

    def json(self):
        try:
            return jsonio.parse(self.body or b"{}")
        except ValueError:
            return None

    @property
    def cookies(self) -> dict:
        out = {}
        for part in self.headers.get("cookie", "").split(";"):
            k, _, v = part.strip().partition("=")
            if k:
                out[k] = v
        return out


class AppServer:
    def __init__(self, routes: dict[str, Path], ws_routes: dict, put_routes: dict | None = None,
                 get_routes: dict | None = None, http_routes: dict | None = None, guard=None,
                 origin_ok=None, app_files=(), page_extra=None):
        """routes: URL prefix → folder. ws_routes: path → async fn(ws).
        get_routes: prefix → async fn(rest_of_path) → file to serve (or None: 404).
        put_routes: prefix → async fn(rest_of_path, request, body) → (code, text);
        `body` is an async iterator of chunks (the file doesn't go through memory whole).
        http_routes: prefix → async fn(Request) → (code, body: dict|str|bytes, headers) (any method).
        guard: fn(Request) → None (passes) or (code, text): consulted before files and uploads. On an upload
        it leaves in the request the library it authorized (vault) and whether it is the owner (owner).
        origin_ok: fn(headers) → bool: whether the request comes from the app itself (vt/auth.py same_origin).
        app_files: folders outside the interface whose content also belongs to the app (the generated language
        catalogues, vt/i18n.py): served with their type, not as a download.
        page_extra: fn() → text that also changes the page fingerprint (the language: i18n.js depends on it).
        It is required for WebSocket and for everything that isn't GET/HEAD, except with an API key."""
        self.routes = sorted(routes.items(), key=lambda kv: -len(kv[0]))
        self._app_root = routes["/"].resolve() if "/" in routes else None  # the interface: the only thing that is a page
        self._app_files = tuple(Path(x).resolve() for x in app_files)
        self.ws_routes = ws_routes
        self.put_routes = put_routes or {}
        self.get_routes = get_routes or {}
        self.http_routes = http_routes or {}
        self.guard = guard
        self.origin_ok = origin_ok or (lambda h: True)
        self.page_extra = page_extra or (lambda: "")

    async def serve(self, host: str, port: int):
        server = await asyncio.start_server(self._handle, host, port)
        async with server:
            await server.serve_forever()

    async def listen(self, host: str, port: int):
        """One more address (e.g. the local network one); returns the server so it can be closed."""
        return await asyncio.start_server(self._handle, host, port)

    async def _read_head(self, reader):
        """Request line and headers: at most 100 headers (and 15 s, see _handle)."""
        line = await reader.readline()
        if not line:
            return None, None
        headers = {}
        for _ in range(100):
            h = await reader.readline()
            if h in (b"\r\n", b"\n", b""):
                return line, headers
            k, _, v = h.decode("latin-1").partition(":")
            headers[k.strip().lower()] = v.strip()
        raise ValueError("too many headers")

    async def _handle(self, reader, writer):
        try:
            try:  # a connection that never finishes sending its headers is closed (slowloris)
                line, headers = await asyncio.wait_for(self._read_head(reader), 15)
            except asyncio.TimeoutError:
                return
            if not line:
                return
            method, target, _ = line.decode("latin-1").split(" ", 2)
            parts = urlsplit(target)
            path = unquote(parts.path)
            from urllib.parse import parse_qs
            query = {k: v[0] for k, v in parse_qs(parts.query).items()}
            peer = (writer.get_extra_info("peername") or ("",))[0]
            req = Request(method, path, query, headers, peer)

            # another site open in the browser can't use the app (CSRF / cross-origin WebSocket)
            writes = method not in ("GET", "HEAD") and not headers.get("authorization")
            is_ws = path in self.ws_routes and headers.get("upgrade", "").lower() == "websocket"
            if (is_ws or writes) and not self.origin_ok(headers):
                return await self._simple(writer, 403, "Origin not allowed")
            if is_ws:
                key = headers.get("sec-websocket-key", "").encode()
                accept = base64.b64encode(hashlib.sha1(key + _GUID).digest()).decode()
                writer.write(("HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\n"
                              f"Connection: Upgrade\r\nSec-WebSocket-Accept: {accept}\r\n\r\n").encode())
                await writer.drain()
                ws = WebSocket(reader, writer)
                ws.request = req  # who connects (for permissions)
                await self.ws_routes[path](ws)
                return
            api = next((p for p in self.http_routes if path.startswith(p)), None)
            if api:
                length = int(headers.get("content-length", "0") or 0)
                if length > 2 << 20:
                    return await self._simple(writer, 413, "Payload Too Large")
                req.body = await reader.readexactly(length) if length else b""
                code, body, extra = await self.http_routes[api](req)
                return await self._respond(writer, code, body, extra)
            if self.guard:
                denied = self.guard(req)
                if denied:
                    return await self._simple(writer, *denied)
            if method == "PUT":
                for prefix, fn in self.put_routes.items():
                    if path.startswith(prefix):
                        length = int(headers.get("content-length", "0"))

                        async def body(left=length):
                            while left > 0:
                                chunk = await reader.read(min(1 << 20, left))
                                if not chunk:
                                    raise ConnectionError("upload interrupted")
                                left -= len(chunk)
                                yield chunk

                        code, text = await fn(path[len(prefix):], req, body())
                        return await self._simple(writer, code, text)
                return await self._simple(writer, 404, "Not Found")
            if method not in ("GET", "HEAD"):
                return await self._simple(writer, 405, "Method Not Allowed")
            await self._static(writer, method, path, headers.get("range"), parts.query)
        except (ConnectionError, ValueError, asyncio.IncompleteReadError):
            pass
        finally:
            try:
                writer.close()
            except Exception:
                pass

    def _resolve(self, path: str) -> Path | None:
        for prefix, root in self.routes:
            if path == prefix.rstrip("/") or path.startswith(prefix):
                rel = path[len(prefix):].lstrip("/") or "index.html"
                f = jsonio.inside(root, rel)
                return f if f and f.is_file() else None
        return None

    async def _static(self, writer, method, path, rng, query=""):
        prefix = next((p for p in self.get_routes if path.startswith(p)), None)
        f = await self.get_routes[prefix](path[len(prefix):]) if prefix else self._resolve(path)
        if f is None:
            return await self._simple(writer, 404, "Not Found")
        if self._app_root is not None and f.resolve() in (self._app_root / "index.html", self._app_root / "live.html"):
            # the page (and the live subtitles one): with the fingerprint on each style and script (see _ASSET)
            html = versioned_page(f.read_text(encoding="utf-8"), ui_version(self._app_root, self.page_extra()))
            return await self._respond(writer, 200, html, {"Content-Type": "text/html; charset=utf-8",
                                                           "X-Content-Type-Options": "nosniff"})
        size = f.stat().st_size
        start, end, status = 0, size - 1, "200 OK"
        if rng and rng.startswith("bytes="):
            a, _, b = rng[6:].split(",")[0].partition("-")
            if a:
                start, end = int(a), int(b) if b else size - 1
            else:
                start = max(0, size - int(b))
            end = min(end, size - 1)
            if start > end:
                return await self._simple(writer, 416, "Range Not Satisfiable")
            status = "206 Partial Content"
        length = end - start + 1
        ctype = _MIME.get(f.suffix.lower(), "application/octet-stream")
        real = f.resolve()
        app = (self._app_root is not None and real.is_relative_to(self._app_root)) or \
            any(real.is_relative_to(x) for x in self._app_files)
        if not app and not ctype.startswith(("video/", "audio/", "image/png", "image/jpeg", "image/webp")):
            ctype = "application/octet-stream"  # user files: never interpreted as a page
        head = [f"HTTP/1.1 {status}", f"Content-Type: {ctype}", "X-Content-Type-Options: nosniff",
                f"Content-Length: {length}", "Accept-Ranges: bytes",
                # thumbnails: cached (they aren't requested again when lists are redrawn); the rest changes
                "Cache-Control: max-age=3600" if f.suffix.lower() in (".jpg", ".jpeg", ".png", ".webp")
                else "Cache-Control: no-store",
                "Connection: close"]
        if status.startswith("206"):
            head.append(f"Content-Range: bytes {start}-{end}/{size}")
        # ?dl=<name>: downloaded with that name instead of opening
        from urllib.parse import parse_qs, quote

        dl = parse_qs(query).get("dl", [""])[0]
        if dl:
            dl = "".join(c for c in dl if c >= " " and c != "\x7f")  # no line breaks in the header
            ascii_name = dl.encode("ascii", "replace").decode().replace("?", "_").replace('"', "").replace("\\", "_")
            head.append(f'Content-Disposition: attachment; filename="{ascii_name}"; '
                        f"filename*=UTF-8''{quote(dl)}")
        writer.write(("\r\n".join(head) + "\r\n\r\n").encode())
        if method == "GET":
            with f.open("rb") as fh:
                fh.seek(start)
                left = length
                while left > 0:
                    chunk = fh.read(min(256 * 1024, left))
                    if not chunk:
                        break
                    writer.write(chunk)
                    await writer.drain()
                    left -= len(chunk)
        await writer.drain()

    async def _respond(self, writer, code, body, extra=None):
        ctype = "text/plain; charset=utf-8"
        if isinstance(body, (dict, list)):
            body, ctype = jsonio.encode(body).encode(), "application/json; charset=utf-8"
        elif isinstance(body, str):
            body = body.encode()
        extra = dict(extra or {})
        ctype = extra.pop("Content-Type", ctype)
        head = [f"HTTP/1.1 {code} {_REASONS.get(code, 'OK')}", f"Content-Type: {ctype}",
                f"Content-Length: {len(body)}", "Cache-Control: no-store", "Connection: close"]
        for k, v in (extra or {}).items():
            for one in (v if isinstance(v, list) else [v]):
                head.append(f"{k}: {one}")
        writer.write(("\r\n".join(head) + "\r\n\r\n").encode() + body)
        await writer.drain()

    async def _simple(self, writer, code, msg):
        body = msg.encode()
        writer.write(f"HTTP/1.1 {code} {_REASONS.get(code, 'OK')}\r\nContent-Type: text/plain; charset=utf-8\r\n"
                     f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n".encode() + body)
        await writer.drain()
