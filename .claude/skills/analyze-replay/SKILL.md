---
name: analyze-replay
description: Run the rivals-replay CLI on a RivalsData CDN URL, a match ID with session token, or a local replay folder to list players or extract report.json and CSVs. Use when asked to fetch, parse, or inspect a Marvel Rivals replay from RivalsData.
---

# Analyze Replay

Pure-stdlib Python >= 3.10 CLI (`rivals_replay`). Run from the repo root. See `README.md` for full conventions and column details.

## 1. Identify the source

| Source | Example | Auth | Cache location |
| --- | --- | --- | --- |
| CDN folder URL (or `manifest.json`) | `https://cdn.rivalsdata.com/replays/7d/<32hex>/` | None | `~/.cache/rivals-replay/cdn/<key>/` |
| Local folder (or `manifest.json[.gz]`) | `tests/data/50569443637` | None (offline) | None (reads folder directly) |
| Match ID (6-20 digits) | `50569443637` | `--token` or `RIVALSDATA_TOKEN` | `~/.cache/rivals-replay/match/<id>/` |

- **Match ID auth**: requires the user's RivalsData JWT (`localStorage["rivals.auth.jwt.v2"]` on `rivalsdata.com`, optional `--cookie` / `RIVALSDATA_COOKIE`). First fetch calls `POST /replays/prepare` and counts against the account's daily limit; cached runs make no requests.
- **No token?**: never fabricate or bypass auth. Ask the user for `--token` or have them copy the CDN folder / `manifest.json` URL from the browser network tab.
- `/replays/7d/` CDN URLs expire after ~7 days; keep the cache directory if you plan to revisit a match.

## 2. Run the CLI

```sh
# List players (shows camp, UID, name, map, mode, duration)
python3 -m rivals_replay <source>

# Extract report.json and CSVs for one player (case-insensitive name or UID)
python3 -m rivals_replay <source> -p <player> -o out
```

Useful flags:
- `-o, --out <dir>` — output parent directory (default `./out`)
- `-i, --interval <sec>` — timeline sampling step in seconds (default `1.0`)
- `--cache-dir <dir>` — override cache root (default `$XDG_CACHE_HOME/rivals-replay` or `~/.cache/rivals-replay`)
- `--refresh` — re-fetch `manifest.json` instead of using the cached copy
- `--no-raw` — omit `positions_raw` (~20 Hz) from JSON and CSV

## 3. Locate and read outputs

Outputs are written to `<out>/<label>_<player>/` (sanitized folder name):

- `report.json` — primary machine-readable output: `match`, `player` (`scoreboard`, `hero_timeline`, `hero_time`, `hero_totals`, `loki_copies`), `result`, `live_intervals`, `team_spacing`, `teammates`, `enemies` (each with `scoreboard`), `summary`, `deaths`, `kills`, `ult_usage`, `timeline`, `ult_charge`, and `positions_raw` (unless `--no-raw`).
- `deaths.csv`, `kills.csv`, `ult_usage.csv`, `team_spacing.csv` — compact per-event / per-teammate tables.
- `timeline.csv`, `ult_charge.csv`, `positions_raw.csv` — dense time series (inspect selectively; `positions_raw.csv` can have thousands of rows).

Key conventions (full list in `README.md`):
- Times are seconds from replay start; `clock` is `mm:ss` matching the web viewer.
- Coordinates are Unreal centimetres; all `*_m` distances and `ahead_of_team_m` are horizontal (x/y) in metres.
- `team_spacing` and `summary.avg_distance_to_team_centroid_m` cover **live** (`MatchState == 4`) and **alive** time only.
- `kills` / `summary.kills` come from kill-feed events (final blows), not scoreboard kills; scoreboard values are in `player.scoreboard` / `summary.scoreboard`. `result` holds the inferred win/loss and rounds; `match.decoder_warnings` the manifest warnings.
- For a full coaching write-up from `report.json`, follow the `coaching-summary` skill.
