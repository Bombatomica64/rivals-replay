"""RVREC decoder tests. Fixtures are built in-process; no real match data."""

from __future__ import annotations

import gzip
import json
import struct
import zlib
from pathlib import Path

import pytest

from rivals_replay.dispatch import main
from rivals_replay.rvrec import (
    MAGIC,
    RvrecError,
    arrays,
    extract,
    is_rvrec,
    load,
    parse,
    rva1,
)


def _align64(n: int) -> int:
    return n + (64 - n % 64) % 64


def _shuffle_u32(words: list[int]) -> bytes:
    packed = struct.pack("<%dI" % len(words), *[w & 0xFFFFFFFF for w in words])
    n = len(words)
    out = bytearray(4 * n)
    for k in range(4):
        out[k * n:(k + 1) * n] = packed[k::4]
    return bytes(out)


def _zigzag_encode(d: int) -> int:
    return ((d << 1) ^ (d >> 31)) & 0xFFFFFFFF


def encode_rva1(raw: bytes, arrays_spec: list, *, table: list[int] | None = None,
                encoded: bytes = b"", gaps: bytes = b"") -> bytes:
    hdr = {"n": len(raw), "arrays": arrays_spec, "gaps": len(gaps)}
    if table is not None:
        hdr["table"] = len(table)
    header = json.dumps(hdr, separators=(",", ":")).encode()
    body = b"RVA1" + struct.pack("<I", len(header)) + header
    if table is not None:
        # decoder: acc = (acc + zigzag(x)) & 0xFFFFFFFF
        deltas, acc = [], 0
        for v in table:
            delta = (v - acc) & 0xFFFFFFFF
            signed = delta if delta < 0x80000000 else delta - 0x100000000
            deltas.append(_zigzag_encode(signed))
            acc = v & 0xFFFFFFFF
        body += _shuffle_u32(deltas)
    body += encoded + gaps
    return zlib.compress(body)


def encode_raw_rva1(payload: bytes) -> bytes:
    return encode_rva1(payload, [[0, len(payload), "raw"]], encoded=payload)


def build_rvrec(members: list[tuple[str, str, bytes]], *, version: int = 1, extra: dict | None = None) -> bytes:
    """``members`` is ``(name, encoding, stored_bytes)``. Offsets are relative to the aligned data base."""
    stored = []
    offset = 0
    index_members = []
    for name, encoding, blob in members:
        index_members.append({"name": name, "offset": offset, "length": len(blob), "encoding": encoding})
        stored.append(blob)
        offset += len(blob)
    idx = {"schema": f"rivals-vision/replay-record@{version}", "members": index_members}
    if extra:
        idx.update(extra)
    index = json.dumps(idx, separators=(",", ":")).encode()
    header = MAGIC + bytes([version, 0]) + struct.pack("<I", len(index)) + index
    pad = b"\x00" * (_align64(len(header)) - len(header))
    return header + pad + b"".join(stored)


def _write(tmp_path: Path, blob: bytes, name: str = "record.rvrec") -> Path:
    p = tmp_path / name
    p.write_bytes(blob)
    return p


def test_rejects_non_record(tmp_path: Path):
    p = tmp_path / "nope.bin"
    p.write_bytes(b"not a record")
    assert not is_rvrec(p)
    with pytest.raises(RvrecError, match="not a replay record"):
        parse(p.read_bytes())


def test_identity_gzip_and_manifest_roundtrip(tmp_path: Path):
    manifest = {
        "map_name": "TestMap",
        "duration_s": 12.5,
        "players": [{"camp": 1, "name": "Alpha"}, {"camp": 2, "name": "Bravo"}],
        "tracks": {
            "file": "tracks.bin",
            "arrays": {"t": {"dtype": "f32", "offset": 0, "length": 2}},
        },
    }
    tracks = struct.pack("<2f", 0.0, 1.5)
    blob = build_rvrec([
        ("manifest.json", "gzip", gzip.compress(json.dumps(manifest).encode())),
        ("notes.txt", "identity", b"hello"),
        ("tracks.bin", "rva1", encode_raw_rva1(tracks)),
        ("actions.json", "gzip", gzip.compress(json.dumps({"schema": "replay-studio/actions@0.1", "arrays": {}}).encode())),
    ])
    path = _write(tmp_path, blob)
    assert is_rvrec(path)
    idx, base = parse(blob)
    assert idx["schema"] == "rivals-vision/replay-record@1"
    assert base % 64 == 0
    loaded_idx, mem = load(path)
    assert loaded_idx["members"][0]["name"] == "manifest.json"
    assert json.loads(mem["manifest.json"])["map_name"] == "TestMap"
    assert mem["notes.txt"] == b"hello"
    assert mem["tracks.bin"] == tracks
    decoded = arrays(mem["tracks.bin"], manifest["tracks"]["arrays"])
    assert decoded["t"] == pytest.approx((0.0, 1.5))


def test_rva1_words_delta_time_q_and_gaps():
    # layout: 4 gap bytes, then 2 u32 words, 2 delta values, 2 time lookups, 2 q values, 2 trailing gap bytes
    raw = bytearray(4 + 8 + 8 + 8 + 8 + 2)
    raw[0:4] = b"GAP0"
    words = [0x11111111, 0x22222222]
    raw[4:12] = struct.pack("<2I", *words)
    deltas = [10, 13]  # stored as 10, +3
    raw[12:20] = struct.pack("<2I", *deltas)
    table = [100, 250, 400]
    times = [250, 400]
    raw[20:28] = struct.pack("<2I", *times)
    # q: scale=2, div=1, no mask -> values 4.0 and 6.0 as f32 bit patterns after acc 2, 3
    q_vals = [struct.unpack("<I", struct.pack("<f", 4.0))[0], struct.unpack("<I", struct.pack("<f", 6.0))[0]]
    raw[28:36] = struct.pack("<2I", *q_vals)
    raw[36:38] = b"GZ"

    encoded = b"".join([
        _shuffle_u32(words),
        _shuffle_u32([_zigzag_encode(10), _zigzag_encode(3)]),
        _shuffle_u32([_zigzag_encode(1), _zigzag_encode(1)]),  # indices 1 then 2
        _shuffle_u32([_zigzag_encode(2), _zigzag_encode(1)]),  # acc 2, 3
    ])
    blob = encode_rva1(
        bytes(raw),
        [
            [4, 8, "words"],
            [12, 8, "delta"],
            [20, 8, "time"],
            [28, 8, "q", 2, 1, -1],
        ],
        table=table,
        encoded=encoded,
        gaps=b"GAP0GZ",
    )
    assert rva1(blob) == bytes(raw)


def test_rva1_q_mask():
    scale, div, mask_val = 1, 1, 0x7FC00000  # quiet NaN bits, typical "missing" sentinel
    acc = [1, 2]
    floats = [struct.unpack("<I", struct.pack("<f", float(a)))[0] for a in acc]
    floats[1] = mask_val
    raw = struct.pack("<2I", *floats)
    encoded = _shuffle_u32([_zigzag_encode(1), _zigzag_encode(1)]) + bytes([0, 1])
    blob = encode_rva1(raw, [[0, 8, "q", scale, div, mask_val]], encoded=encoded)
    assert rva1(blob) == raw


def test_version_2_schema(tmp_path: Path):
    blob = build_rvrec([("manifest.json", "identity", b'{"ok":true}')], version=2)
    idx, mem = load(_write(tmp_path, blob, "v2.rvrec"))
    assert idx["schema"] == "rivals-vision/replay-record@2"
    assert mem["manifest.json"] == b'{"ok":true}'


def test_schema_mismatch():
    blob = bytearray(build_rvrec([("a.txt", "identity", b"x")]))
    # rewrite index schema by rebuilding
    bad = build_rvrec([("a.txt", "identity", b"x")])
    idx_len = struct.unpack_from("<I", bad, 8)[0]
    idx = json.loads(bad[12:12 + idx_len])
    idx["schema"] = "rivals-vision/replay-record@2"
    new_index = json.dumps(idx, separators=(",", ":")).encode()
    rebuilt = MAGIC + bytes([1, 0]) + struct.pack("<I", len(new_index)) + new_index
    rebuilt += b"\x00" * (_align64(len(rebuilt)) - len(rebuilt)) + b"x"
    with pytest.raises(RvrecError, match="schema mismatch"):
        parse(rebuilt)


def test_truncated_member():
    from rivals_replay.rvrec import member

    blob = build_rvrec([("manifest.json", "identity", b"{}")])
    idx, base = parse(blob)
    with pytest.raises(RvrecError, match="truncated"):
        member(blob[:-1], base, idx["members"][0])


def test_extract_and_cli(tmp_path: Path, capsys):
    manifest = {"map_name": "TestMap", "players": [{"camp": 1, "name": "Alpha"}]}
    blob = build_rvrec([
        ("manifest.json", "gzip", gzip.compress(json.dumps(manifest).encode())),
        ("tracks.bin", "rva1", encode_raw_rva1(b"abcd")),
    ])
    path = _write(tmp_path, blob)
    out = tmp_path / "decoded"
    written = extract(path, out)
    assert {n for n, _, _ in written} == {"manifest.json", "tracks.bin"}
    assert json.loads((out / "manifest.json").read_text())["map_name"] == "TestMap"
    assert (out / "tracks.bin").read_bytes() == b"abcd"

    rc = main([str(path)])
    assert rc == 0
    listed = capsys.readouterr().out
    assert "manifest.json" in listed
    assert "tracks.bin" in listed
    assert "TestMap" in listed
    assert "Alpha" in listed
    assert "RivalsData" in listed

    rc = main([str(path), "-o", str(tmp_path / "cli-out")])
    assert rc == 0
    assert (tmp_path / "cli-out" / "tracks.bin").read_bytes() == b"abcd"

    rc = main([str(path), "-p", "Alpha"])
    assert rc == 2
    err = capsys.readouterr().err
    assert "RivalsData" in err


def test_cli_rejects_unsafe_member_name(tmp_path: Path):
    blob = build_rvrec([("../escape.txt", "identity", b"nope")])
    path = _write(tmp_path, blob)
    with pytest.raises(RvrecError, match="unsafe"):
        extract(path, tmp_path / "out")


def test_unknown_encoding():
    blob = build_rvrec([("x.bin", "brotli", b"xx")])
    with pytest.raises(RvrecError, match="unknown encoding"):
        from rivals_replay.rvrec import member
        idx, base = parse(blob)
        member(blob, base, idx["members"][0])
