---
name: coaching-summary
description: Turn a rivals-replay report.json into the standard Marvel Rivals coaching report with match overview, death/ult/spacing tables, death aggregates, and caveats. Use when summarizing or coaching a player's match after running rivals-replay.
---

# Coaching Summary

Build the standard coaching report from `<out>/<label>_<player>/report.json`. Metric definitions live in `README.md`; do not invent data not present in the replay.

## Inputs

Everything comes from `report.json`: `result` (outcome, per-round sides and winners), `player.scoreboard` and each roster entry's `scoreboard` (final stat-track values; `null` = no track in the replay), and `match.decoder_warnings`.

## Report structure

### 1. Match overview
- **Map & mode**: `match.map.catalog_name` / `asset_name` (`map_id`), `match.objective_mode`.
- **Duration & live play**: `match.duration` (`duration_s`), each `live_intervals` entry (`start`–`end`), and total live seconds.
- **Hero time**: from `player.hero_time` (`hero`, `from`–`to`, `seconds`, `live_seconds`). Note `hero_time` is per-stint (a hero played twice appears twice — sum `live_seconds` per hero; watch for brief Loki-copy stints if the player played Loki).
- **Result (inferred)**: `result.outcome` (`win`/`loss`/`unknown`) and `result.rounds_won`–`rounds_lost`; each `result.rounds[]` has `team_battle_side`, `winner_battle_side`, `won`. The point score is not in the replay. Always mark the result as **inferred**.
- **K/D/A vs final blows**: report `player.scoreboard` (`kills`/`deaths`/`assists`, `final_blows`, `damage`, `damage_taken`, `healing`) and say that `summary.kills` / `kills` are kill-feed **final blows** (should equal `scoreboard.final_blows`), not scoreboard kills. Report `null` stats as "not recorded".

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
2. **Inferred result**: state clearly that the outcome is inferred (`result.note`): `FinalWinnerSide` compared with the team's battle side from kill-feed payloads.
3. **Decoder warnings**: quote `match.decoder_warnings` verbatim.
