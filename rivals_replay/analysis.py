"""Turn a decoded replay (manifest + chunks) into per-player coaching data."""

from __future__ import annotations

import math
from bisect import bisect_right
from dataclasses import dataclass, field

import sys

from .abilities import analyze_abilities, load_bundle
from .heroes import hero_name
from .rrv3 import STAT_NAMES, ChunkError, Kind, read_chunk_file
from .source import Replay

# Same rules the viewer uses (manifest decode_options / playback-*.js).
MOVEMENT_GAP_S = 1.6  # a position older than this is "unknown"
INTERP_MAX_DT = 0.5
DISCONTINUITY_CM_S = 15000.0
LIVE_MATCH_STATE = 4  # PyLevelComponent.MatchState: 2 = hero select, 3 = setup (doors closed), 4 = in play, 5+ = round over
RESPAWN_S = 10.0  # viewer: a death without a revival record counts as over after 10 s
RESPAWN_WALK_S = 15.0  # spacing stats also reported without the first N s after each revival
SPACING_STEP_S = 0.5


def clock(t: float | None) -> str | None:
    if t is None:
        return None
    t = max(0.0, t)
    return f"{int(t // 60):02d}:{int(t % 60):02d}"


@dataclass
class Track:
    pos_t: list[float] = field(default_factory=list)
    x: list[float] = field(default_factory=list)
    y: list[float] = field(default_factory=list)
    z: list[float] = field(default_factory=list)
    seg: list[int] = field(default_factory=list)
    actor: list[int] = field(default_factory=list)
    energy_t: list[float] = field(default_factory=list)
    energy_v: list[float] = field(default_factory=list)
    stats: dict[str, tuple[list[float], list[float]]] = field(default_factory=dict)  # name -> (times, values)


@dataclass
class Player:
    index: int
    uid: str
    name: str
    camp: int
    heroes: list[tuple[float, int]]  # (time_s, hero_id)
    deaths: list[list[float]]  # [death_t, pos_observed_t, x, y, z]
    revivals: list[tuple[float, float]]  # (death_t, revive_t)
    track: Track
    movement_gap_s: float = MOVEMENT_GAP_S  # from manifest decode_options when present
    discontinuity_cm_s: float = DISCONTINUITY_CM_S

    def hero_at(self, t: float) -> int | None:
        if not self.heroes:
            return None
        i = bisect_right([h[0] for h in self.heroes], t) - 1
        return self.heroes[max(i, 0)][1]

    def revive_after(self, death_t: float) -> float | None:
        return next((r for d, r in self.revivals if abs(d - death_t) < 0.25), None)

    def alive_at(self, t: float) -> bool:
        # Dead from each death until its recorded revival. Some deaths have no revival record; like the
        # viewer, treat those as lasting RESPAWN_S (every recorded revival in the data is death + 10 s).
        for d in self.deaths:
            if d[0] <= t < (self.revive_after(d[0]) or d[0] + RESPAWN_S):
                return False
        return True

    def pos_at(self, t: float, require_alive: bool = True) -> tuple[float, float, float] | None:
        if require_alive and not self.alive_at(t):
            return None
        tr = self.track
        i = bisect_right(tr.pos_t, t) - 1
        if i < 0 or t - tr.pos_t[i] > self.movement_gap_s:
            return None
        x, y, z = tr.x[i], tr.y[i], tr.z[i]
        if i + 1 < len(tr.pos_t):
            t0, t1 = tr.pos_t[i], tr.pos_t[i + 1]
            if 0 < t1 - t0 <= INTERP_MAX_DT and tr.seg[i] == tr.seg[i + 1]:
                dx, dy, dz = tr.x[i + 1] - x, tr.y[i + 1] - y, tr.z[i + 1] - z
                if math.hypot(dx, dy, dz) <= self.discontinuity_cm_s * (t1 - t0):
                    f = (t - t0) / (t1 - t0)
                    x, y, z = x + dx * f, y + dy * f, z + dz * f
        return (x, y, z)

    def energy_at(self, t: float) -> float | None:
        i = bisect_right(self.track.energy_t, t) - 1
        return None if i < 0 else self.track.energy_v[i]


def _copy_windows(copies: list[dict], duration: float) -> dict[str, list[tuple[float, float, str]]]:
    """uid -> [(start_s, end_s, copied hero name)] from viewer.copies loki_copy_started/_ended pairs."""
    out: dict[str, list] = {}
    open_: dict[str, tuple[float, str]] = {}
    for c in sorted(copies, key=lambda c: c.get("time_s") or 0.0):
        uid, t = str(c.get("uid")), c.get("time_s")
        if t is None:
            continue
        if c.get("kind") == "loki_copy_started":
            open_[uid] = (float(t), c.get("copied_hero_name") or hero_name(c.get("copied_hero_id")) or "")
        elif c.get("kind") == "loki_copy_ended" and uid in open_:
            a, name = open_.pop(uid)
            out.setdefault(uid, []).append((a, float(t), name))
    for uid, (a, name) in open_.items():
        out.setdefault(uid, []).append((a, duration, name))
    return out


def ahead_m(pos, team_c, enemy_c) -> float | None:
    """How far pos is in front of the team centroid, along the team-centroid -> enemy-centroid axis (x/y, metres).

    Positive = closer to the enemy than his team is; negative = behind his team.
    """
    if pos is None or team_c is None or enemy_c is None:
        return None
    ax, ay = enemy_c[0] - team_c[0], enemy_c[1] - team_c[1]
    n = math.hypot(ax, ay)
    if n < 1.0:
        return None
    return round(((pos[0] - team_c[0]) * ax + (pos[1] - team_c[1]) * ay) / n / 100.0, 2)


def dist_m(a, b) -> float | None:
    """Horizontal (x/y) distance in metres; positions are Unreal centimetres."""
    if a is None or b is None:
        return None
    return round(math.hypot(a[0] - b[0], a[1] - b[1]) / 100.0, 2)


def _merge(dst_t: list, dst_cols: list[list], t: list, cols: list[list]) -> None:
    """Append samples, dropping ones already present (chunks repeat the last sample of the previous chunk)."""
    last = dst_t[-1] if dst_t else -math.inf
    for k, tk in enumerate(t):
        if tk <= last:
            continue
        dst_t.append(tk)
        for d, c in zip(dst_cols, cols):
            d.append(c[k])
        last = tk


class Match:
    def __init__(self, replay: Replay):
        self.replay = replay
        m = replay.manifest
        self.manifest = m
        self.duration = float(m["duration_s"])
        viewer = m["viewer"]
        opts = m.get("decode_options") or {}
        gap = float(opts.get("movement_gap_s") or MOVEMENT_GAP_S)
        disc = float(opts.get("discontinuity_speed_cm_s") or DISCONTINUITY_CM_S)
        # Loki's ult copies another hero; observed_heroes records the copy as if it were a hero swap.
        self.copies = _copy_windows(viewer.get("copies") or [], self.duration)
        self.players: list[Player] = []
        for i, mp in enumerate(m["players"]):
            vp = viewer["players"][i]
            if str(vp["uid"]) != str(mp["uid"]):
                raise ValueError("manifest players and viewer players are out of order")
            windows = self.copies.get(str(mp["uid"]), [])
            heroes = [(float(t), int(h)) for t, h in vp.get("observed_heroes", [])
                      if not any(a <= float(t) < b for a, b, _ in windows)]
            if not heroes and vp.get("first_track_hero"):
                heroes = [(0.0, int(vp["first_track_hero"]))]
            self.players.append(Player(
                index=i, uid=str(mp["uid"]), name=mp["name"], camp=int(mp["camp"]), heroes=heroes,
                deaths=[[None if x is None else float(x) for x in d] for d in vp.get("deaths", []) if d and d[0] is not None],
                revivals=[(float(r[1]), float(r[0])) for r in vp.get("revivals", []) if len(r) >= 2],
                track=Track(), movement_gap_s=gap, discontinuity_cm_s=disc,
            ))
        # Events: the viewer merges manifest.timeline with viewer.events, de-duplicated by id.
        events = {e["id"]: e for e in m.get("timeline", [])}
        events.update({e["id"]: e for e in viewer.get("events", [])})
        events.update({e["id"]: e for e in viewer.get("intervals", [])})
        self.events = sorted(events.values(), key=lambda e: e["time_s"])
        self._load_chunks()
        self.abilities = None
        if replay.abilities_path:
            try:
                self.abilities = load_bundle(replay.abilities_path)
            except (ChunkError, OSError) as e:
                print(f"warning: abilities bundle not decoded: {e}", file=sys.stderr)
        self.map_info = self._map_info()
        self.live = self._live_intervals()

    def _live_intervals(self) -> list[tuple[float, float]]:
        """Intervals where a round is in play (MatchState == 4); the whole replay if the events are missing."""
        out, start = [], None
        for e in self.events:
            p = e.get("payload", {})
            if e["kind"] != "phase_changed" or p.get("source") != "PyLevelComponent.MatchState":
                continue
            if p.get("to") == LIVE_MATCH_STATE and start is None:
                start = e["time_s"]
            elif p.get("to") != LIVE_MATCH_STATE and start is not None:
                out.append((start, e["time_s"]))
                start = None
        if start is not None:
            out.append((start, self.duration))
        return out or [(0.0, self.duration)]

    def is_live(self, t: float) -> bool:
        return any(a <= t < b for a, b in self.live)

    def live_seconds(self, a: float, b: float) -> float:
        return sum(max(0.0, min(b, y) - max(a, x)) for x, y in self.live)

    def _load_chunks(self) -> None:
        # _merge expects chunks in time order; don't rely on the manifest listing them sorted.
        chunks = sorted((read_chunk_file(p) for p in self.replay.chunk_paths), key=lambda c: c.start_s)
        for chunk in chunks:
            for idx, secs in chunk.by_player().items():
                if idx >= len(self.players):
                    continue
                tr = self.players[idx].track
                if Kind.POS_T in secs and all(k in secs for k in (Kind.POS_X, Kind.POS_Y, Kind.POS_Z, Kind.POS_SEG, Kind.POS_ACTOR)):
                    cols = [secs[k].values() for k in (Kind.POS_X, Kind.POS_Y, Kind.POS_Z, Kind.POS_SEG, Kind.POS_ACTOR)]
                    _merge(tr.pos_t, [tr.x, tr.y, tr.z, tr.seg, tr.actor], secs[Kind.POS_T].values(), cols)
                if Kind.ENERGY_T in secs and Kind.ENERGY_V in secs:
                    _merge(tr.energy_t, [tr.energy_v], secs[Kind.ENERGY_T].values(), [secs[Kind.ENERGY_V].values()])
                for k, name in enumerate(STAT_NAMES):
                    kt = Kind.STAT_T + 2 * k
                    if kt in secs and kt + 1 in secs:
                        st, sv = tr.stats.setdefault(name, ([], []))
                        _merge(st, [sv], secs[kt].values(), [secs[kt + 1].values()])

    def _map_info(self) -> dict:
        info = {"map_id": self.manifest.get("map_id"), "asset_name": None, "image_url": None}
        for e in self.events:
            if e["kind"] == "map_load":
                info["asset_name"] = e["payload"].get("asset_name")
                break
        maps = self.replay.maps
        if not maps:
            return info
        names = [k for k, v in maps.get("map_catalog", {}).items() if info["map_id"] in v.get("map_ids", [])]
        if len(names) != 1:
            return info
        mp = maps["maps"].get(names[0]) or {}
        view = next((v for v in mp.get("views", []) if v.get("id") == mp.get("default_view")), None)
        info["catalog_name"] = names[0]
        if view:
            info["image_url"] = "https://cdn.rivalsdata.com" + view["image"]
            info["image_size"] = [view["width"], view["height"]]
            info["world_to_pixel"] = view["world_to_pixel"]
        return info

    def to_pixel(self, p) -> tuple[float, float] | None:
        w = self.map_info.get("world_to_pixel")
        if p is None or not w:
            return None
        return (round(w[0][0] * p[0] + w[0][1] * p[1] + w[0][2], 1), round(w[1][0] * p[0] + w[1][1] * p[1] + w[1][2], 1))

    def find_player(self, who: str) -> Player:
        for p in self.players:
            if p.uid == who:
                return p
        matches = [p for p in self.players if p.name.lower() == who.lower()]
        if len(matches) == 1:
            return matches[0]
        if len(matches) > 1:
            raise KeyError(f"player name {who!r} is ambiguous; use the uid: "
                           + ", ".join(f"{p.name} ({p.uid})" for p in matches))
        names = ", ".join(f"{p.name} ({p.uid})" for p in self.players)
        raise KeyError(f"player {who!r} not found in this match; players: {names}")

    def by_uid(self, uid) -> Player | None:
        return next((p for p in self.players if p.uid == str(uid)), None)

    def teammates(self, player: Player) -> list[Player]:
        return [p for p in self.players if p.camp == player.camp and p is not player]

    def enemies(self, player: Player) -> list[Player]:
        return [p for p in self.players if p.camp != player.camp]

    def centroid(self, players: list[Player], t: float):
        """Mean position of the given players that are alive with a known position at t; (centroid, how many)."""
        pts = [q for q in (p.pos_at(t) for p in players) if q is not None]
        if not pts:
            return None, 0
        n = len(pts)
        return (sum(q[0] for q in pts) / n, sum(q[1] for q in pts) / n, sum(q[2] for q in pts) / n), n


def _r(v, nd=1):
    return None if v is None else round(v, nd)


def _xyz(p):
    return None if p is None else {"x": _r(p[0]), "y": _r(p[1]), "z": _r(p[2])}


def scoreboard(player: Player) -> dict:
    """Final value of each per-player stat track (the in-game scoreboard); None when the replay has no track."""
    out = {}
    for name in STAT_NAMES:
        st = player.track.stats.get(name)
        v = st[1][-1] if st and st[1] else None
        out[name] = None if v is None else (round(v, 3) if name == "accuracy" else int(round(v)))
    return out


def _winner_events(match: Match, suffix: str) -> list[dict]:
    return [e for e in match.events
            if e["kind"].endswith(suffix) and str(e.get("payload", {}).get("source", "")).endswith("FinalWinnerSide")]


def result(match: Match, player: Player) -> dict:
    """Round and match outcome for the player's team.

    `*_round_ended` / `*_match_ended` events with source `...FinalWinnerSide` carry the winning battle side
    (0/1) in `to`. The team's battle side in each round is read from kill-feed payloads involving anyone of
    its camp; sides swap between rounds (`sides_changed`). The side→winner mapping is inferred, not documented.
    """
    camp = {q.uid: q.camp for q in match.players}
    kills = [e for e in match.events if e["kind"] == "kill"]

    def side_between(a: float, b: float) -> int | None:
        for e in kills:
            if not a < e["time_s"] <= b or not match.is_live(e["time_s"]):
                continue  # kills between rounds can precede the side swap
            p = e.get("payload", {})
            for role in ("source", "target"):
                if camp.get(str(p.get(f"{role}_uid"))) == player.camp and p.get(f"{role}_battle_side") is not None:
                    return int(p[f"{role}_battle_side"])
        return None

    rounds, prev, last_side = [], 0.0, None
    for e in _winner_events(match, "_round_ended"):
        t, winner = e["time_s"], e["payload"].get("to")
        side = side_between(prev, t)
        if side is None and last_side is not None:
            side = 1 - last_side  # no kill involving the team this round: assume the usual swap
        rounds.append({"round": e["payload"].get("round") or len(rounds) + 1, "end_s": round(t, 2), "end": clock(t),
                       "team_battle_side": side, "winner_battle_side": None if winner is None else int(winner),
                       "won": None if side is None or winner is None else int(winner) == side})
        prev, last_side = t, side
    end = _winner_events(match, "_match_ended")
    won = None
    if end and end[-1]["payload"].get("to") is not None and rounds and rounds[-1]["team_battle_side"] is not None:
        won = int(end[-1]["payload"]["to"]) == rounds[-1]["team_battle_side"]  # match ends with the last round
    elif rounds and all(r["won"] is not None for r in rounds):
        w = sum(r["won"] for r in rounds)
        won = None if 2 * w == len(rounds) else 2 * w > len(rounds)
    return {"outcome": {True: "win", False: "loss", None: "unknown"}[won],
            "rounds_won": sum(1 for r in rounds if r["won"]), "rounds_lost": sum(1 for r in rounds if r["won"] is False),
            "rounds": rounds,
            "note": "inferred: FinalWinnerSide value compared with the team's battle side from kill-feed payloads"}


def analyze(match: Match, player: Player, interval: float = 1.0) -> dict:
    mates = match.teammates(player)
    foes = match.enemies(player)

    def nearest(group: list[Player], t: float, origin):
        best = None
        for q in group:
            d = dist_m(origin, q.pos_at(t))
            if d is not None and (best is None or d < best[1]):
                best = (q, d)
        return best

    # Deaths, joined with the kill feed.
    kills_on_me = [e for e in match.events if e["kind"] == "kill" and str(e["payload"].get("target_uid")) == player.uid]
    deaths = []
    for d in player.deaths:
        t = d[0]
        pos = (d[2], d[3], d[4]) if len(d) >= 5 and None not in d[2:5] else player.pos_at(t - 0.05, require_alive=False)
        kill = min(kills_on_me, key=lambda e: abs(e["time_s"] - t), default=None)
        if kill and abs(kill["time_s"] - t) > 1.0:
            kill = None
        kp = kill["payload"] if kill else {}
        killer = match.by_uid(kp.get("source_uid")) if kill else None
        # Positions of others at the moment just before the death.
        t_probe = t - 0.05
        killer_pos = killer.pos_at(t_probe) if killer and killer is not player else None
        near = nearest(mates, t_probe, pos)
        cen, n_cen = match.centroid(mates, t_probe)
        ecen, _ = match.centroid(foes, t_probe)
        revive = player.revive_after(t)
        deaths.append({
            "time_s": round(t, 2), "clock": clock(t),
            "hero": hero_name(player.hero_at(t)),
            "killer_name": kp.get("source_name"), "killer_uid": kp.get("source_uid"),
            "killer_hero": hero_name(kp.get("source_hero_id")) if kp.get("source_hero_id") else None,
            "kill_reason": kp.get("kill_reason"),
            "position": _xyz(pos), "pixel": match.to_pixel(pos),
            "killer_position": _xyz(killer_pos), "distance_to_killer_m": dist_m(pos, killer_pos),
            "nearest_teammate": near[0].name if near else None,
            "nearest_teammate_hero": hero_name(near[0].hero_at(t)) if near else None,
            "nearest_teammate_m": near[1] if near else None,
            "teammates_alive": sum(q.alive_at(t_probe) for q in mates), "centroid_teammates": n_cen,
            "team_centroid": _xyz(cen), "distance_to_team_centroid_m": dist_m(pos, cen),
            "enemy_centroid": _xyz(ecen), "distance_to_enemy_centroid_m": dist_m(pos, ecen),
            "ahead_of_team_m": ahead_m(pos, cen, ecen),
            "nearest_enemy_m": (nearest(foes, t_probe, pos) or (None, None))[1],
            "ult_charge": _r(player.energy_at(t)),
            "revived_at_s": _r(revive, 2),
        })

    kills = []
    for e in match.events:
        p = e["payload"]
        if e["kind"] == "kill" and str(p.get("source_uid")) == player.uid and str(p.get("target_uid")) != player.uid:
            t = e["time_s"]
            pos = player.pos_at(t, require_alive=False)
            victim = match.by_uid(p.get("target_uid"))
            vpos = victim.pos_at(t - 0.05, require_alive=False) if victim else None
            kills.append({"time_s": round(t, 2), "clock": clock(t), "hero": hero_name(p.get("source_hero_id")),
                          "victim_name": p.get("target_name"), "victim_uid": p.get("target_uid"),
                          "victim_hero": hero_name(p.get("target_hero_id")), "kill_reason": p.get("kill_reason"),
                          "position": _xyz(pos), "victim_position": _xyz(vpos), "distance_m": dist_m(pos, vpos)})

    ults = []
    for e in match.events:
        p = e["payload"]
        if e["kind"] != "ultimate" or str(p.get("uid")) != player.uid:
            continue
        t0 = float(p.get("start_s", e["time_s"]))
        t1 = p.get("end_s")
        pos = player.pos_at(t0)
        cen, n_cen = match.centroid(mates, t0)
        ecen, _ = match.centroid(foes, t0)
        ults.append({
            "start_s": round(t0, 2), "clock": clock(t0), "end_s": _r(t1, 2),
            "duration_s": _r(float(t1) - t0, 2) if t1 is not None else None,
            "hero": p.get("hero_name") or hero_name(p.get("hero_id")), "ability_id": p.get("ability_id"),
            "charge_before": _r(player.energy_at(t0 - 0.05)),
            "position": _xyz(pos), "pixel": match.to_pixel(pos),
            "teammates_alive": sum(q.alive_at(t0) for q in mates), "centroid_teammates": n_cen,
            "distance_to_team_centroid_m": dist_m(pos, cen),
            "enemies_alive": sum(q.alive_at(t0) for q in foes), "distance_to_enemy_centroid_m": dist_m(pos, ecen),
            "ahead_of_team_m": ahead_m(pos, cen, ecen),
        })

    # Resampled timeline.
    timeline = []
    steps = int(match.duration // interval) + 1
    for k in range(steps):
        t = round(k * interval, 3)
        pos = player.pos_at(t)
        cen, n_cen = match.centroid(mates, t)
        ecen, _ = match.centroid(foes, t)
        px = match.to_pixel(pos)
        timeline.append({
            "time_s": t, "clock": clock(t), "live": match.is_live(t), "alive": player.alive_at(t),
            "hero": hero_name(player.hero_at(t)),
            "x": _r(pos and pos[0]), "y": _r(pos and pos[1]), "z": _r(pos and pos[2]),
            "px": px and px[0], "py": px and px[1],
            "ult_charge": _r(player.energy_at(t)),
            "team_centroid_x": _r(cen and cen[0]), "team_centroid_y": _r(cen and cen[1]),
            "teammates_alive": sum(q.alive_at(t) for q in mates), "centroid_teammates": n_cen,
            "distance_to_team_centroid_m": dist_m(pos, cen),
            "nearest_teammate_m": (nearest(mates, t, pos) or (None, None))[1],
            "distance_to_enemy_centroid_m": dist_m(pos, ecen),
            "ahead_of_team_m": ahead_m(pos, cen, ecen),
        })

    tr = player.track
    raw_positions = [{"time_s": round(t, 3), "x": _r(x), "y": _r(y), "z": _r(z), "segment": s, "actor": a}
                     for t, x, y, z, s, a in zip(tr.pos_t, tr.x, tr.y, tr.z, tr.seg, tr.actor)]
    ult_charge = [{"time_s": round(t, 3), "charge": _r(v, 2)} for t, v in zip(tr.energy_t, tr.energy_v)]

    def roster(group):
        return [{"name": q.name, "uid": q.uid, "heroes": sorted({hero_name(h) or "" for _, h in q.heroes}),
                 "scoreboard": scoreboard(q)} for q in group]

    spacing = team_spacing(match, player)
    m = match.manifest
    abilities = analyze_abilities(match, player, deaths, ults) if match.abilities is not None else {}
    return {
        "match": {
            "label": match.replay.label, "duration_s": round(match.duration, 2), "duration": clock(match.duration),
            "objective_mode": m.get("objective_mode"), "map": match.map_info,
            "game_branch": m.get("branch"), "decoder_version": m.get("decoder_version"),
            "decoder_warnings": list(m.get("warnings") or []),
            "coordinate_units": "Unreal world centimetres (x, y, z); distances are horizontal, in metres",
            "time_base": "seconds since replay start; 'clock' is mm:ss of the same value (matches the viewer)",
        },
        "result": result(match, player),
        "player": {"name": player.name, "uid": player.uid, "camp": player.camp, "scoreboard": scoreboard(player),
                   "hero_timeline": [{"time_s": round(t, 2), "hero": hero_name(h)} for t, h in player.heroes],
                   "hero_time": hero_time(match, player), "hero_totals": hero_totals(match, player),
                   "loki_copies": [{"start_s": round(a, 2), "end_s": round(b, 2), "start": clock(a), "end": clock(b),
                                    "copied_hero": n} for a, b, n in match.copies.get(player.uid, [])]},
        "live_intervals": [{"start_s": round(a, 2), "end_s": round(b, 2), "start": clock(a), "end": clock(b)}
                           for a, b in match.live],
        "team_spacing": spacing,
        "teammates": roster(mates), "enemies": roster(foes),
        "summary": {"deaths": len(deaths), "kills": len(kills),  # kill-feed final blows, not scoreboard kills
                    "scoreboard": scoreboard(player), "ults": len(ults),
                    "avg_distance_to_team_centroid_m": spacing[0]["avg_distance_to_team_centroid_m"],  # live + alive only
                    "avg_nearest_teammate_at_death_m": _avg([d["nearest_teammate_m"] for d in deaths])},
        "deaths": deaths, "kills": kills, "ult_usage": ults,
        "timeline_interval_s": interval, "timeline": timeline,
        "ult_charge": ult_charge, "positions_raw": raw_positions,
        **abilities,
    }


def hero_time(match: Match, player: Player) -> list[dict]:
    """Collapsed hero segments: wall-clock seconds from first observation to the next hero, and in-play seconds."""
    segs: list[list] = []
    for t, h in player.heroes:
        if not segs or segs[-1][1] != h:
            segs.append([t, h])
    out = []
    for i, (t, h) in enumerate(segs):
        end = segs[i + 1][0] if i + 1 < len(segs) else match.duration
        out.append({"hero": hero_name(h), "from_s": round(t, 2), "to_s": round(end, 2), "from": clock(t), "to": clock(end),
                    "seconds": round(end - t, 1), "live_seconds": round(match.live_seconds(t, end), 1)})
    return out


def hero_totals(match: Match, player: Player) -> list[dict]:
    """hero_time summed per hero (a hero played in several stints appears once), most-played first."""
    tot: dict[str, list[float]] = {}
    for seg in hero_time(match, player):
        t = tot.setdefault(seg["hero"] or "", [0.0, 0.0])
        t[0] += seg["seconds"]
        t[1] += seg["live_seconds"]
    return [{"hero": h, "seconds": round(a, 1), "live_seconds": round(b, 1)}
            for h, (a, b) in sorted(tot.items(), key=lambda kv: -kv[1][1])]


def team_spacing(match: Match, player: Player) -> list[dict]:
    """For the player and each teammate: average distance to the centroid of *their* other teammates, and average
    ahead_of_team_m, over live (in-play) time while alive with a known position, sampled every SPACING_STEP_S."""
    rows = []
    for q in sorted([player, *match.teammates(player)], key=lambda q: q is not player):
        others, foes = match.teammates(q), match.enemies(q)
        dist, dist_fresh, ahead, unknown = [], [], [], 0
        revives = [q.revive_after(d[0]) or d[0] + RESPAWN_S for d in q.deaths]
        for k in range(int(match.duration / SPACING_STEP_S) + 1):
            t = k * SPACING_STEP_S
            if not match.is_live(t) or not q.alive_at(t):
                continue
            pos = q.pos_at(t)
            if pos is None:
                unknown += 1
                continue
            cen, _ = match.centroid(others, t)
            d = dist_m(pos, cen)
            if d is None:
                continue
            dist.append(d)
            if not any(0 <= t - r < RESPAWN_WALK_S for r in revives):
                dist_fresh.append(d)
            a = ahead_m(pos, cen, match.centroid(foes, t)[0])
            if a is not None:
                ahead.append(a)
        rows.append({
            "name": q.name, "uid": q.uid, "is_player": q is player,
            "heroes": [h["hero"] for h in hero_time(match, q)],
            "deaths": len(q.deaths),
            "avg_distance_to_team_centroid_m": _avg(dist),
            "avg_distance_excl_respawn_walk_m": _avg(dist_fresh),
            "avg_ahead_of_team_m": _avg(ahead),
            "seconds_sampled": round(len(dist) * SPACING_STEP_S, 1),
            "seconds_alive_without_position": round(unknown * SPACING_STEP_S, 1),
        })
    return rows


def _avg(vals):
    vals = [v for v in vals if v is not None]
    return round(sum(vals) / len(vals), 2) if vals else None
