<img src="assets/icon.svg" width="64" height="64" alt="">

# rivals-replay

Parse Marvel Rivals replays from [RivalsData](https://rivalsdata.com) into per-player coaching JSON/CSV, and decode [Rivals Vision](https://rivalsvision.com) RVREC replay records.

## What it does

- **RivalsData:** download or open a replay, then write positions, deaths, ult charge/usage, kills, and team spacing for one player (`report.json` plus CSV tables).
- **Rivals Vision:** open a replay record file you already saved, list its members, print a manifest summary, and extract decoded files (`identity`, `gzip`, `rva1`).

It does **not** log into either site for you, scrape Rivals Vision, or turn an RVREC file into the RivalsData coaching report. Ability/stats/export bundles from RivalsData are not parsed.

## Requirements

- Python 3.10 or newer
- No third-party runtime packages

## Install

```sh
git clone https://github.com/Bombatomica64/rivals-replay.git
cd rivals-replay
python3 -m pip install -e .
```

With [uv](https://docs.astral.sh/uv/):

```sh
uv pip install -e .
```

That puts a `rivals-replay` command on your PATH. From the repo root you can also run `python3 -m rivals_replay` without installing.

## Quickstart

RivalsData, using the offline sample folder shipped in this repo:

```sh
rivals-replay tests/data/*
rivals-replay tests/data/* -p "Exact Player Name" -o out
```

The first command lists camps, UIDs, and names. Copy a name (or UID) from that list into the second command.

Rivals Vision, using a record file you saved yourself:

```sh
rivals-replay path/to/record.rvrec
rivals-replay path/to/record.rvrec -o decoded
```

The first command lists members and prints the manifest summary. The second writes the decoded members under `decoded/`.

### Example output

Listing a RivalsData replay:

```
replay-folder: MapAsset (mode), 564s
  camp 1    1000000001  PlayerOne
  camp 2    1000000002  PlayerTwo
```

A one-player report ends with a short summary, then writes files:

```
PlayerTwo (1000000002) in replay-folder: loss (0-2 rounds, inferred); scoreboard K/D/A 2/6/-, 2 final blows in kill feed, 1 ults
  death 03:33  by Opponent (Hero)  nearest teammate Ally 2.32 m, team centroid 3.68 m
  ult   05:55  Hero  (5 teammates alive, 7.37 m from team centroid)
wrote out/replay-folder_PlayerTwo/report.json and timeline.csv, deaths.csv, kills.csv, ult_usage.csv, ult_charge.csv, team_spacing.csv, positions_raw.csv
```

## Input sources

| source | example | auth |
| --- | --- | --- |
| RivalsData CDN folder (or its `manifest.json`) | `https://cdn.rivalsdata.com/replays/7d/<32 hex>/` | none |
| local RivalsData folder with `manifest.json` (or `.json.gz`) and `*.v3.gz` chunks | `tests/data/*` | none, offline |
| RivalsData match ID | `12345678901` | `--token` or `RIVALSDATA_TOKEN` |
| Rivals Vision RVREC record file | `path/to/record.rvrec` | none (local file) |

**RivalsData match ID.** Preparing a replay needs a logged-in session with replay access. Copy the JWT from `localStorage["rivals.auth.jwt.v2"]` on rivalsdata.com (DevTools → Application → Local Storage) and pass `--token`, or set `RIVALSDATA_TOKEN`. Without a token, open the replay in the browser, copy the CDN folder or `manifest.json` URL from the Network tab, and pass that URL instead. Preparing a match counts against the account's daily replay limit. Downloads are cached under `~/.cache/rivals-replay/` (`--cache-dir`). CDN folders under `/replays/7d/` expire after about 7 days.

**Rivals Vision.** Open the match on [rivalsvision.com](https://rivalsvision.com), use **Watch replay**, and save the replay record file the page loads (for example from the browser DevTools Network tab). Pass that file to the CLI. This tool does not download records from Rivals Vision.

## RivalsData output

`out/<match>_<player>/`:

| file | contents |
| --- | --- |
| `report.json` | match/map info, inferred result, scoreboard, rosters, hero timeline, deaths, kills, ults, spacing, timeline |
| `timeline.csv` | one row per `--interval` seconds |
| `deaths.csv` | each death: time, killer, position, nearest teammate, ult charge |
| `ult_usage.csv` | each ult: start/end, hero, charge before, spacing |
| `ult_charge.csv` | every recorded ult-charge change (0–100) |
| `kills.csv` | kill-feed final blows |
| `team_spacing.csv` | average distance to the teammate centroid while live and alive |
| `positions_raw.csv` | full-rate positions (~20 Hz); skip with `--no-raw` |

Times are seconds from replay start; `clock` is `mm:ss`. Positions are Unreal centimetres. Distances ending in `_m` are horizontal metres. Scoreboard stats come from the replay tracks; `summary.kills` counts kill-feed final blows, which match `scoreboard.final_blows`, not `scoreboard.kills`. Win/loss is inferred from round-winner events.

Useful flags: `-i` / `--interval` (default `1.0`), `--refresh`, `--cache-dir`, `--no-raw`. `rivals-replay --help` lists the rest.

## Rivals Vision records

A record starts with magic `RVREC`. Members are stored as `identity`, `gzip`, or `rva1`. Typical members: `manifest.json`, a tracks binary, `actions.json`, and optional `geometry-*.json` files.

```sh
rivals-replay record.rvrec           # list members + manifest summary
rivals-replay record.rvrec -o decoded
```

`--player` is only for RivalsData coaching reports. The existing analysis code expects a RivalsData manifest and `RRV3` chunks, so it is not run on decoded RVREC data.

## Tests

```sh
python3 -m pip install -e ".[dev]"
python3 -m pytest
```

The older runner still works: `python3 -m unittest discover -s tests -t .`

RivalsData tests use the bundled sample under `tests/data/`. RVREC tests build a tiny synthetic record in the test itself.

## Known limitations

- RivalsData `abilities`, `stats`, and `export` bundles are not parsed.
- `kill_reason` is passed through as a raw integer.
- Positions are reported only when a sample exists within 1.6 s; otherwise the coordinate is empty.
- The upstream RivalsData decoder is best-effort; this tool reports what the replay contains and does not fill gaps.
- Rivals Vision support stops at listing, decoding, and extracting. There is no per-player coaching report for RVREC files yet.
