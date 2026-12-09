"""Decoder for RivalsData ``*.v3.gz`` replay chunks (container magic ``RRV3``).

Ported from the site's own viewer (``playback-*.js``, functions ``Cr``/``Sr``/``ai``).

Layout (all little endian), after gunzip:

    header, 32 bytes
      0  u32  magic 0x33565252 ("RRV3")
      4  u32  container version: 3 (raw sections) or 4 (sections may be encoded)
      8  f32  chunk start (s)
     12  f32  chunk end (s)
     16  u32  number of sections N
     20  ..   padding
    section table, N x 16 bytes, starting at offset 32
      0  u16  player index (into manifest["players"])
      2  u16  kind (see Kind)
      4  u8   dtype: 0 = 4-byte, 1 = 8-byte, 2 = 4-byte, 3 = 1-byte
      5  u8   encoding (v4 only, 0 in v3)
      8  u32  byte offset of the data (8-aligned)
     12  u32  element count

Encodings (v4):
    0  raw little-endian values
    1  byte-shuffled (byte plane k of all elements stored together) and
       delta-coded integers: u32 for 4-byte dtypes, u64 for dtype 1.
       The accumulated u32 bit pattern is what the viewer then reads as
       Float32 (time, x, y, z ...) or Uint32 (ids).
    2  byte-shuffled u16 deltas of an angle; value = acc * 360 / 65536 (degrees, f32)
    3  byte-shuffled u32 deltas of a float32 bit pattern, widened to float64
"""

from __future__ import annotations

import gzip
import struct
from dataclasses import dataclass

MAGIC = 0x33565252
HEADER_SIZE = 32
ENTRY_SIZE = 16
DTYPE_SIZES = (4, 8, 4, 1)


class Kind:
    POS_T = 0
    POS_X = 1
    POS_Y = 2
    POS_Z = 3
    POS_SEG = 4
    POS_ACTOR = 5
    FACE_T = 10
    FACE_YAW = 11
    FACE_ACTOR = 12
    FACE_AT_ACTOR = 13
    FACE_AT_SEG = 14
    VIT_T = 20
    VIT_CURRENT = 21
    VIT_MAX = 22
    VIT_OVER = 23
    ENERGY_T = 30
    ENERGY_V = 31
    STAT_T = 40  # stat k: time = 40 + 2k, value = 41 + 2k
    JSON = 100


STAT_NAMES = ("kills", "deaths", "assists", "final_blows", "damage", "damage_taken", "healing", "accuracy")

# How the viewer reads each kind (the dtype byte alone is ambiguous for 4-byte values).
_FLOAT32 = {Kind.POS_T, Kind.POS_X, Kind.POS_Y, Kind.POS_Z, Kind.FACE_T, Kind.FACE_YAW, Kind.VIT_T, Kind.ENERGY_T}
_UINT32 = {Kind.POS_SEG, Kind.POS_ACTOR, Kind.FACE_ACTOR, Kind.FACE_AT_ACTOR, Kind.FACE_AT_SEG}


class ChunkError(ValueError):
    pass


@dataclass
class Section:
    player: int
    kind: int
    dtype: int
    encoding: int
    count: int
    data: bytes  # decoded, raw little-endian values

    def values(self) -> list:
        """Decode to Python numbers using the viewer's interpretation of this kind."""
        if self.kind == Kind.JSON:
            raise ChunkError("JSON section: use .data")
        if self.dtype == 1:
            fmt = "d"
        elif self.kind in _UINT32:
            fmt = "I"
        elif self.kind in _FLOAT32 or self.dtype == 0:
            fmt = "f"
        elif self.dtype == 2:  # every dtype-2 section seen (kinds 4, 5, 12-14) is uint32
            fmt = "I"
        else:
            fmt = "B"
        return list(struct.unpack(f"<{self.count}{fmt}", self.data))


@dataclass
class Chunk:
    version: int
    start_s: float
    end_s: float
    sections: list[Section]

    def json(self):
        import json

        for s in self.sections:
            if s.kind == Kind.JSON:
                return json.loads(s.data.decode("utf-8"))
        return None

    def by_player(self) -> dict[int, dict[int, Section]]:
        out: dict[int, dict[int, Section]] = {}
        for s in self.sections:
            if s.kind == Kind.JSON:
                continue
            secs = out.setdefault(s.player, {})
            if s.kind in secs:
                raise ChunkError(f"duplicate section: player {s.player}, kind {s.kind}")
            secs[s.kind] = s
        return out


def _encoded_size(dtype: int, encoding: int) -> int:
    if encoding == 0 or (encoding == 1 and dtype < 3):
        return DTYPE_SIZES[dtype]
    if encoding == 2 and dtype == 0:
        return 2
    if encoding == 3 and dtype == 1:
        return 4
    return 0


def _unshuffle(buf: bytes, off: int, count: int, size: int) -> bytes:
    out = bytearray(count * size)
    for plane in range(size):
        out[plane::size] = buf[off + plane * count : off + (plane + 1) * count]
    return bytes(out)


def _decode_section(buf: bytes, off: int, count: int, dtype: int, encoding: int) -> bytes:
    size = _encoded_size(dtype, encoding)
    if encoding == 0:
        return bytes(buf[off : off + count * size])
    raw = _unshuffle(buf, off, count, size)
    if encoding == 2:
        acc, vals = 0, []
        for d in struct.unpack(f"<{count}H", raw):
            acc = (acc + d) & 0xFFFF
            vals.append(acc * 360 / 65536)
        return struct.pack(f"<{count}f", *vals)
    if encoding == 1 and dtype == 1:
        acc, vals = 0, []
        for d in struct.unpack(f"<{count}Q", raw):
            acc = (acc + d) & 0xFFFFFFFFFFFFFFFF
            vals.append(acc)
        return struct.pack(f"<{count}Q", *vals)
    acc, vals = 0, []
    for d in struct.unpack(f"<{count}I", raw):
        acc = (acc + d) & 0xFFFFFFFF
        vals.append(acc)
    out = struct.pack(f"<{count}I", *vals)
    if encoding == 3:
        out = struct.pack(f"<{count}d", *struct.unpack(f"<{count}f", out))
    return out


def decode_chunk(buf: bytes) -> Chunk:
    if len(buf) < HEADER_SIZE:
        raise ChunkError("chunk too short")
    magic, version, start_s, end_s, n = struct.unpack_from("<IIffI", buf, 0)
    if magic != MAGIC or version not in (3, 4):
        raise ChunkError(f"not an RRV3 chunk (magic={magic:#x}, version={version})")
    if HEADER_SIZE + n * ENTRY_SIZE > len(buf):
        raise ChunkError("section table out of bounds")
    sections = []
    for i in range(n):
        o = HEADER_SIZE + i * ENTRY_SIZE
        player, kind, dtype, encoding = struct.unpack_from("<HHBB", buf, o)
        off, count = struct.unpack_from("<II", buf, o + 8)
        if version == 3:
            encoding = 0
        size = _encoded_size(dtype, encoding) if dtype < 4 else 0
        if not size or off % 8 or off + count * size > len(buf):
            raise ChunkError(f"bad section {i} (kind={kind}, dtype={dtype}, enc={encoding})")
        sections.append(Section(player, kind, dtype, encoding, count, _decode_section(buf, off, count, dtype, encoding)))
    return Chunk(version, start_s, end_s, sections)


def read_chunk_file(path) -> Chunk:
    with open(path, "rb") as f:
        data = f.read()
    if data[:2] == b"\x1f\x8b":
        data = gzip.decompress(data)
    return decode_chunk(data)
