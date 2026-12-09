"""End-to-end checks on match 50569443637 (Shin-Shibuya), player bombatomica (UID 2031276436).

Ground truth from the RivalsData web viewer: deaths at 03:33, 03:51, 04:14, 05:14, 06:14,
08:56 and an ultimate at 05:55.
"""

import csv
import json
import tempfile
import unittest
from pathlib import Path

from rivals_replay.analysis import Match, analyze
from rivals_replay.cli import main
from rivals_replay.rrv3 import Kind, read_chunk_file
from rivals_replay.source import from_folder

DATA = Path(__file__).parent / "data" / "50569443637"
UID = "2031276436"
EXPECTED_DEATHS = ["03:33", "03:51", "04:14", "05:14", "06:14", "08:56"]


def _secs(clock):
    m, s = clock.split(":")
    return int(m) * 60 + int(s)


class ExampleMatch(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.match = Match(from_folder(DATA, cache=DATA))  # offline, read-only
        cls.player = cls.match.find_player("bombatomica")
        cls.report = analyze(cls.match, cls.player, interval=1.0)

    def test_chunk_header_and_sections(self):
        chunk = read_chunk_file(min(DATA.glob("00023.*.v3.gz")))
        self.assertEqual((chunk.version, chunk.start_s, chunk.end_s), (4, 345.0, 360.0))
        secs = chunk.by_player()[self.player.index]
        t = secs[Kind.POS_T].values()
        self.assertEqual(len(t), len(secs[Kind.POS_X].values()))
        self.assertEqual(t, sorted(t))
        # chunks overlap their neighbours by a few seconds (merged by time downstream)
        self.assertTrue(330.0 <= t[0] <= 345.0)
        self.assertTrue(359.0 <= t[-1] <= 361.0)
        self.assertIsInstance(chunk.json(), dict)

    def test_player_lookup_by_name_and_uid(self):
        self.assertIs(self.match.find_player(UID), self.player)
        self.assertIs(self.match.find_player("BOMBATOMICA"), self.player)
        with self.assertRaises(KeyError):
            self.match.find_player("nobody")

    def test_deaths_match_viewer(self):
        deaths = self.report["deaths"]
        self.assertEqual(len(deaths), len(EXPECTED_DEATHS))
        for d, want in zip(deaths, EXPECTED_DEATHS):
            self.assertAlmostEqual(d["time_s"], _secs(want), delta=1.0)
            self.assertTrue(d["killer_name"])
            self.assertNotEqual(d["killer_uid"], UID)
            self.assertIsNotNone(d["position"])
            self.assertIsNotNone(d["nearest_teammate_m"])
            self.assertGreaterEqual(d["nearest_teammate_m"], 0)
        self.assertEqual([d["killer_name"] for d in deaths],
                         ["tungtung._.", "POT4S", "ahmoseII", "tungtung._.", "ahmoseII", "Il chief"])

    def test_ult_usage_and_charge(self):
        ults = self.report["ult_usage"]
        self.assertEqual(len(ults), 1)
        self.assertAlmostEqual(ults[0]["start_s"], _secs("05:55"), delta=1.0)
        self.assertEqual(ults[0]["hero"], "Scarlet Witch")
        self.assertEqual(ults[0]["charge_before"], 100.0)
        charge = {round(c["time_s"], 1): c["charge"] for c in self.report["ult_charge"]}
        self.assertEqual(charge[355.2], 0.0)  # spent at the ult
        self.assertTrue(all(0 <= c["charge"] <= 100 for c in self.report["ult_charge"]))

    def test_timeline_alive_positions_and_centroid(self):
        rows = {r["time_s"]: r for r in self.report["timeline"]}
        self.assertEqual(len(rows), int(self.match.duration) + 1)
        alive, dead = rows[210.0], rows[215.0]
        self.assertTrue(alive["alive"])
        self.assertIsNotNone(alive["x"])
        self.assertIsNotNone(alive["distance_to_team_centroid_m"])
        self.assertFalse(dead["alive"])
        self.assertIsNone(dead["x"])
        self.assertTrue(rows[224.0]["alive"])  # revived at 223.1
        # Map image coordinates come from maps_data.json and must fall inside the image.
        w, h = self.report["match"]["map"]["image_size"]
        self.assertTrue(0 <= alive["px"] <= w and 0 <= alive["py"] <= h)

    def test_live_intervals_and_hero_time(self):
        live = [(round(a), round(b)) for a, b in self.match.live]
        self.assertEqual(live, [(181, 421), (509, 553)])
        heroes = {h["hero"]: h["live_seconds"] for h in self.report["player"]["hero_time"]}
        self.assertEqual(set(heroes), {"Scarlet Witch", "Mister Fantastic"})
        self.assertAlmostEqual(heroes["Scarlet Witch"], 240.1, delta=0.5)
        self.assertAlmostEqual(heroes["Mister Fantastic"], 44.3, delta=0.5)

    def test_death_without_revival_record_ends_after_respawn(self):
        thomas = self.match.find_player("Thomas hagen")  # died at 221.8 s, no revival recorded
        self.assertFalse(thomas.alive_at(225.0))
        self.assertTrue(thomas.alive_at(235.0))

    def test_ahead_of_team_and_team_spacing(self):
        deaths = self.report["deaths"]
        # 03:51 he died behind his team; 06:14 far in front of it.
        self.assertLess(deaths[1]["ahead_of_team_m"], 0)
        self.assertGreater(deaths[4]["ahead_of_team_m"], 20)
        spacing = self.report["team_spacing"]
        self.assertEqual(len(spacing), 6)
        self.assertTrue(spacing[0]["is_player"])
        for row in spacing:  # everyone is sampled for most of the ~284 s of live play
            self.assertGreater(row["seconds_sampled"], 150, row["name"])
            self.assertIsNotNone(row["avg_distance_to_team_centroid_m"])
        # Deaths without a revival record (e.g. Thomas hagen, XIV) still have their 15 s respawn walk excluded.
        by_name = {r["name"]: r for r in spacing}
        self.assertLess(by_name["XIV"]["avg_distance_excl_respawn_walk_m"], 20.0)
        self.assertLess(by_name["Thomas hagen"]["avg_distance_excl_respawn_walk_m"], 13.8)

    def test_cli_writes_json_and_csv(self):
        with tempfile.TemporaryDirectory() as out:
            rc = main([str(DATA), "--player", UID, "--out", out, "--cache-dir", out, "--interval", "5"])
            self.assertEqual(rc, 0)
            folder = Path(out) / "50569443637_bombatomica"
            report = json.loads((folder / "report.json").read_text())
            self.assertEqual(report["summary"]["deaths"], 6)
            sb = report["player"]["scoreboard"]
            self.assertEqual((sb["kills"], sb["deaths"], sb["final_blows"]), (2, 6, 2))
            self.assertEqual(sb["final_blows"], report["summary"]["kills"])  # kill feed = final blows
            self.assertIsNone(sb["assists"])  # no assists track for him in this replay
            self.assertTrue(all("scoreboard" in q for q in report["teammates"] + report["enemies"]))
            res = report["result"]
            self.assertEqual((res["outcome"], res["rounds_won"], res["rounds_lost"]), ("loss", 0, 2))
            self.assertEqual([(r["team_battle_side"], r["winner_battle_side"]) for r in res["rounds"]], [(0, 1), (1, 0)])
            self.assertEqual(len(report["match"]["decoder_warnings"]), 4)
            with open(folder / "deaths.csv") as f:
                rows = list(csv.DictReader(f))
            self.assertEqual(len(rows), 6)
            self.assertIn("nearest_teammate_m", rows[0])
            self.assertNotIn("killer_position", rows[0])
            with open(folder / "team_spacing.csv") as f:
                sp_rows = {r["name"]: r for r in csv.DictReader(f)}
            self.assertIn("heroes", sp_rows["XIV"])
            self.assertNotIn("heroes_x", sp_rows["XIV"])
            self.assertIn("Nightcrawler", sp_rows["XIV"]["heroes"])
            for name in ("timeline", "kills", "ult_usage", "ult_charge", "team_spacing", "positions_raw"):
                self.assertTrue((folder / f"{name}.csv").exists(), name)


if __name__ == "__main__":
    unittest.main()
