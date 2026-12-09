---
name: coaching-summary
description: Turn a rivals-replay report.json (plus the replay manifest and chunk stat tracks) into the standard Marvel Rivals coaching report with match overview, death/ult/spacing tables, death aggregates, and caveats. Use when summarizing or coaching a player's match after running rivals-replay.
---

# Coaching Summary

Build the standard coaching report from `<out>/<label>_<player>/report.json`. Metric definitions live in `README.md`; do not invent data not present in the replay.

## Inputs beyond `report.json`

Three required coaching items are not currently copied into `report.json` and should be read from the replay's local or cached folder (`~/.cache/rivals-replay/{cdn,match}/<key>/` or the local source folder) when available:
1. **Match result & decoder warnings**: `manifest.json` (or `manifest.json.gz`).
2. **Scoreboard K/D/A & damage/healing**: RRV3 chunk stat tracks (`Kind.STAT_T = 40..55`, `STAT_NAMES` in `rivals_replay/rrv3.py`), read with `read_chunk_file`.

If the raw replay folder is unavailable, note that explicitly and omit only those items.

## Report structure

### 1. Match overview
- **Map & mode**: `match.map.catalog_name` / `asset_name` (`map_id`), `match.objective_mode`.
- **Duration & live play**: `match.duration` (`duration_s`), each `live_intervals` entry (`start`–`end`), and total live seconds.
- **Hero time**: from `player.hero_time` (`hero`, `from`–`to`, `seconds`, `live_seconds`). Note `hero_time` is per-stint (a hero played twice appears twice — sum `live_seconds` per hero; watch for brief Loki-copy stints if the player played Loki).
- **Result (inferred)**:
  - Check manifest `timeline`/`viewer.events` for `*_match_ended` / `*_round_ended` events whose `payload.source` ends with `.FinalWinnerSide` (`payload.team` is `"red"`/`"blue"`), plus `sides_changed` (`BattleSideSwitched`) and `viewer.side_observations`.
  - Because `players[]` only stores `camp` (`1`/`2`) and not initial battle side, infer which battle side (`red`/`blue`) belongs to `player.camp` at match end using round-start spawn/objective positions, chunk JSON (`hybrid_states`/`escort_states`), and cross-checking team deaths/scores. Always mark the win/loss result as **inferred**.
- **K/D/A vs final blows**:
  - `report.json` `summary.kills` and `kills` come from kill-feed events and count **final blows**, not Marvel Rivals scoreboard KOs.
  - Read final chunk stat-track values (`kills`, `deaths`, `assists`, `final_blows`, `damage`, `damage_taken`, `healing`, `accuracy`) per player from `Kind.STAT_T + 2k / 41 + 2k` and report scoreboard K/D/A alongside kill-feed final blows.

### 2. Per-death table (`deaths`)
Include one row per death:
- `Time` (`clock`, e.g. `03:33`)
- `Hero` (`hero`)
- `Killer (Hero)` (`killer_name (killer_hero)`)
- `Centroid (m)` (`distance_to_team_centroid_m`)
- `Ahead (m)` (`ahead_of_team_m`; positive = ahead of teammates toward enemies, negative = behind)
- `Nearest Teammate` (`nearest_teammate (nearest_teammate_hero) @ nearest_teammate_m m`)
- `Ult %` (`ult_charge`)

### 3. Death aggregates
Compute over `deaths` (ignoring `null` values):
- Mean (and median/range if helpful) of `distance_to_team_centroid_m`, `ahead_of_team_m`, and `nearest_teammate_m` (`summary.avg_nearest_teammate_at_death_m`).
- Count of deaths ahead of team (`ahead_of_team_m > 0`) and isolated deaths (e.g. >20 m from team centroid).
- Mean / max `ult_charge` at death (call out deaths near/at 100%).
- Killer frequency breakdown.

### 4. Ultimates (`ult_usage`)
Include one row per ultimate:
- `Time` (`clock`)
- `Hero` (`hero`)
- `Charge (%)` (`charge_before`)
- `Centroid (m)` (`distance_to_team_centroid_m`)
- `Ahead (m)` (`ahead_of_team_m`)
- `Teammates Alive` (`teammates_alive`; note `centroid_teammates` if fewer had known positions)

### 5. Mean centroid distance vs teammates (`team_spacing`)
Table for the player and every teammate (live + alive time only):
- `Player` (mark target player), `Heroes` (contextualize with Vanguard/Duelist/Strategist roles in `rivals_replay/heroes.py`), `Deaths`
- `Mean Centroid (m)` (`avg_distance_to_team_centroid_m`)
- `Excl. 15 s Respawn (m)` (`avg_distance_excl_respawn_walk_m`)
- `Mean Ahead (m)` (`avg_ahead_of_team_m`)
- `Sampled / Gap (s)` (`seconds_sampled`, `seconds_alive_without_position`)

### 6. Caveats (always include)
1. **Position gaps**: report `seconds_alive_without_position` for the player (and teammates with large gaps) and identify any notable live-and-alive gaps in `timeline` (`live == true`, `alive == true`, `x == null`).
2. **Inferred result**: state clearly that the match winner is inferred from `FinalWinnerSide` + side switches/positions rather than a direct team-winner field.
3. **Decoder warnings**: quote `manifest["warnings"]` verbatim.
