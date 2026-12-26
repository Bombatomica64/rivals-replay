"""abilities.bundle parsing and the cooldown / fight analysis, on a small synthetic bundle (no network, no real replay)."""

import gzip
import json
import struct
import tempfile
import unittest
from pathlib import Path

from rivals_replay.abilities import (Cast, Cooldown, AbilityContext, PlayerAbilities, build_fights, hero_of, load_bundle)
from rivals_replay.rrv3 import ChunkError, MAGIC


def _section(player, kind, dtype, values, fmt):
    return player, kind, dtype, struct.pack(f"<{len(values)}{fmt}", *values), len(values)


def make_bundle(sections) -> bytes:
    """RRV3 container v3 (raw sections) with the given (player, kind, dtype, data, count) sections."""
    n = len(sections)
    off = (32 + 16 * n + 7) // 8 * 8
    table, body = b"", b""
    for player, kind, dtype, data, count in sections:
        pad = (-len(body)) % 8
        body += b"\0" * pad
        table += struct.pack("<HHBBHII", player, kind, dtype, 0, 0, off + len(body), count)
        body += data
    head = struct.pack("<IIffI", MAGIC, 3, 0.0, 100.0, n).ljust(32, b"\0")
    return head + table + b"\0" * (off - 32 - len(table)) + body


class Bundle(unittest.TestCase):
    def write(self, sections) -> Path:
        tmp = tempfile.mkdtemp()
        p = Path(tmp) / "abilities.bundle.gz"
        p.write_bytes(gzip.compress(make_bundle(sections)))
        return p

    def test_decode(self):
        js = json.dumps({"resources": ["SkillEnergy", "MaxSkillEnergy"]}).encode()
        secs = [
            _section(3, 0, 2, [106605, 106641, 0xFFFFFFFF], "I"), _section(3, 1, 2, [16, 12, 0xFFFFFFFF], "I"),
            _section(3, 20, 2, [0, 1], "I"), _section(3, 21, 0, [10.0, 12.5], "f"), _section(3, 22, 0, [10.75, 13.0], "f"),
            _section(3, 30, 2, [0], "I"), _section(3, 31, 0, [17.0], "f"), _section(3, 32, 0, [26.0], "f"),
            _section(3, 33, 0, [26.0], "f"), _section(3, 34, 0, [10.0], "f"),
            _section(3, 40, 2, [0], "I"), _section(3, 41, 0, [5.0], "f"), _section(3, 42, 0, [40.0], "f"), _section(3, 43, 2, [1], "I"),
            (0xFFFF, 100, 3, js, len(js)),
        ]
        b = load_bundle(self.write(secs))
        self.assertEqual(b.resource_names, ["SkillEnergy", "MaxSkillEnergy"])
        pa = b.players[3]
        self.assertEqual(pa.ids, [106605, 106641, 0xFFFFFFFF])
        self.assertEqual([(c.idx, c.start, c.end) for c in pa.casts], [(0, 10.0, 10.75), (1, 12.5, 13.0)])
        self.assertEqual((pa.cooldowns[0].start, pa.cooldowns[0].until, pa.cooldowns[0].length), (17.0, 26.0, 10.0))
        self.assertEqual(pa.resources, [(0, 5.0, 40.0, 1)])

    def test_bad_index_and_row_count(self):
        bad_idx = [_section(1, 0, 2, [101], "I"), _section(1, 1, 2, [4], "I"),
                   _section(1, 20, 2, [5], "I"), _section(1, 21, 0, [1.0], "f"), _section(1, 22, 0, [2.0], "f")]
        with self.assertRaisesRegex(ChunkError, "out of range"):
            load_bundle(self.write(bad_idx))
        bad_aux = [_section(1, 0, 2, [101, 102], "I"), _section(1, 1, 2, [4], "I")]
        with self.assertRaisesRegex(ChunkError, "rows"):
            load_bundle(self.write(bad_aux))


class Cooldowns(unittest.TestCase):
    def ctx(self):
        # ability 0: cast at 10, cooldown starts 6.8 s later (like Abyssal Veil), 10 s long; cast again at 40 with a row.
        pa = PlayerAbilities(ids=[106605, 106671], aux=[16, 20])
        pa.casts = [Cast(0, 10.0, 10.8), Cast(0, 30.0, 30.8), Cast(0, 50.0, 50.8), Cast(1, 20.0, 29.0)]
        pa.cooldowns = [Cooldown(0, 16.8, 26.8, 26.8, 10.0), Cooldown(0, 36.8, 46.8, 46.8, 10.0), Cooldown(0, 56.8, 66.8, 66.8, 10.0)]
        return AbilityContext(pa, ult_ids={106671})

    def test_roles(self):
        c = self.ctx()
        self.assertEqual((c.role[0], c.role[1]), ("cooldown", "ultimate"))
        self.assertEqual(hero_of(106605), 1066)
        self.assertIsNone(hero_of(202))

    def test_state(self):
        c = self.ctx()
        self.assertEqual(c.state(0, 5.0)[0], "ready")
        self.assertEqual(c.state(0, 12.0)[0], "active")  # cast, cooldown row not started yet
        st, rem = c.state(0, 20.0)
        self.assertEqual(st, "cooldown")
        self.assertAlmostEqual(rem, 6.8)
        self.assertEqual(c.state(0, 28.0)[0], "ready")
        self.assertEqual(c.state(0, 16.7, tol=0.25)[0], "cooldown")
        self.assertEqual(c.state(0, 16.7)[0], "active")
        self.assertEqual(c.state(0, 36.7, tol=0.25)[0], "cooldown")  # row starting just after t counts with the tolerance

    def test_segment_cut_by_death_keeps_projected_end(self):
        pa = PlayerAbilities(ids=[101861], aux=[1])
        pa.cooldowns = [Cooldown(0, 100.0, 110.0, 280.0, 180.0), Cooldown(0, 110.0, 120.0, 280.0, 170.0)]
        c = AbilityContext(pa, set())
        st, rem = c.state(0, 115.0)
        self.assertEqual(st, "cooldown")
        self.assertAlmostEqual(rem, 165.0)
        self.assertEqual(c.state(0, 125.0)[0], "cooldown")  # still on the projected end


class Fights(unittest.TestCase):
    def test_clustering(self):
        ev = [(10.0, 100, 0), (11.0, 0, 120), (13.0, 80, 0), (30.0, 0, 50), (31.0, 10, 0), (60.0, 400, 0), (200.0, 500, 0)]
        live = [(0.0, 100.0), (150.0, 250.0)]
        f = build_fights(ev, live, gap=4.0, min_damage=200.0)
        self.assertEqual([(x["start"], x["end"]) for x in f], [(10.0, 13.0), (60.0, 60.0), (200.0, 200.0)])
        self.assertEqual((f[0]["dealt"], f[0]["taken"]), (180, 120))

    def test_round_boundary_splits(self):
        ev = [(98.0, 300, 0), (101.0, 300, 0)]
        f = build_fights(ev, [(0.0, 100.0), (100.0, 200.0)], gap=10.0, min_damage=100.0)
        self.assertEqual(len(f), 2)

    def test_dead_time_is_ignored(self):
        self.assertEqual(build_fights([(300.0, 900, 0)], [(0.0, 100.0)]), [])


if __name__ == "__main__":
    unittest.main()
