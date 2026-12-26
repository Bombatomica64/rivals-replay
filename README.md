<img src="assets/icon.svg" width="64" height="64" alt="">

# rivals-replay

Pulls per-player coaching data out of [RivalsData](https://rivalsdata.com) Marvel Rivals replays:
positions over time, deaths (killer, position, distance to the nearest teammate), ult charge and ult
usage, and team centroid / spacing. Output is one JSON report plus CSV tables.

Standard library only (Python 3.15), nothing to install for a source checkout.

It also decodes a [Rivals Vision](https://rivalsvision.com) RVREC replay record you already saved.
The original RivalsData usage, output conventions, and reverse-engineered format notes are unchanged
below: [Usage](#usage), [Output](#output), [The replay format](#the-replay-format), [Known gaps](#known-gaps).

## Getting started

Requirements: Python 3.15 and [uv](https://docs.astral.sh/uv/). No third-party runtime packages.

```sh
git clone https://github.com/Bombatomica64/rivals-replay.git
cd rivals-replay
uv sync
```

`uv sync` creates `.venv` and installs the `rivals-replay` command into it. Run commands with `uv run`.

pip still works as a fallback:

```sh
python3.15 -m pip install -e .
```

From the repo root, `python3.15 -m rivals_replay` also works with nothing installed.

### Quickstart

RivalsData, using the offline sample folder in this repo:

```sh
uv run rivals-replay tests/data/*
uv run rivals-replay tests/data/* -p "Exact Player Name" -o out
```

The first command lists camps, UIDs, and names. Copy a name or UID from that list into the second command.

Rivals Vision, using a record file you saved yourself:

```sh
uv run rivals-replay path/to/record.rvrec
uv run rivals-replay path/to/record.rvrec -o decoded
```

The first command lists members and prints the manifest summary. The second writes the decoded members under `decoded/`.

### Example output

Listing a RivalsData replay:

```
replay-folder: MapAsset (mode), 564s
  camp 1    1000000001  PlayerOne
  camp 2    1000000002  PlayerTwo
```

A one-player report ends with a short summary, then writes files under `out/`:

```
PlayerTwo (1000000002) in replay-folder: loss (0-2 rounds, inferred); scoreboard K/D/A 2/6/-, 2 final blows in kill feed, 1 ults
  death 03:33  by Opponent (Hero)  nearest teammate Ally 2.32 m, team centroid 3.68 m
  ult   05:55  Hero  (5 teammates alive, 7.37 m from team centroid)
wrote out/replay-folder_PlayerTwo/report.json and timeline.csv, deaths.csv, kills.csv, ult_usage.csv, ult_charge.csv, team_spacing.csv, positions_raw.csv
```

This tool does not log into either site for you. Per-player `report.json` / CSV coaching output is produced from RivalsData replays. An RVREC file can be listed and extracted; it is not converted into that coaching report.

## Rivals Vision

Open the match on [rivalsvision.com](https://rivalsvision.com), use **Watch replay**, and save the replay record file the page loads (for example from the browser DevTools Network tab). Pass that file to the CLI. This tool does not download records from Rivals Vision.

A record starts with magic `RVREC`. Members are stored as `identity`, `gzip`, or `rva1`. Typical members: `manifest.json`, a tracks binary, `actions.json`, and optional `geometry-*.json` files.

```sh
uv run rivals-replay record.rvrec
uv run rivals-replay record.rvrec -o decoded
```

`--player` remains the RivalsData coaching-report flag. The existing analysis code expects a RivalsData manifest and `RRV3` chunks, so it is not run on decoded RVREC data.

## Usage

```sh
# list the players of a replay
python -m rivals_replay <source>

# report for one player (name, case-insensitive, or UID)
python -m rivals_replay <source> --player bombatomica
python -m rivals_replay <source> -p 2031276436 -o out --interval 0.5
```

`<source>` is one of:

| source | example | auth |
| --- | --- | --- |
| CDN replay folder (or its `manifest.json`) | `https://cdn.rivalsdata.com/replays/7d/bc9a170166a441918f8608df485721f8/` | none |
| local folder holding `manifest.json` (or `.json.gz`) and the `*.v3.gz` chunks | `tests/data/50569443637` | none, offline |
| match ID / replay code | `50569443637` | `--token` (see below) |

**Match ID mode needs a logged-in session.** `POST https://api.rivalsdata.com/replays/prepare` answers
403 without one, and the viewer itself requires an account with replay access (premium/special/admin
or an invite). To use it, copy the JWT the site keeps in `localStorage["rivals.auth.jwt.v2"]` (DevTools →
Application → Local Storage → `https://rivalsdata.com`) and pass it with `--token` or `RIVALSDATA_TOKEN`.
The tool sends it as `Authorization: Bearer …`, as the viewer does, follows the progress event
stream until the job is `ready`, then downloads the manifest and chunks. Preparing a replay counts
against the account's daily replay limit; the manifest is cached afterwards, so later runs skip it.
Without a token, open the replay in the browser, copy the `manifest.json` URL from the network
tab and pass the folder URL instead.

Downloads go to `~/.cache/rivals-replay/` (`--cache-dir`), one request at a time with 0.5 s
between requests, each chunk checked against the manifest's sha256 (local folders are checked too).
A cached replay makes no requests at all; `--refresh` re-downloads the manifest and the map data.
If the match-ID event stream drops, the tool reconnects to `/replays/<job_id>/events` up to 3 times.
Network failures are reported as one-line errors. Only the files the viewer itself loads are fetched: `manifest.json`, the
`*.v3.gz` chunks and `maps/data.json`. Folders under `/replays/7d/` look like they expire
after 7 days, so keep the cache (or copy the folder) for matches you want to come back to.

### Output

`out/<match>_<player>/`:

| file | contents |
| --- | --- |
| `report.json` | everything below plus match/map info and decoder warnings, inferred result (rounds, win/loss), scoreboard stats for every player, rosters, hero timeline, summary |
| `timeline.csv` | one row per `--interval` s: alive, hero, x/y/z, map pixel px/py, ult charge, teammate centroid, teammates alive, distance to teammate centroid / nearest teammate / enemy centroid |
| `deaths.csv` | time, killer (name, uid, hero), kill_reason, position, killer position and distance, nearest teammate and distance, teammates alive, distance to teammate centroid, nearest enemy, ult charge, revive time |
| `ult_usage.csv` | start/end, hero, ability id, charge before, position, teammates/enemies alive, distance to both centroids |
| `ult_charge.csv` | every recorded change of ult charge (0–100) |
| `kills.csv` | the player's kills with victim, positions and distance |
| `team_spacing.csv` | the player and each teammate: average distance to their teammates' centroid and average `ahead_of_team_m`, over live time while alive (also without the first 15 s after each respawn) |
| `positions_raw.csv` | the full-rate position track (~20 Hz; `--no-raw` skips it) |

**Scoreboard vs kill feed.** `scoreboard` (on `player`, `summary` and each roster entry) is the final value of each
stat track in the chunks: kills, deaths, assists, final_blows, damage, damage_taken, healing, accuracy; `null` when
the replay has no track for it (assists and healing are sometimes missing). `kills` / `summary.kills` count kill-feed
entries, which are final blows only, so they match `scoreboard.final_blows`, not `scoreboard.kills`.

**Result (inferred).** `*_round_ended` / `*_match_ended` events whose source is `...FinalWinnerSide` carry the winning
battle side (0/1). The team's side in each round is read from kill-feed payloads during live play (sides swap between
rounds). `result` compares the two; the mapping is inferred, and has matched every match checked so far. The point
score is not in the replay.

Conventions:

- Times are seconds since the start of the replay; `clock` is the same value as mm:ss, which is
  what the viewer's timeline shows (03:33 = 213 s).
- Positions are Unreal world centimetres. Distances are horizontal (x/y) and in **metres**.
- "Team centroid" is the mean position of the player's **teammates, excluding the player**, that
  are alive and have a known position at that moment (`centroid_teammates` counts them;
  `teammates_alive` counts everyone alive).
- `ahead_of_team_m`: the player's position minus the team centroid, projected on the unit vector from
  the team centroid to the enemy centroid (alive enemies with a known position), in metres. Positive means
  in front of his team, toward the enemy; negative means behind it.
- "Live" time is when a round is in play (`PyLevelComponent.MatchState` = 4). Hero select, setup with
  the spawn doors closed, and the gap between rounds are excluded from the spacing averages. `hero_time`
  gives both wall-clock and live seconds per stint, `hero_totals` the sum per hero.
- Loki's ult copies another hero; the replay logs that as a hero swap. Those windows (`viewer.copies`)
  are dropped from the hero timeline and listed in `player.loki_copies` instead.
- A death counts until its recorded revival. Some deaths have no revival record; like the viewer,
  those end 10 s after the death (every recorded revival is death + 10 s).
- A position is reported only if a sample exists within 1.6 s (the viewer's own rule). In between,
  it is interpolated within one movement segment, like the viewer does. While dead the position is empty.
- `px`/`py` are pixel coordinates on the map image (`match.map.image_url`), using the
  `world_to_pixel` transform from `maps/data.json`.

### Abilities (casts and cooldowns)

If the manifest lists an abilities bundle (an "abilities.bundle.gz" next to the chunks on the CDN), it is downloaded with the
chunks (public CDN, sha256 checked; a failed download only skips the ability tables) and decoded into more tables. The
bundle is the same RRV3 container as the chunks, one piece for the whole replay. See the docstring of
"rivals_replay/abilities.py" for the section kinds; short version, per player:

- an **ability table** (ability id per slot; ids >= 100000 are hero id * 100 + skill * 10 + variant, ids ending in 71 are the
  ultimate, 3-digit and 2000xx ids are shared actions of unknown meaning),
- **casts**: one interval (start, end) per use of an ability,
- **cooldowns**: rows (start, segment end, projected end, length in s). Segments are cut at death/respawn; the projected end
  does not change, so the cooldown keeps running while dead,
- **resources** (SkillEnergy..., value over time) and **windows** (validity windows of an ability slot).

Not decoded: the second table column (one number per ability, "unknown_aux" in abilities.csv), the flag of the resource rows,
and the exact meaning of the windows. Ability names are not in the file; "rivals_replay/ability_names.py" holds the ones that
could be mapped from third-party pages, each with its source (a name inferred from a unique cooldown length is marked as such).

New outputs: "abilities.csv" (table, role, number of casts, cooldown length), "ability_casts.csv", "ability_cooldowns.csv",
"ability_resources.csv", "death_abilities.csv" (state of each regular cooldown ability at every death: ready / cooldown with
seconds left / active, i.e. cast but the cooldown row has not started), "death_ability_summary.csv" (one row per death),
"fights.csv" (see below). The report has the same tables plus "ability_summary".

Definitions (constants at the top of "abilities.py"):

- **regular cooldown ability**: a cooldown row of at least 3 s, at least 3 casts, and cooldown rows for at least half of its
  casts. Shield-break style cooldowns (rows far rarer than casts) are "cooldown_rare" and 0.5 s rows are "short_cooldown";
  neither counts as "regular". The ultimate is identified by the ability_id of the manifest's ultimate events.
- **ready / on cooldown / active** at time t: on cooldown if a cooldown row (start - 0.25 s at deaths, to the larger of
  segment end and projected end) covers t. "active" means the ability was cast at most 10 s before a cooldown row that
  starts later (e.g. an ability whose cooldown only starts when its effect ends, as observed for 106605); it is not ready.
- **fight**: damage dealt or taken by the player (the cumulative damage and damage_taken tracks) separated by at most 4 s,
  inside one live round, with at least 300 damage dealt + taken. This is a heuristic for "his" fights, not a team-fight
  detector; a tank under constant poke yields long fights.
- **entry window**: from 2 s before the first damage of the fight to 4 s after. "dump_all": at least 2 regular abilities were
  ready 2 s before the fight and all of them were cast in the entry window; "dump_2plus": at least 2 ready abilities cast in
  it. "entry_share": share of the fight's regular casts that fall in the entry window. "idle_after_entry": time after the
  entry window with no regular ability ready.

## Tests

```sh
uv sync --group dev
uv run pytest
uv run python -m unittest discover -s tests -t .
```

pip fallback for the same tests:

```sh
python3.15 -m pip install -e ".[dev]"
python3.15 -m pytest
```

`tests/data/50569443637/` holds the example match (Shin-Shibuya, 9:23): its manifest, the 38
chunks and the map entry. The tests check the decoder against what the web viewer shows for
bombatomica: deaths at 03:33, 03:51, 04:14, 05:14, 06:14 and 08:56, and the ult at 05:55.

## The replay format

Everything below was read from the viewer's JavaScript (`/assets/playback-*.js`, decoder functions
`Cr`, `Sr`, `ai`; `/assets/api-*.js` for the fetch flow; `/assets/export.worker-*.js` for Export).

### Flow

1. `POST api.rivalsdata.com/replays/prepare` with body `{"replay_code": "<match id>"}`, plus the bearer
   token and an optional `X-Initiated-By` header. The response is a `text/event-stream`; each
   `data:` line is JSON `{job_id, state: queued|running|ready|failed, map_id, stream:{manifest_url,
   available_s, duration_s}, manifest_url, …}`. Reconnect with `GET /replays/<job_id>/events`.
2. When it is ready, the manifest comes from `manifest_url` on the CDN, otherwise from
   `GET /replays/<job_id>/manifest` (auth). Chunks and bundles either sit on the CDN
   (`cdn.rivalsdata.com/replays/[7d/]<32 hex>/…`, **no auth, no cookies**) or are served by the API under
   `/replays/<job_id>/chunks/<n>` (auth) while a replay is still being prepared.

### `manifest.json` (schema_version 3)

- `players[i]`: `{uid, name, camp}`. **The index `i` is the player index used in chunks.** `camp`
  (1/2) is the team.
- `chunks[]`: `{file, url, start_s, end_s, sha256, compressed_bytes, uncompressed_bytes}`, 15 s each.
- `bundles`: `abilities`, `stats`, `match_stats`, `export` (`*.bundle.gz`).
- `timeline[]` and `viewer.events[]`: `{id, kind, time_s, payload}`. Kinds seen: `kill` (payload
  `source_uid/name/hero_id`, `target_uid/name/hero_id`, `kill_reason`, `time_ms`), `ultimate`
  (`uid, hero_id, hero_name, ability_id, start_s, end_s`), `hero_swap`, `map_load`, `sides_changed`,
  `round_changed`, and objective events (`hybrid_*`, `phase_changed`, …).
- `viewer.players[i]`: `deaths` = `[death_t, position_observed_t, x, y, z]`, `revivals` =
  `[revive_t, death_t, ok]`, `observed_heroes` = `[t, hero_id]`, `first_track_hero`.
- `viewer.intervals` (ultimate intervals), `viewer.pawn_tracks`, `viewer.copies` (Loki),
  `viewer.bbox`, `payload_routes`, `event_index`, `decode_options` (`movement_gap_s: 1.6`,
  `discontinuity_speed_cm_s: 15000`), `coordinate_units`, `yaw_convention`, `warnings`.

### Chunks: `NNNNN.<8 hex>.v3.gz`, gzip, container `RRV3`

All little-endian. A 32-byte header: `u32 magic 0x33565252 ("RRV3")`, `u32 version` (3 or 4),
`f32 start_s`, `f32 end_s`, `u32 section_count`. Then 16 bytes per section:
`u16 player`, `u16 kind`, `u8 dtype`, `u8 encoding` (v4), 2 bytes padding, `u32 offset`, `u32 count`.
`dtype` sizes are 4/8/4/1 bytes for 0/1/2/3.

Encodings in v4: `0` is raw; `1` is byte-shuffled (all first bytes, then all second bytes, …) with
delta-coded u32 (or u64 for dtype 1) values, where the accumulated bit pattern is then read as float32 or
uint32 depending on the kind; `2` is shuffled u16 angle deltas, degrees = acc·360/65536; `3` is shuffled
u32 deltas of a float32 bit pattern, widened to float64.

Section kinds, one set per player:

| kind | meaning | type |
| --- | --- | --- |
| 0–5 | position: t, x, y, z, movement segment id, pawn actor guid | f32 ×4, u32 ×2 |
| 10–14 | facing: t, yaw (deg, 0 = +X), actor, at-actor, at-segment | f32, f32, u32 ×3 |
| 20–23 | health: t, current, max, overhealth | f32, f64 ×3 |
| 30–31 | ult energy: t, value (already 0–100) | f32, f64 |
| 40 + 2k / 41 + 2k | stat k: t / value, k = kills, deaths, assists, final_blows, damage, damage_taken, healing, accuracy | f64 |
| 100 | per-chunk JSON (one per chunk, dtype 3): objective states, payload samples, escort distances, hybrid scores | utf-8 bytes |

Each chunk repeats a couple of seconds of samples from its neighbours, so tracks are merged and
de-duplicated by time.

### The viewer's Export button

Export runs `export.worker-*.js` over `export.bundle.gz` and saves `replay-<code>.json` (version 2):
`players`, `events` (kills, ults, hero swaps, objectives), `scoreboard`, `positions` (x, y, facing),
`ultimates` (percent) and `objectives`, all sampled **every 5 s**. `export.bundle` and
`stats.bundle` are sequences of `u32 length` + protobuf records carrying JSON payloads, one per chunk.
This tool reads the chunks instead, which have ~20 Hz positions and every ult-charge change, so it
does not decode the export bundle.

## Known gaps

- The `stats`/`export` bundles are not parsed. The abilities bundle is, but its second table column, the resource flag,
  the validity windows' exact meaning, and ability names (only a few ids are mapped, see Abilities) are not known.
- `kill_reason` is passed through raw (values seen: 1, 65, 129); its bit meanings are unknown.
- Some stretches have no position samples. For bombatomica: 421.9–480.6 s is the gap between rounds
  (round 1 ends at 421.2 s, round 2 setup, hero swap at 480.6 s); 355.4–359.9 s, straight after the
  Scarlet Witch ult, is a live gap followed by a new movement segment about 27 m away. Those rows have
  an empty position, as in the viewer.
- Right after the ult, charge reads 0 → 0.3 → 50. That is what the replay holds; the jump to 50 is
  probably a game mechanic, not checked.
- The manifest's own `warnings` say the upstream decoder is "best-effort"; the tool reports what
  RivalsData decoded and does not fill gaps.
- Rivals Vision support lists, decodes, and extracts RVREC members. There is no per-player coaching
  report for RVREC files yet.

## License

Apache License 2.0. See [LICENSE](LICENSE).
