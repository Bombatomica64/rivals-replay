"""Decoder for Rivals Vision RVREC replay records (``rivals-vision/replay-record@1|2``).

Ported from the site's public viewer worker. Standard library only.

Container (little-endian):

    0   6 bytes  magic ``RVREC\\0``
    6   u8       version (1 or 2)
    7   u8       reserved
    8   u32      index length N
   12   N bytes  JSON index: ``schema``, ``members[{name, offset, length, encoding}]``, …
    then padding so member data starts on a 64-byte boundary.

Member encodings: ``identity``, ``gzip``, ``rva1``.
``rva1`` is zlib-wrapped: magic ``RVA1``, JSON header, then arrays coded as
``raw`` / ``words`` / ``delta`` / ``time`` / ``q`` (byte-shuffled u32 planes + zigzag deltas).
"""

from __future__ import annotations

import gzip
import json
import struct
import zlib
from pathlib import Path

MAGIC = b"RVREC\x00"
SCHEMAS = {1: "rivals-vision/replay-record@1", 2: "rivals-vision/replay-record@2"}
MAX_INDEX = 1_048_576
DT = {"f32": "f", "f64": "d", "u8": "B", "u16": "H", "u32": "I", "i8": "b", "i16": "h", "i32": "i"}


class RvrecError(ValueError):
    pass


def is_rvrec(path: str | Path) -> bool:
    """True if ``path`` is a readable file whose first bytes are the RVREC magic."""
    try:
        with open(path, "rb") as f:
            return f.read(6) == MAGIC
    except OSError:
        return False


def parse(buf: bytes) -> tuple[dict, int]:
    """Return ``(index, data_base)``. ``data_base`` is the 64-byte-aligned start of member payloads."""
    if len(buf) < 12 or buf[:6] != MAGIC:
        raise RvrecError("not a replay record")
    ver = buf[6]
    if ver not in SCHEMAS:
        raise RvrecError(f"unknown version {ver}")
    n = struct.unpack_from("<I", buf, 8)[0]
    if n > MAX_INDEX or len(buf) < 12 + n:
        raise RvrecError("index truncated")
    try:
        idx = json.loads(buf[12:12 + n])
    except json.JSONDecodeError as e:
        raise RvrecError(f"index is not JSON: {e}") from e
    if not isinstance(idx, dict) or idx.get("schema") != SCHEMAS[ver]:
        raise RvrecError(f"schema mismatch {idx.get('schema') if isinstance(idx, dict) else idx!r}")
    if not isinstance(idx.get("members"), list):
        raise RvrecError("index has no members list")
    s = 12 + n
    return idx, s + (64 - s % 64) % 64


def _unshuffle_u32(b: bytes, off: int, n: int) -> tuple[int, ...]:
    end = off + 4 * n
    if n < 0 or end > len(b):
        raise RvrecError("rva1: shuffled words truncated")
    out = bytearray(4 * n)
    for k in range(4):
        out[k::4] = b[off + k * n: off + (k + 1) * n]
    return struct.unpack("<%dI" % n, bytes(out))


def _zigzag(w: int) -> int:
    return (w >> 1) ^ -(w & 1)


def _zigzag_acc(words: tuple[int, ...] | list[int]) -> list[int]:
    out, acc = [], 0
    for w in words:
        acc = acc + _zigzag(w)
        out.append(acc)
    return out


def rva1(blob: bytes) -> bytes:
    """Decode an ``rva1`` member payload to the original uncompressed bytes."""
    try:
        b = zlib.decompress(blob)
    except zlib.error as e:
        raise RvrecError(f"rva1: zlib decompress failed: {e}") from e
    if len(b) < 8 or b[:4] != b"RVA1":
        raise RvrecError("rva1: bad magic")
    hl = struct.unpack_from("<I", b, 4)[0]
    if 8 + hl > len(b):
        raise RvrecError("rva1: header truncated")
    try:
        hdr = json.loads(b[8:8 + hl])
    except json.JSONDecodeError as e:
        raise RvrecError(f"rva1: header is not JSON: {e}") from e
    try:
        n = int(hdr["n"])
        arrays = hdr["arrays"]
        gap_n = int(hdr["gaps"])
    except (KeyError, TypeError, ValueError) as e:
        raise RvrecError(f"rva1: bad header: {e}") from e
    if n < 0:
        raise RvrecError("rva1: negative length")
    pos = 8 + hl
    u = bytearray(n)
    table: list[int] = []
    if hdr.get("table"):
        t = int(hdr["table"])
        w = _unshuffle_u32(b, pos, t)
        pos += 4 * t
        acc = 0
        for x in w:
            acc = (acc + _zigzag(x)) & 0xFFFFFFFF
            table.append(acc)
    spans = []
    for arr in arrays:
        if not isinstance(arr, (list, tuple)) or len(arr) < 3:
            raise RvrecError(f"rva1: bad array spec {arr!r}")
        off, size, codec, *p = arr
        off, size = int(off), int(size)
        if off < 0 or size < 0 or off + size > n:
            raise RvrecError("rva1: array span out of range")
        c = size >> 2
        if codec == "raw":
            if pos + size > len(b):
                raise RvrecError("rva1: raw array truncated")
            u[off:off + size] = b[pos:pos + size]
            pos += size
        else:
            w = _unshuffle_u32(b, pos, c)
            pos += 4 * c
            if codec == "words":
                f = list(w)
            elif codec == "delta":
                f = []
                acc = 0
                for x in w:
                    acc = (acc + _zigzag(x)) & 0xFFFFFFFF
                    f.append(acc)
            elif codec == "time":
                try:
                    f = [table[i] for i in _zigzag_acc(w)]
                except IndexError as e:
                    raise RvrecError("rva1: time index out of range") from e
            elif codec == "q":
                if len(p) < 3:
                    raise RvrecError("rva1: q codec missing parameters")
                scale, div, mask_val = p
                acc = _zigzag_acc(w)
                fl = [struct.unpack("<I", struct.pack("<f", a * scale / div))[0] for a in acc]
                if mask_val >= 0:
                    if pos + c > len(b):
                        raise RvrecError("rva1: q mask truncated")
                    m = b[pos:pos + c]
                    pos += c
                    for i in range(c):
                        if m[i]:
                            fl[i] = mask_val
                f = fl
            else:
                raise RvrecError(f"rva1: codec {codec}")
            u[off:off + size] = struct.pack("<%dI" % c, *[x & 0xFFFFFFFF for x in f])
        spans.append((off, off + size))
    gaps = b[pos:]
    if len(gaps) != gap_n:
        raise RvrecError(f"rva1: gap bytes {len(gaps)} != {gap_n}")
    m = h = 0
    for s, e in spans + [(n, n)]:
        u[m:s] = gaps[h:h + s - m]
        h += s - m
        m = e
    return bytes(u)


def member(buf: bytes, base: int, m: dict) -> bytes:
    """Return the decoded bytes of one index member."""
    try:
        name = m["name"]
        offset = int(m["offset"])
        length = int(m["length"])
    except (KeyError, TypeError, ValueError) as e:
        raise RvrecError(f"bad member entry: {e}") from e
    a = buf[base + offset: base + offset + length]
    if offset < 0 or length < 0 or len(a) != length:
        raise RvrecError(f"{name} truncated")
    e = m.get("encoding")
    if e == "identity":
        return bytes(a)
    if e == "gzip":
        try:
            return gzip.decompress(a)
        except OSError as err:
            raise RvrecError(f"{name}: gzip decompress failed: {err}") from err
    if e == "rva1":
        return rva1(a)
    raise RvrecError(f"unknown encoding {e!r}")


def arrays(tracks_bin: bytes, meta: dict) -> dict[str, tuple]:
    """Decode named arrays from a tracks/actions binary.

    ``meta`` is ``manifest['tracks']['arrays']`` or ``actions['arrays']``:
    ``{name: {dtype, offset, length}}``.
    """
    out = {}
    for k, v in meta.items():
        try:
            c = v["dtype"]
            length = int(v["length"])
            offset = int(v["offset"])
            fmt = DT[c]
        except (KeyError, TypeError, ValueError) as e:
            raise RvrecError(f"bad array {k!r}: {e}") from e
        sz = struct.calcsize("<" + fmt)
        if offset < 0 or length < 0 or offset + length * sz > len(tracks_bin):
            raise RvrecError(f"array {k!r} truncated")
        out[k] = struct.unpack_from("<%d%s" % (length, fmt), tracks_bin, offset)
    return out


def load(path: str | Path) -> tuple[dict, dict[str, bytes]]:
    """Parse ``path`` and return ``(index, {member_name: decoded_bytes})``."""
    buf = Path(path).read_bytes()
    idx, base = parse(buf)
    mem = {}
    for m in idx["members"]:
        mem[m["name"]] = member(buf, base, m)
    return idx, mem


def _safe_member_path(out: Path, name: str) -> Path:
    rel = Path(name)
    if rel.is_absolute() or ".." in rel.parts or not name:
        raise RvrecError(f"unsafe member name {name!r}")
    dest = (out / rel).resolve()
    root = out.resolve()
    if dest != root and root not in dest.parents:
        raise RvrecError(f"unsafe member name {name!r}")
    return dest


def extract(path: str | Path, out: str | Path) -> list[tuple[str, Path, int]]:
    """Decode every member of ``path`` into ``out``. Returns ``(name, dest, nbytes)``."""
    idx, mem = load(path)
    root = Path(out)
    root.mkdir(parents=True, exist_ok=True)
    written = []
    for name, data in mem.items():
        dest = _safe_member_path(root, name)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(data)
        written.append((name, dest, len(data)))
    return written


def _json_member(mem: dict[str, bytes], name: str) -> dict | None:
    raw = mem.get(name)
    if raw is None:
        return None
    try:
        obj = json.loads(raw)
    except json.JSONDecodeError:
        return None
    return obj if isinstance(obj, dict) else None


def manifest_summary(idx: dict, mem: dict[str, bytes]) -> list[str]:
    """Human-readable lines describing the decoded record."""
    lines = [f"schema {idx.get('schema')}"]
    extra = [k for k in idx if k not in ("schema", "members")]
    if extra:
        lines.append("index keys: " + ", ".join(extra))
    manifest = _json_member(mem, "manifest.json")
    if manifest is None:
        lines.append("manifest.json: missing or not JSON")
        return lines
    lines.append("manifest keys: " + ", ".join(manifest))
    for key in ("schema", "schema_version", "map", "map_id", "map_name", "mode", "objective_mode",
                "duration_s", "duration"):
        if key in manifest and not isinstance(manifest[key], (dict, list)):
            lines.append(f"  {key}: {manifest[key]}")
    players = manifest.get("players")
    if isinstance(players, list):
        lines.append(f"  players: {len(players)}")
        for i, p in enumerate(players):
            if isinstance(p, dict):
                bits = []
                if "camp" in p:
                    bits.append(f"camp {p['camp']}")
                elif "team" in p:
                    bits.append(f"team {p['team']}")
                for k in ("name", "hero", "hero_id"):
                    if k in p:
                        bits.append(str(p[k]))
                lines.append(f"    [{i}] " + ("  ".join(bits) if bits else ", ".join(p)))
            else:
                lines.append(f"    [{i}] {p}")
    tracks = manifest.get("tracks")
    if isinstance(tracks, dict):
        tfile = tracks.get("file")
        tarrays = tracks.get("arrays")
        n = len(tarrays) if isinstance(tarrays, dict) else 0
        lines.append(f"  tracks: file={tfile!r} arrays={n}")
        if isinstance(tarrays, dict) and tfile in mem:
            try:
                decoded = arrays(mem[tfile], tarrays)
                for name, values in decoded.items():
                    spec = tarrays[name]
                    lines.append(f"    {name}: {spec.get('dtype')}[{len(values)}]")
            except RvrecError as e:
                lines.append(f"    (could not read track arrays: {e})")
    actions = _json_member(mem, "actions.json")
    if actions is not None:
        schema = actions.get("schema")
        n = len(actions["arrays"]) if isinstance(actions.get("arrays"), dict) else 0
        lines.append(f"actions.json: schema={schema!r} arrays={n}")
    geom = [n for n in mem if n.startswith("geometry")]
    if geom:
        lines.append("geometry members (not used by the viewer worker): " + ", ".join(geom))
    return lines


def format_listing(path: str | Path) -> str:
    """List members (encoded and decoded sizes) and print the manifest summary."""
    buf = Path(path).read_bytes()
    idx, base = parse(buf)
    mem: dict[str, bytes] = {}
    rows = []
    for m in idx["members"]:
        name = m.get("name", "?")
        enc = m.get("encoding")
        try:
            data = member(buf, base, m)
            mem[name] = data
            status = f"{m.get('length')} -> {len(data)}"
        except Exception as e:
            status = f"ERR {e}"
        rows.append(f"  {name:<40} {str(enc):<9} {status}")
    lines = [f"{path}: RVREC version {buf[6]}", *manifest_summary(idx, mem), "members:"]
    lines.extend(rows)
    lines.append("Decoded members can be written with -o DIR. "
                 "Per-player coaching reports (report.json / CSV) currently run on RivalsData replays only.")
    return "\n".join(lines)
