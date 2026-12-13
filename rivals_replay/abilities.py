"""Parser and analysis for abilities.bundle.gz (casts, cooldowns, ability resources) of a RivalsData replay.

The bundle is the same RRV3 container as the replay chunks (see rrv3.py), covering the whole replay in one piece. What each
section kind holds was worked out from the data; the viewer's own decoder was not available, so the meaning of the
fields below is *observed*, and the ones that could not be pinned down are said so. Per player (section 'player' =
index into manifest["players"]; one extra JSON section with player 65535 lists the resource names):

    kind  dtype  meaning
    0     u32    ability table: ability id (0xFFFFFFFF = unused slot). Index in this table is what the other kinds refer to.
    1     u32    one value per table entry; meaning NOT determined (seen: 4..64, 0xFFFFFFFF; all ultimates have 20)
    10    u32    window: table index          } validity windows of an ability slot: starts coincide with the hero /
    11    f32    window: start (s)            } respawn entries of the hero timeline, ends with round ends. The exact
    12    f32    window: end (s)              } semantics are not confirmed; they are kept only in report.json.
    20    u32    cast: table index            }
    21    f32    cast: start (s)              } one row per use of an ability: the interval it is "active"
    22    f32    cast: end (s)                }
    30    u32    cooldown: table index        }
    31    f32    cooldown: start (s)          }
    32    f32    cooldown: end of this segment (s); segments are cut at death/respawn
    33    f32    cooldown: projected end (s) (start + cooldown length); equals kind 32 unless the segment was cut
    34    f32    cooldown: length in seconds (nominal for the first segment; remaining time on continuation rows)
    40    u32    resource: index into the JSON 'resources' list (SkillEnergy, SkillEnergy2.. MaxSkillEnergy..)
    41    f32    resource: time (s)
    42    f32    resource: value
    43    u32    resource: flag, 0/1; meaning NOT determined

Ability ids: ids >= 100000 are hero_id * 100 + skill * 10 + variant (e.g. 106605 -> hero 1066, The Hood); ids ending in 71 are
the hero's ultimate (they equal the ability_id of the manifest's 'ultimate' events). 3-digit and 2000xx ids are not tied to a
hero (shared actions); their meaning is not known.
"""

from __future__ import annotations

import math
from bisect import bisect_right
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path

import struct

from .ability_names import ability_name, ability_name_source
from .heroes import HEROES, hero_name
from .rrv3 import ChunkError, read_chunk_file

UNUSED = 0xFFFFFFFF
NO_PLAYER = 0xFFFF

# Analysis parameters (all documented in the README).
MIN_COOLDOWN_S = 3.0     # a cooldown row counts as a real ability cooldown from this length
MIN_REGULAR_CASTS = 3    # a "regular" cooldown ability is cast at least this often in the match ...
MIN_ROW_CAST_RATIO = 0.5  # ... and has cooldown rows for at least this share of its casts
PAIR_MAX_S = 10.0        # a cooldown row that starts at most this long after a cast belongs to that cast
DEATH_TOL_S = 0.25       # a cooldown row starting this much after the death time still counts as running at death
FIGHT_GAP_S = 4.0        # damage dealt/taken separated by more than this starts a new fight
FIGHT_MIN_DAMAGE = 300.0  # a fight needs this much damage dealt + taken
ENTRY_PRE_S = 2.0        # entry window = [fight start - 2 s, fight start + 4 s]
ENTRY_POST_S = 4.0
IDLE_STEP_S = 0.25


@dataclass
class Cast:
    idx: int
    start: float
    end: float


@dataclass
class Cooldown:
    idx: int
    start: float
    end: float       # end of this segment
    proj_end: float  # projected end
    length: float    # kind 34

    @property
    def until(self) -> float:
        return max(self.end, self.proj_end)


@dataclass
class PlayerAbilities:
    ids: list[int] = field(default_factory=list)
    aux: list[int] = field(default_factory=list)
    windows: list[tuple[int, float, float]] = field(default_factory=list)
    casts: list[Cast] = field(default_factory=list)
    cooldowns: list[Cooldown] = field(default_factory=list)
    resources: list[tuple[int, float, float, int]] = field(default_factory=list)  # (resource idx, t, value, flag)


@dataclass
class Bundle:
    resource_names: list[str]
    players: dict[int, PlayerAbilities]
    start_s: float
    end_s: float


def _col(secs: dict, kind: int, fmt: str, count: int | None = None) -> list:
    s = secs.get(kind)
    if s is None:
        return []
    if len(s.data) != s.count * 4:
        raise ChunkError(f"ability section kind {kind}: expected 4-byte values, got {len(s.data)} bytes for {s.count}")
    if count is not None and s.count != count:
        raise ChunkError(f"ability section kind {kind} has {s.count} rows, expected {count}")
    return list(struct.unpack(f"<{s.count}{fmt}", s.data))


def load_bundle(path) -> Bundle:
    """Decode abilities.bundle.gz. Raises ChunkError on a malformed file."""
    chunk = read_chunk_file(path)
    by_player: dict[int, dict[int, object]] = defaultdict(dict)
    resource_names: list[str] = []
    for s in chunk.sections:
        if s.kind == 100:
            try:
                resource_names = list((chunk.json() or {}).get("resources") or [])
            except ValueError as e:
                raise ChunkError(f"bad JSON section in abilities bundle: {e}") from None
            continue
        if s.kind in by_player[s.player]:
            raise ChunkError(f"duplicate ability section: player {s.player}, kind {s.kind}")
        by_player[s.player][s.kind] = s
    players: dict[int, PlayerAbilities] = {}
    for idx, secs in by_player.items():
        if idx == NO_PLAYER:
            continue
        pa = PlayerAbilities()
        pa.ids = _col(secs, 0, "I")
        pa.aux = _col(secs, 1, "I", len(pa.ids))
        n = len(pa.ids)
        for i, a, b in zip(_col(secs, 10, "I"), _col(secs, 11, "f"), _col(secs, 12, "f")):
            pa.windows.append((i, a, b))
        for i, a, b in zip(_col(secs, 20, "I"), _col(secs, 21, "f"), _col(secs, 22, "f")):
            pa.casts.append(Cast(i, a, b))
        rows = zip(_col(secs, 30, "I"), _col(secs, 31, "f"), _col(secs, 32, "f"), _col(secs, 33, "f"), _col(secs, 34, "f"))
        for i, a, b, c, d in rows:
            pa.cooldowns.append(Cooldown(i, a, b, c, d))
        res = zip(_col(secs, 40, "I"), _col(secs, 41, "f"), _col(secs, 42, "f"), _col(secs, 43, "I"))
        pa.resources = [(i, t, v, f) for i, t, v, f in res]
        bad = [i for i, _, _ in pa.windows] + [c.idx for c in pa.casts] + [c.idx for c in pa.cooldowns]
        if any(i >= n for i in bad):
            raise ChunkError(f"ability index out of range for player {idx} (table has {n} entries)")
        players[idx] = pa
    return Bundle(resource_names, players, chunk.start_s, chunk.end_s)


def hero_of(ability_id: int) -> int | None:
    """Hero id encoded in an ability id, if it is one (ids >= 100000 whose id // 100 is a known hero)."""
    if ability_id >= 100000 and ability_id != UNUSED and ability_id // 100 in HEROES:
        return ability_id // 100
    return None


def label(ability_id: int) -> str:
    n = ability_name(ability_id)
    return f"{n} ({ability_id})" if n else f"ability {ability_id}"


class AbilityContext:
    """Cast and cooldown lookups for one player."""

    def __init__(self, pa: PlayerAbilities, ult_ids: set[int]):
        self.pa = pa
        self.ult_ids = ult_ids
        self.casts_by: dict[int, list[Cast]] = defaultdict(list)
        self.rows_by: dict[int, list[Cooldown]] = defaultdict(list)
        for c in sorted(pa.casts, key=lambda c: c.start):
            self.casts_by[c.idx].append(c)
        for r in sorted(pa.cooldowns, key=lambda r: r.start):
            if r.until - r.start >= 0.05:  # skips zero-length rows left at respawns
                self.rows_by[r.idx].append(r)
        self.role: dict[int, str] = {}
        self.max_len: dict[int, float] = {}
        for i, aid in enumerate(pa.ids):
            if aid == UNUSED:
                continue
            rows, casts = self.rows_by.get(i, []), self.casts_by.get(i, [])
            ml = max((r.length for r in rows), default=0.0)
            self.max_len[i] = ml
            if aid in ult_ids:
                role = "ultimate"
            elif ml >= MIN_COOLDOWN_S:
                role = ("cooldown" if len(casts) >= MIN_REGULAR_CASTS and len(rows) >= MIN_ROW_CAST_RATIO * len(casts)
                        else "cooldown_rare")
            elif rows:
                role = "short_cooldown"
            else:
                role = "other"
            self.role[i] = role
        self.busy: dict[int, list[tuple[float, float, str]]] = {}
        for i in self.rows_by:
            self.busy[i] = self._busy(i)

    def _busy(self, idx: int) -> list[tuple[float, float, str]]:
        rows, casts = self.rows_by[idx], self.casts_by.get(idx, [])
        starts = [c.start for c in casts]
        out = [(r.start, r.until, "cooldown") for r in rows]
        prev_until = None
        for r in rows:
            continuation = prev_until is not None and abs(r.start - prev_until) < 0.02
            prev_until = r.until
            if continuation:
                continue
            j = bisect_right(starts, r.start + 0.05) - 1
            if j >= 0 and 0.05 < r.start - casts[j].start <= PAIR_MAX_S:
                out.append((casts[j].start, r.start, "active"))  # cast, cooldown not started yet
        return sorted(out)

    def state(self, idx: int, t: float, tol: float = 0.0) -> tuple[str, float | None]:
        """('cooldown', seconds left) / ('active', seconds until the cooldown starts) / ('ready', None)."""
        best = None
        for s, e, kind in self.busy.get(idx, ()):
            if s - (tol if kind == "cooldown" else 0.0) <= t < e:
                if kind == "cooldown":
                    return "cooldown", e - t
                best = ("active", e - t)
        return best or ("ready", None)

    def regular(self, hero_id: int | None) -> list[int]:
        """Table indices of the regular cooldown abilities usable by this hero."""
        out = []
        for i, role in self.role.items():
            if role != "cooldown":
                continue
            h = hero_of(self.pa.ids[i])
            if h is None or hero_id is None or h == hero_id:
                out.append(i)
        return out

    def ready_regular(self, hero_id: int | None, t: float) -> list[int]:
        return [i for i in self.regular(hero_id) if self.state(i, t)[0] == "ready"]

    def casts_in(self, idxs, a: float, b: float) -> list[Cast]:
        out = []
        for i in idxs:
            out += [c for c in self.casts_by.get(i, []) if a <= c.start <= b]
        return sorted(out, key=lambda c: c.start)


def _r(v, nd=2):
    return None if v is None else round(float(v), nd)


def damage_events(player) -> list[tuple[float, float, float]]:
    """(time, damage dealt, damage taken) for every increase of the player's cumulative damage tracks."""
    out = []
    for k, name in ((1, "damage"), (2, "damage_taken")):
        ts, vs = player.track.stats.get(name, ([], []))
        for i in range(1, len(ts)):
            d = vs[i] - vs[i - 1]
            if d > 1e-6:
                out.append((ts[i], d if k == 1 else 0.0, d if k == 2 else 0.0))
    return sorted(out)


def build_fights(events, live, gap: float = FIGHT_GAP_S, min_damage: float = FIGHT_MIN_DAMAGE) -> list[dict]:
    """Cluster damage events into fights: a new fight starts after 'gap' seconds without damage dealt or taken, or at a
    round boundary. Returns {start, end, dealt, taken, n}."""
    def seg(t):
        for i, (a, b) in enumerate(live):
            if a <= t < b:
                return i
        return -1

    groups, cur, cur_seg = [], [], None
    for e in sorted(events):
        s = seg(e[0])
        if s < 0:
            continue
        if cur and (e[0] - cur[-1][0] > gap or s != cur_seg):
            groups.append(cur)
            cur = []
        cur.append(e)
        cur_seg = s
    if cur:
        groups.append(cur)
    out = []
    for g in groups:
        dealt, taken = sum(e[1] for e in g), sum(e[2] for e in g)
        if dealt + taken >= min_damage:
            out.append({"start": g[0][0], "end": g[-1][0], "dealt": dealt, "taken": taken, "n": len(g)})
    return out


def _hero_label(ctx: AbilityContext, idx: int) -> str:
    return label(ctx.pa.ids[idx])


def analyze_abilities(match, player, deaths: list[dict], ults: list[dict]) -> dict:
    """Ability tables, per-death cooldown state and per-fight entry analysis for one player."""
    from .analysis import clock

    bundle = match.abilities
    pa = bundle.players.get(player.index)
    if pa is None:
        return {"ability_warnings": ["abilities bundle has no sections for this player"]}
    ult_ids = {int(a) for u in ults if u.get("ability_id") for a in [u["ability_id"]]}
    for e in match.events:
        p = e["payload"]
        if e["kind"] == "ultimate" and str(p.get("uid")) == player.uid:
            ult_ids.update(int(a) for a in (p.get("ability_ids") or [p.get("ability_id")]) if a)
    ctx = AbilityContext(pa, ult_ids)

    # Tables.
    table = []
    for i, aid in enumerate(pa.ids):
        if aid == UNUSED:
            continue
        h = hero_of(aid)
        table.append({
            "index": i, "ability_id": aid, "name": ability_name(aid), "name_source": ability_name_source(aid),
            "hero_id": h, "hero": hero_name(h) if h else None, "role": ctx.role.get(i),
            "casts": len(ctx.casts_by.get(i, [])), "cooldown_rows": len(ctx.rows_by.get(i, [])),
            "cooldown_s": _r(ctx.max_len.get(i), 2) or None, "unknown_aux": pa.aux[i],
        })
    casts = []
    for i, cl in sorted(ctx.casts_by.items()):
        aid = pa.ids[i]
        for c in cl:
            casts.append({"start_s": _r(c.start), "clock": clock(c.start), "end_s": _r(c.end), "duration_s": _r(c.end - c.start),
                          "ability_id": aid, "name": ability_name(aid), "role": ctx.role.get(i),
                          "hero": hero_name(player.hero_at(c.start)), "alive": player.alive_at(c.start)})
    casts.sort(key=lambda r: r["start_s"])
    cooldowns = []
    for i, rl in sorted(ctx.rows_by.items()):
        aid = pa.ids[i]
        for r in rl:
            cooldowns.append({"start_s": _r(r.start), "clock": clock(r.start), "end_s": _r(r.end), "projected_end_s": _r(r.proj_end),
                              "until_s": _r(r.until), "length_s": _r(r.length), "ability_id": aid, "name": ability_name(aid),
                              "role": ctx.role.get(i), "cut_by_death": r.proj_end - r.end > 0.05})
    cooldowns.sort(key=lambda r: r["start_s"])
    names = bundle.resource_names
    resources = [{"time_s": _r(t, 3), "resource": names[i] if i < len(names) else f"resource-{i}", "value": _r(v, 3), "flag": f}
                 for i, t, v, f in pa.resources]
    windows = [{"ability_id": pa.ids[i], "start_s": _r(a), "end_s": _r(b)} for i, a, b in pa.windows]

    # Fights.
    fights = _fights(match, player, ctx, ults, deaths, clock)

    # Deaths.
    death_rows, death_summary = [], []
    for k, d in enumerate(deaths):
        t = d["time_s"]
        hero_id = player.hero_at(t)
        regular = ctx.regular(hero_id)
        rows = []
        for i in sorted(ctx.busy):
            st, rem = ctx.state(i, t, DEATH_TOL_S)
            if st == "ready" or ctx.role.get(i) not in ("cooldown", "cooldown_rare", "short_cooldown"):
                continue
            if ctx.role[i] == "short_cooldown":
                continue
            aid = pa.ids[i]
            h = hero_of(aid)
            if h is not None and hero_id is not None and h != hero_id:
                continue
            rows.append((i, st, rem))
        on_cd = [(i, rem) for i, st, rem in rows if st == "cooldown"]
        active = [(i, rem) for i, st, rem in rows if st == "active"]
        ready = [i for i in regular if ctx.state(i, t, DEATH_TOL_S)[0] == "ready"]
        fight = next((f for f in fights if f["start_s"] - 0.01 <= t <= f["end_s"] + 3.0), None)
        last = [c for c in ctx.casts_in(regular, t - 5.0, t + DEATH_TOL_S)]
        for i in regular:
            st, rem = ctx.state(i, t, DEATH_TOL_S)
            cl = [c for c in ctx.casts_by.get(i, []) if c.start <= t + DEATH_TOL_S]
            death_rows.append({"death_time_s": t, "death_clock": d["clock"], "hero": hero_name(hero_id),
                               "ability_id": pa.ids[i], "ability": ability_name(pa.ids[i]) or f"ability {pa.ids[i]}",
                               "state": st, "remaining_s": _r(rem, 1), "cooldown_s": _r(ctx.max_len.get(i), 1),
                               "last_cast_ago_s": _r(t - cl[-1].start, 1) if cl else None})
        ult_charge = d.get("ult_charge")
        death_summary.append({
            "death_time_s": t, "death_clock": d["clock"], "hero": hero_name(hero_id), "killer": d.get("killer_name"),
            "fight_id": fight["fight_id"] if fight else None,
            "seconds_since_fight_start": _r(t - fight["start_s"], 1) if fight else None,
            "regular_abilities": len(regular), "ready": len(ready), "on_cooldown": len([1 for i, _ in on_cd if i in regular]),
            "active_after_cast": len([1 for i, _ in active if i in regular]),
            "all_regular_unavailable": bool(regular) and not ready,
            "ready_list": "; ".join(_hero_label(ctx, i) for i in ready),
            "cooldown_list": "; ".join(f"{_hero_label(ctx, i)} {_r(rem, 1)} s left" for i, rem in on_cd),
            "active_list": "; ".join(f"{_hero_label(ctx, i)} (cooldown starts in {_r(rem, 1)} s)" for i, rem in active),
            "casts_in_prior_5s": len(last), "ult_charge": ult_charge,
        })

    summary = _summary(ctx, fights, death_summary, deaths, match, player)
    return {
        "ability_table": table, "ability_casts": casts, "ability_cooldowns": cooldowns, "ability_resources": resources,
        "ability_windows": windows, "death_abilities": death_rows, "death_ability_summary": death_summary,
        "fights": fights, "ability_summary": summary,
        "ability_params": {"min_cooldown_s": MIN_COOLDOWN_S, "min_regular_casts": MIN_REGULAR_CASTS,
                           "min_row_cast_ratio": MIN_ROW_CAST_RATIO, "pair_max_s": PAIR_MAX_S, "death_tol_s": DEATH_TOL_S,
                           "fight_gap_s": FIGHT_GAP_S, "fight_min_damage": FIGHT_MIN_DAMAGE,
                           "entry_window_s": [-ENTRY_PRE_S, ENTRY_POST_S]},
    }


def _fights(match, player, ctx: AbilityContext, ults: list[dict], deaths: list[dict], clock) -> list[dict]:
    raw = build_fights(damage_events(player), match.live)
    kill_events = [e for e in match.events if e["kind"] == "kill"]
    out = []
    for n, f in enumerate(raw, 1):
        s, e = f["start"], f["end"]
        hero_id = player.hero_at(s)
        regular = ctx.regular(hero_id)
        t0 = s - ENTRY_PRE_S
        ready0 = [i for i in regular if ctx.state(i, t0)[0] == "ready"]
        entry = ctx.casts_in(regular, s - ENTRY_PRE_S, s + ENTRY_POST_S)
        fight_casts = ctx.casts_in(regular, s - ENTRY_PRE_S, e + 1.0)
        used = sorted({c.idx for c in entry})
        used_ready = [i for i in used if i in ready0]
        ult_start = next((u["start_s"] for u in ults if s - ENTRY_PRE_S <= u["start_s"] <= e + 1.0), None)
        ult_charge0 = player.energy_at(t0)
        # Seconds after the entry window with none of the regular abilities available.
        idle = total = 0.0
        t = s + ENTRY_POST_S
        while regular and t < e:
            total += IDLE_STEP_S
            if not ctx.ready_regular(hero_id, t):
                idle += IDLE_STEP_S
            t += IDLE_STEP_S
        team_kills = team_deaths = 0
        for ev in kill_events:
            if s - 1.0 <= ev["time_s"] <= e + 3.0:
                src, tgt = match.by_uid(ev["payload"].get("source_uid")), match.by_uid(ev["payload"].get("target_uid"))
                team_kills += bool(src and src.camp == player.camp)
                team_deaths += bool(tgt and tgt.camp == player.camp)
        out.append({
            "fight_id": n, "start_s": _r(s), "clock": clock(s), "end_s": _r(e), "duration_s": _r(e - s),
            "hero": hero_name(hero_id), "damage_dealt": _r(f["dealt"], 0), "damage_taken": _r(f["taken"], 0),
            "his_deaths": sum(1 for d in deaths if s - 0.01 <= d["time_s"] <= e + 3.0),
            "team_kills": team_kills, "team_deaths": team_deaths,
            "regular_abilities": len(regular), "ready_at_entry": len(ready0),
            "ready_list": "; ".join(_hero_label(ctx, i) for i in ready0),
            "used_in_entry": len(used), "used_ready_in_entry": len(used_ready),
            "used_list": "; ".join(_hero_label(ctx, i) for i in used),
            "casts_in_entry": len(entry), "casts_in_fight": len(fight_casts),
            "entry_share": _r(len(entry) / len(fight_casts), 2) if fight_casts else None,
            "first_cast_offset_s": _r(entry[0].start - s, 2) if entry else None,
            "last_entry_cast_offset_s": _r(entry[-1].start - s, 2) if entry else None,
            "dump_all": len(ready0) >= 2 and len(used_ready) == len(ready0),
            "dump_2plus": len(used_ready) >= 2,
            "ult_charge_at_entry": _r(ult_charge0, 1), "ult_used_in_entry": ult_start is not None and ult_start <= s + ENTRY_POST_S,
            "ult_used_in_fight": ult_start is not None,
            "idle_after_entry_s": _r(idle, 1) if regular else None,
            "idle_after_entry_share": _r(idle / total, 2) if regular and total else None,
        })
    return out


def _mean(v):
    v = [x for x in v if x is not None]
    return round(sum(v) / len(v), 2) if v else None


def _summary(ctx, fights, death_summary, deaths, match, player) -> dict:
    multi = [f for f in fights if f["ready_at_entry"] >= 2]
    ds = [d for d in death_summary if d["regular_abilities"]]
    per_ability = []
    for i, role in ctx.role.items():
        if role not in ("cooldown", "cooldown_rare"):
            continue
        aid = ctx.pa.ids[i]
        n_cd = n = 0
        for d in deaths:
            h = hero_of(aid)
            hid = player.hero_at(d["time_s"])
            if h is not None and hid is not None and h != hid:
                continue
            n += 1
            n_cd += ctx.state(i, d["time_s"], DEATH_TOL_S)[0] != "ready"
        if n:
            per_ability.append({"ability_id": aid, "name": ability_name(aid), "cooldown_s": _r(ctx.max_len[i], 1),
                                "deaths_considered": n, "deaths_not_ready": n_cd})
    return {
        "regular_cooldown_abilities": [label(ctx.pa.ids[i]) for i, r in ctx.role.items() if r == "cooldown"],
        "fights": len(fights), "fights_with_2plus_ready_at_entry": len(multi),
        "fights_dump_all": sum(f["dump_all"] for f in multi), "fights_dump_2plus": sum(f["dump_2plus"] for f in fights),
        "mean_used_ready_in_entry": _mean([f["used_ready_in_entry"] for f in fights if f["regular_abilities"]]),
        "mean_ready_at_entry": _mean([f["ready_at_entry"] for f in fights if f["regular_abilities"]]),
        "mean_entry_share": _mean([f["entry_share"] for f in fights]),
        "mean_idle_after_entry_share": _mean([f["idle_after_entry_share"] for f in fights]),
        "mean_idle_after_entry_s": _mean([f["idle_after_entry_s"] for f in fights]),
        "fights_with_ult_in_entry": sum(1 for f in fights if f["ult_used_in_entry"]),
        "deaths": len(deaths), "deaths_with_regular_abilities": len(ds),
        "deaths_all_regular_unavailable": sum(d["all_regular_unavailable"] for d in ds),
        "mean_ready_at_death": _mean([d["ready"] for d in ds]),
        "mean_regular_abilities": _mean([d["regular_abilities"] for d in ds]),
        "deaths_with_cast_in_prior_5s": sum(1 for d in ds if d["casts_in_prior_5s"]),
        "per_ability_at_death": per_ability,
    }
