---
name: replay-format
description: Reference for the RivalsData RRV3 binary chunk format, manifest.json (schema_version 3), and fetch/bundle layout. Use when extending rrv3.py, source.py, or analysis.py, adding support for stats/health/facing/chunk JSON/unparsed bundles, or debugging decode issues.
---

# RivalsData Replay Format (RRV3 + Manifest v3)

Derived from the RivalsData web viewer (`playback-*.js` functions `Cr`/`Sr`/`ai`, `api-*.js`, `export.worker-*.js`) and implemented in `rivals_replay/rrv3.py` and `rivals_replay/source.py`. See `README.md` ("The replay format") for background and API flow details.

## 1. Binary chunks (`NNNNN.<8hex>.v3.gz`)

Gzip-compressed, all little-endian. Read via `rivals_replay.rrv3.read_chunk_file(path)` / `decode_chunk(buf)`.

### Header (32 bytes)
| Offset | Type | Field |
| --- | --- | --- |
| 0 | `u32` | `magic = 0x33565252` (`"RRV3"`) |
| 4 | `u32` | `version`: `3` (raw sections) or `4` (encoded sections) |
| 8 | `f32` | `start_s` |
| 12 | `f32` | `end_s` |
| 16 | `u32` | `section_count` (`N`) |
| 20..31 | — | padding |

### Section table (`N x 16` bytes, starting at offset 32)
| Offset | Type | Field |
| --- | --- | --- |
| 0 | `u16` | `player` — index into `manifest["players"]` |
| 2 | `u16` | `kind` — see `Kind` in `rivals_replay/rrv3.py` |
| 4 | `u8` | `dtype` — base element sizes `(4, 8, 4, 1)` for `0, 1, 2, 3` |
| 5 | `u8` | `encoding` — `0` in v3; `0..3` in v4 |
| 6..7 | — | padding |
| 8 | `u32` | `offset` (8-byte aligned) |
| 12 | `u32` | `count` (elements; bytes for `dtype == 3`) |

### v4 encodings (`rrv3._decode_section`)
- `0`: raw little-endian values (`dtype` 0..3).
- `1`: byte-shuffled (all byte-0s, then byte-1s, ...) + unsigned delta-coded (`u32` for `dtype` 0/2, `u64` for `dtype` 1). Accumulated bit pattern is reinterpreted as `f32`, `u32`, or `f64` per kind/dtype.
- `2` (`dtype == 0`): byte-shuffled `u16` deltas of an angle; `degrees = acc * 360 / 65536` (`f32`).
- `3` (`dtype == 1`): byte-shuffled `u32` deltas of an `f32` bit pattern, widened to `f64`.

### Section kinds (`rrv3.Kind`)
| Kind | Meaning | Decoded type | Used by `analysis.py`? |
| --- | --- | --- | --- |
| `0–5` | Position: `t, x, y, z, segment, actor` | `f32 x4`, `u32 x2` | Yes |
| `10–14` | Facing: `t, yaw` (deg, 0=+X), `actor, at_actor, at_segment` | `f32 x2`, `u32 x3` | No |
| `20–23` | Vitals: `t, current, max, overhealth` | `f32`, `f64 x3` | No |
| `30–31` | Ult energy: `t, value` (0–100) | `f32`, `f64` | Yes |
| `40+2k / 41+2k` | Stat `k` `t / value`, `k=0..7`: `kills, deaths, assists, final_blows, damage, damage_taken, healing, accuracy` | `f64` | No |
| `100` | Per-chunk JSON (`dtype == 3`, `Chunk.json()`): `control_states`, `escort_distances`, `escort_states`, `hybrid_scores`, `hybrid_states`, `payload_samples` | UTF-8 JSON | No |

### Decoder caveats when extending
- Consecutive 15 s chunks overlap by a few seconds; merge tracks monotonically by timestamp (`analysis._merge`).
- `Section.values()` uses `_UINT32` / `_FLOAT32` whitelists; unknown kinds with `dtype == 2` currently fall back to `f32` (`"f"`), so add any new `u32` kinds to `_UINT32`.
- `Chunk.by_player()` excludes `Kind.JSON` and keys by `(player, kind)` (overwriting duplicates if a container has multiple sections of the same kind per player).

## 2. Manifest schema (`manifest.json`, `schema_version == 3`)

- `players[i]`: `{uid, name, camp}` (`camp` is `1` or `2`; index `i` is the chunk `player` index and must match `viewer.players[i].uid`).
- `chunks[]`: `{file, url, start_s, end_s, sha256, compressed_bytes, uncompressed_bytes}`.
- `timeline[]`, `viewer.events[]`, `viewer.intervals[]`: `{id, kind, time_s, payload}` — merged and deduplicated by `id`. Common kinds: `kill`, `ultimate`, `hero_swap`, `map_load`, `phase_changed` (`PyLevelComponent.MatchState`: 2=hero select, 3=setup, 4=live, 5+=round end), `sides_changed`, `round_changed`, `loki_copy`, and mode objective events (`hybrid_*`, `initial_point_captured`, `round_winner_changed`).
- `viewer.players[i]`: `deaths` (`[death_t, pos_obs_t, x, y, z]`), `revivals` (`[revive_t, death_t, ok]`), `observed_heroes` (`[t, hero_id]`), `first_track_hero`.
- Other notable fields: `viewer.side_observations` (`[t, switched]`), `viewer.copies` (Loki copies), `viewer.pawn_tracks`, `viewer.bbox`, `decode_options` (`movement_gap_s: 1.6`, `discontinuity_speed_cm_s: 15000`), `payload_routes`, `bundles`, `warnings`.

## 3. Fetch flow & unparsed bundles

- **CDN** (`cdn.rivalsdata.com/replays/[7d/]<32hex>/...` and `/maps/data.json`): unauthenticated GETs; `source.py` spaces requests by `0.5 s` and verifies chunk sha256 on download and when reading a local folder.
- **API** (`api.rivalsdata.com/replays/prepare`): authenticated Bearer JWT + SSE `text/event-stream` (`queued` -> `running` -> `ready`/`failed`), returning either a CDN `manifest_url` or `/replays/<job_id>/manifest` (and `/replays/<job_id>/chunks/<n>` while live).
- **Unparsed bundles** (`manifest["bundles"]`):
  - `abilities.bundle.gz`: same `RRV3` container, kinds `0–43` (cooldowns / per-ability activity).
  - `stats.bundle.gz` and `export.bundle.gz`: sequence of `u32` length + protobuf records carrying per-chunk JSON (5 s export cadence).
