"""Binary messages over pipes (stdin/stdout) between processes.

Frame: [u32 JSON length][UTF-8 JSON][u32 binary length][binary]. Used by the
server (py 3.14) and the voice process (its own environment with torch), so each
TTS engine lives isolated with its dependencies.
"""

import json
import struct


def write_msg(stream, header: dict, payload: bytes = b""):
    h = json.dumps(header, ensure_ascii=False).encode("utf-8")
    stream.write(struct.pack("<I", len(h)) + h + struct.pack("<I", len(payload)) + payload)
    stream.flush()


def _read_exact(stream, n: int) -> bytes:
    buf = b""
    while len(buf) < n:
        chunk = stream.read(n - len(buf))
        if not chunk:
            raise EOFError
        buf += chunk
    return buf


def read_msg(stream) -> tuple[dict, bytes]:
    n = struct.unpack("<I", _read_exact(stream, 4))[0]
    header = json.loads(_read_exact(stream, n).decode("utf-8"))
    m = struct.unpack("<I", _read_exact(stream, 4))[0]
    return header, _read_exact(stream, m) if m else b""
