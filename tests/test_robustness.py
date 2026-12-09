"""Edge cases outside the happy path: Loki copies, malformed manifests, corrupt chunks, network and SSE failures."""

import copy
import io
import shutil
import tempfile
import unittest
import urllib.error
from dataclasses import replace
from pathlib import Path
from unittest import mock

from rivals_replay import source
from rivals_replay.analysis import Match, analyze
from rivals_replay.cli import write_csv
from rivals_replay.source import SourceError, from_folder

DATA = Path(__file__).parent / "data" / "50569443637"
LOKI_UID = "347957259"  # Anthony stracc: Loki, copies Cloak & Dagger 294.9-300.3 s


class Robustness(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.replay = from_folder(DATA, cache=DATA)

    def _match_with(self, edit) -> Match:
        m = copy.deepcopy(self.replay.manifest)
        edit(m)
        return Match(replace(self.replay, manifest=m))

    def test_loki_copy_is_not_a_hero_swap(self):
        match = Match(self.replay)
        loki = match.find_player(LOKI_UID)
        report = analyze(match, loki)
        heroes = [h["hero"] for h in report["player"]["hero_timeline"]]
        self.assertNotIn("Cloak & Dagger", heroes)
        self.assertEqual([c["copied_hero"] for c in report["player"]["loki_copies"]], ["Cloak & Dagger"])
        totals = {h["hero"]: h for h in report["player"]["hero_totals"]}
        self.assertEqual(len(totals), len(report["player"]["hero_totals"]))  # one row per hero
        self.assertNotIn("Cloak & Dagger", totals)

    def test_death_with_null_coordinates(self):
        def null_coords(m):
            d = m["viewer"]["players"][self.replay.manifest["players"].index(
                next(p for p in m["players"] if p["name"] == "bombatomica"))]["deaths"][0]
            d[1:] = [None, None, None, None]
        match = self._match_with(null_coords)
        report = analyze(match, match.find_player("bombatomica"))
        self.assertEqual(len(report["deaths"]), 6)  # falls back to the position track

    def test_ambiguous_name(self):
        def dup(m):
            m["players"][1]["name"] = m["players"][0]["name"]
        match = self._match_with(dup)
        with self.assertRaisesRegex(KeyError, "ambiguous"):
            match.find_player(match.players[0].name)

    def test_corrupt_chunk_in_folder(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "replay"
            shutil.copytree(DATA, folder)
            chunk = min(folder.glob("00005.*.v3.gz"))
            raw = chunk.read_bytes()
            chunk.write_bytes(raw[:100] + bytes([raw[100] ^ 0xFF]) + raw[101:])
            with self.assertRaisesRegex(SourceError, "checksum mismatch"):
                from_folder(folder, cache=folder)

    def test_empty_table_keeps_header(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "kills.csv"
            write_csv(path, [], "time_s,clock")
            self.assertEqual(path.read_text().strip(), "time_s,clock")

    def test_network_error_is_a_source_error(self):
        with mock.patch("urllib.request.urlopen", side_effect=urllib.error.URLError("no route")):
            with self.assertRaisesRegex(SourceError, "network error"):
                source._Http(verbose=False).open("https://cdn.rivalsdata.com/x")


class _Stream(io.BytesIO):
    headers = {"Content-Type": "text/event-stream"}


class Prepare(unittest.TestCase):
    JOB = "0123abcd-0123-4567-89ab-0123456789ab"

    def test_reconnects_and_reads_unterminated_last_event(self):
        first = _Stream(b'data: {"state": "queued", "job_id": "%s"}\n\n' % self.JOB.encode())
        second = _Stream(b'data: {"state": "ready", "job_id": "%s"}\n' % self.JOB.encode())  # no blank line
        http = mock.Mock()
        http.open.side_effect = [first, second]
        with mock.patch("sys.stderr", io.StringIO()):
            ev = source._prepare("50569443637", http)
        self.assertEqual(ev["state"], "ready")
        self.assertTrue(http.open.call_args_list[1].args[0].endswith(f"/replays/{self.JOB}/events"))

    def test_gives_up_without_job_id(self):
        http = mock.Mock()
        http.open.return_value = _Stream(b'data: {"state": "queued"}\n\n')
        with mock.patch("sys.stderr", io.StringIO()), self.assertRaisesRegex(SourceError, "ended before"):
            source._prepare("50569443637", http)
        self.assertEqual(http.open.call_count, 1)


if __name__ == "__main__":
    unittest.main()
