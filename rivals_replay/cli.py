"""Command line: ``python -m rivals_replay SOURCE --player NAME_OR_UID``."""

from __future__ import annotations

import argparse
import csv
import json
import os
import sys
from pathlib import Path

from .analysis import Match, analyze
from .source import SourceError, default_cache_dir, resolve

CSV_TABLES = {
    "timeline": "timeline",
    "deaths": "deaths",
    "kills": "kills",
    "ult_usage": "ult_usage",
    "ult_charge": "ult_charge",
    "team_spacing": "team_spacing",
    "positions_raw": "positions_raw",
}


def _is_coords(v) -> bool:
    return (
        isinstance(v, (list, tuple))
        and 1 <= len(v) <= 3
        and all(isinstance(x, (int, float)) and not isinstance(x, bool) for x in v)
    )


def _flat(row: dict) -> tuple[dict, set[str]]:
    out = {}
    expanded: set[str] = set()
    for k, v in row.items():
        if isinstance(v, dict):
            expanded.add(k)
            for kk, vv in v.items():
                out[f"{k}_{kk}"] = vv
        elif _is_coords(v):
            expanded.add(k)
            for kk, vv in zip(("x", "y", "z"), v):
                out[f"{k}_{kk}"] = vv
        elif isinstance(v, (list, tuple)):
            out[k] = ", ".join(str(x) for x in v)
        else:
            out[k] = v
    return out, expanded


def write_csv(path: Path, rows: list[dict]) -> None:
    pairs = [_flat(r) for r in rows]
    expanded = set().union(*(e for _, e in pairs)) if pairs else set()
    flat = [{k: v for k, v in r.items() if k not in expanded} for r, _ in pairs]
    cols: list[str] = []
    for r in flat:
        cols += [c for c in r if c not in cols]
    with open(path, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=cols)
        w.writeheader()
        w.writerows(flat)


def _safe(s: str) -> str:
    return "".join(c if c.isalnum() or c in "-_." else "_" for c in s)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="rivals-replay",
        description="Extract per-player data (positions, deaths, ult charge, team spacing) from a RivalsData replay.")
    ap.add_argument("source", help="match ID (needs --token), CDN replay folder URL, or local folder with manifest.json + chunks")
    ap.add_argument("-p", "--player", help="player name or UID (omit to list the players)")
    ap.add_argument("-o", "--out", default="out", help="output directory (default: ./out)")
    ap.add_argument("-i", "--interval", type=float, default=1.0, help="timeline sample interval in seconds (default 1.0)")
    ap.add_argument("--token", default=os.environ.get("RIVALSDATA_TOKEN"),
                    help="RivalsData session JWT (localStorage 'rivals.auth.jwt.v2'); env RIVALSDATA_TOKEN")
    ap.add_argument("--cookie", default=os.environ.get("RIVALSDATA_COOKIE"), help="optional Cookie header for the API")
    ap.add_argument("--cache-dir", type=Path, default=default_cache_dir(), help="download cache (default ~/.cache/rivals-replay)")
    ap.add_argument("--refresh", action="store_true", help="re-fetch the manifest instead of using the cached one")
    ap.add_argument("--no-raw", action="store_true", help="leave the full-rate raw position track out of the outputs")
    args = ap.parse_args(argv)
    if args.interval <= 0:
        ap.error("--interval must be positive")

    try:
        replay = resolve(args.source, token=args.token, cookie=args.cookie, cache=args.cache_dir, refresh=args.refresh)
    except SourceError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    match = Match(replay)

    if not args.player:
        print(f"{replay.label}: {match.map_info.get('asset_name')} ({match.manifest.get('objective_mode')}), {match.duration:.0f}s")
        for p in sorted(match.players, key=lambda p: (p.camp, p.name.lower())):
            print(f"  camp {p.camp}  {p.uid:>12}  {p.name}")
        return 0
    try:
        player = match.find_player(args.player)
    except KeyError as e:
        print(f"error: {e.args[0]}", file=sys.stderr)
        return 2

    data = analyze(match, player, interval=args.interval)
    if args.no_raw:
        data.pop("positions_raw")
    out = Path(args.out) / f"{_safe(replay.label)}_{_safe(player.name)}"
    out.mkdir(parents=True, exist_ok=True)
    (out / "report.json").write_text(json.dumps(data, indent=2, ensure_ascii=False))
    for key, name in CSV_TABLES.items():
        if key in data:
            write_csv(out / f"{name}.csv", data[key])

    s = data["summary"]
    sb, res = s["scoreboard"], data["result"]
    print(f"{player.name} ({player.uid}) in {replay.label}: {res['outcome']} ({res['rounds_won']}-{res['rounds_lost']} rounds, inferred); "
          f"scoreboard K/D/A {sb['kills']}/{sb['deaths']}/{sb['assists'] if sb['assists'] is not None else '-'}, "
          f"{s['kills']} final blows in kill feed, {s['ults']} ults")
    for d in data["deaths"]:
        print(f"  death {d['clock']}  by {d['killer_name']} ({d['killer_hero']})  nearest teammate "
              f"{d['nearest_teammate']} {d['nearest_teammate_m']} m, team centroid {d['distance_to_team_centroid_m']} m")
    for u in data["ult_usage"]:
        print(f"  ult   {u['clock']}  {u['hero']}  ({u['teammates_alive']} teammates alive, "
              f"{u['distance_to_team_centroid_m']} m from team centroid)")
    print(f"wrote {out}/report.json and {', '.join(n + '.csv' for k, n in CSV_TABLES.items() if k in data)}")
    return 0
