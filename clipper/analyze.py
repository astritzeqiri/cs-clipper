"""Highlight detection, scoring, and the parse-once cache in SQLite.

`detect()` is a pure function over a ParsedMatch, so weights can change and highlights
can be re-scored from the cache without touching the demo again.
"""

from __future__ import annotations

import json
import sqlite3
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from . import db
from .config import Settings, Weights
from .demos import DemoInfo
from .models import Highlight, Kill, ParsedMatch, Player, Round
from .parse import parse_demo

MULTI = {2: "2k", 3: "3k", 4: "4k", 5: "ace"}
HS_STREAK = 3  # consecutive headshot kills that count as a streak
ROUND_END_LEADIN = 4.0  # seconds shown before a non-wipe clutch round end (defuse, time)


@dataclass
class Clutch:
    steamid: str
    vs: int
    start_tick: int
    won: bool


def team_of_player(rnd: Round, sid: str) -> str | None:
    return next((t for t, sids in rnd.alive.items() if sid in sids), None)


def find_clutches(rnd: Round, round_kills: list[Kill]) -> dict[str, Clutch]:
    """Find 1vX situations in a round: a team drops to one player while enemies remain.

    Only deaths up to round end count. A clutch is "won" when that player's team wins.
    """
    alive = {team: set(sids) for team, sids in rnd.alive.items()}
    team_of = {sid: team for team, sids in rnd.alive.items() for sid in sids}
    found: dict[str, Clutch] = {}

    def check(tick: int) -> None:
        for team, other in (("A", "B"), ("B", "A")):
            if len(alive.get(team, ())) == 1 and alive.get(other) and team not in {team_of.get(c) for c in found}:
                (sid,) = alive[team]
                found[sid] = Clutch(sid, len(alive[other]), tick, rnd.winner_team == team)

    check(rnd.live_tick)
    for k in sorted(round_kills, key=lambda k: k.tick):
        if k.tick > rnd.end_tick:
            break
        team = team_of.get(k.victim, k.victim_team)
        if team:
            alive.get(team, set()).discard(k.victim)
        check(k.tick)
    return found


WEAPON_NAMES = {
    "ak47": "AK-47", "m4a1": "M4A4", "m4a1_silencer": "M4A1-S", "awp": "AWP", "ssg08": "SSG 08",
    "deagle": "Desert Eagle", "usp_silencer": "USP-S", "glock": "Glock-18", "p250": "P250",
    "hkp2000": "P2000", "tec9": "Tec-9", "fiveseven": "Five-SeveN", "cz75a": "CZ75-Auto",
    "elite": "Dual Berettas", "revolver": "R8", "galilar": "Galil AR", "famas": "FAMAS",
    "sg556": "SG 553", "aug": "AUG", "mac10": "MAC-10", "mp9": "MP9", "mp7": "MP7", "mp5sd": "MP5-SD",
    "ump45": "UMP-45", "p90": "P90", "bizon": "PP-Bizon", "nova": "Nova", "xm1014": "XM1014",
    "mag7": "MAG-7", "sawedoff": "Sawed-Off", "negev": "Negev", "m249": "M249", "g3sg1": "G3SG1",
    "scar20": "SCAR-20", "hegrenade": "HE grenade", "inferno": "molotov", "taser": "Zeus",
}


def weapon_name(w: str) -> str:
    """Human-readable weapon name ('m4a1_silencer' -> 'M4A1-S'; any knife -> 'knife')."""
    w = w.removeprefix("weapon_")
    if w.startswith(("knife", "bayonet")):
        return "knife"
    return WEAPON_NAMES.get(w, w)


def _weapon_label(weapons: list[str]) -> str:
    uniq = list(dict.fromkeys(weapon_name(w) for w in weapons if w))
    return "/".join(uniq[:3])


def segments(moments: list[int], tickrate: int, pad_before: float, pad_after: float,
             merge_gap: float) -> list[tuple[int, int]]:
    """Padded windows (in ticks) around each moment, merged when the gap between them <= merge_gap s."""
    out: list[list[int]] = []
    for t in sorted(moments):
        a, b = max(0, int(t - pad_before * tickrate)), int(t + pad_after * tickrate)
        if out and a - out[-1][1] <= merge_gap * tickrate:
            out[-1][1] = max(out[-1][1], b)
        else:
            out.append([a, b])
    return [(a, b) for a, b in out]


def detect(match: ParsedMatch, weights: Weights, pad_before: float, pad_after: float,
           merge_gap: float = 8.0) -> list[Highlight]:
    """Find every player's highlights in a parsed match, scored with the same weights for all.

    Each highlight is one or more clip segments: a padded window around every kill (and the
    round end for clutches won without a wipe), with nearby windows merged.
    """
    tr = match.tickrate
    names = {p.steamid: p.name for p in match.players}
    by_round: dict[int, list[Kill]] = defaultdict(list)
    for k in match.kills:
        by_round[k.round].append(k)

    # headshot streaks across the whole match, per player
    streak_kill_ticks: set[tuple[str, int]] = set()
    streak: dict[str, int] = defaultdict(int)
    for k in sorted(match.kills, key=lambda k: k.tick):
        if not k.is_enemy_kill:
            continue
        streak[k.attacker] = streak[k.attacker] + 1 if k.headshot else 0
        if streak[k.attacker] >= HS_STREAK:
            streak_kill_ticks.add((k.attacker, k.tick))

    base = {1: weights.kill, 2: weights.k2, 3: weights.k3, 4: weights.k4, 5: weights.ace}
    out: list[Highlight] = []
    for rnd in match.rounds:
        rkills = sorted(by_round.get(rnd.number, []), key=lambda k: k.tick)
        enemy = [k for k in rkills if k.is_enemy_kill]
        opening = enemy[0] if enemy else None
        clutches = {sid: c for sid, c in find_clutches(rnd, rkills).items() if c.won}
        per_player: dict[str, list[Kill]] = defaultdict(list)
        for k in enemy:
            per_player[k.attacker].append(k)
        for sid in clutches:
            per_player.setdefault(sid, [])

        for sid, pk in per_player.items():
            n = len(pk)
            clutch = clutches.get(sid)
            tags: list[str] = []
            score = base.get(min(n, 5), 0.0) if n else 0.0
            if n >= 2:
                tags.append(MULTI[min(n, 5)])
            if opening and opening.attacker == sid:
                tags.append("opening")
                score += weights.opening_kill
            for k in pk:
                w = k.weapon.removeprefix("weapon_")
                if w == "awp":
                    score += weights.awp_kill
                if k.noscope:
                    score += weights.noscope
                if k.wallbang:
                    score += weights.wallbang
                if k.thrusmoke:
                    score += weights.through_smoke
                if (sid, k.tick) in streak_kill_ticks:
                    score += weights.headshot_streak
            for flag, tag in (("noscope", "noscope"), ("wallbang", "wallbang"), ("thrusmoke", "smoke")):
                if any(getattr(k, flag) for k in pk):
                    tags.append(tag)
            if any(k.weapon.removeprefix("weapon_") == "awp" for k in pk):
                tags.append("awp")
            if any((sid, k.tick) in streak_kill_ticks for k in pk):
                tags.append("hs_streak")
            hs = sum(k.headshot for k in pk)

            if clutch:
                kind = "clutch"
                score += weights.clutch_per_enemy * clutch.vs
                tags.insert(0, f"1v{clutch.vs}")
                desc = f"1v{clutch.vs} clutch" + (f", {n} kill{'s' * (n != 1)}" if n else "")
                # won by killing the last enemy -> the kills tell the story; otherwise (defuse,
                # time) also show the round-ending moment
                enemy_team = "B" if team_of_player(rnd, sid) == "A" else "A"
                killed = {k.victim for k in rkills if k.tick <= rnd.end_tick}
                wiped = bool(rnd.alive.get(enemy_team)) and set(rnd.alive[enemy_team]) <= killed
                moments = [k.tick for k in pk]
                if not (pk and wiped):
                    moments.append(max(rnd.end_tick - int(ROUND_END_LEADIN * tr), clutch.start_tick))
                    moments.append(rnd.end_tick)
            elif n >= 2:
                kind = MULTI[min(n, 5)]
                desc = {"ace": "Ace"}.get(kind, kind.upper())
                moments = [k.tick for k in pk]
            elif n == 1 and set(tags) & {"opening", "noscope", "wallbang", "smoke", "hs_streak"}:
                kind = "kill"
                desc = "Opening kill" if "opening" in tags else "Kill"
                moments = [k.tick for k in pk]
            else:
                continue
            if pk:
                desc += f" with {_weapon_label([k.weapon for k in pk])}"
            if hs:
                desc += f" ({hs} HS)"
            extras = [t for t in tags if t in ("noscope", "wallbang", "smoke")]
            if extras:
                desc += ", " + ", ".join(extras)

            segs = segments(moments, tr, pad_before, pad_after, merge_gap)
            start_tick, end_tick = segs[0][0], segs[-1][1]
            out.append(Highlight(
                steamid=sid, name=names.get(sid, sid), type=kind, round=rnd.number,
                start_tick=start_tick, end_tick=end_tick, start_s=round(start_tick / tr, 2),
                end_s=round(end_tick / tr, 2), score=round(score, 2), description=desc, tags=tags,
                segments=[(round(a / tr, 2), round(b / tr, 2)) for a, b in segs],
            ))
    out.sort(key=lambda h: (-h.score, h.round))
    return out


# --------------------------------------------------------------------------- cache


def save_match(conn: sqlite3.Connection, demo_id: int, m: ParsedMatch) -> None:
    """Replace the cached parse of a demo."""
    for table in ("players", "rounds", "kills", "highlights"):
        conn.execute(f"DELETE FROM {table} WHERE demo_id = ?", (demo_id,))
    conn.executemany(
        "INSERT INTO players VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        [(demo_id, p.steamid, p.name, p.team, p.team_name, int(p.is_bot), p.kills, p.deaths, p.assists,
          p.damage, p.hs_kills, p.rounds) for p in m.players],
    )
    conn.executemany(
        "INSERT INTO rounds VALUES (?,?,?,?,?,?,?,?)",
        [(demo_id, r.number, r.start_tick, r.live_tick, r.end_tick, r.winner_team, r.ct_team,
          json.dumps(r.alive)) for r in m.rounds],
    )
    conn.executemany(
        "INSERT INTO kills VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        [(demo_id, k.tick, k.round, k.attacker, k.attacker_team, k.victim, k.victim_team, k.assister, k.weapon,
          int(k.headshot), int(k.noscope), int(k.thrusmoke), int(k.wallbang), int(k.attackerblind),
          int(k.flash_assist)) for k in m.kills],
    )
    conn.execute("UPDATE demos SET map = COALESCE(?, map) WHERE id = ?", (m.map, demo_id))


def load_match(conn: sqlite3.Connection, demo_id: int, tickrate: int) -> ParsedMatch | None:
    """Rebuild a ParsedMatch from the cache, or None if the demo was never parsed."""
    prow = conn.execute("SELECT * FROM players WHERE demo_id = ? ORDER BY team, kills DESC", (demo_id,)).fetchall()
    if not prow:
        return None
    players = [Player(steamid=r["steamid"], name=r["name"], team=r["team"], team_name=r["team_name"],
                      is_bot=bool(r["is_bot"]), kills=r["kills"], deaths=r["deaths"], assists=r["assists"],
                      damage=r["damage"], hs_kills=r["hs_kills"], rounds=r["rounds"]) for r in prow]
    rounds = [Round(number=r["number"], start_tick=r["start_tick"], live_tick=r["live_tick"],
                    end_tick=r["end_tick"], winner_team=r["winner_team"], ct_team=r["ct_team"],
                    alive=json.loads(r["alive_json"]))
              for r in conn.execute("SELECT * FROM rounds WHERE demo_id = ? ORDER BY number", (demo_id,))]
    kills = [Kill(tick=r["tick"], round=r["round"], attacker=r["attacker"], attacker_team=r["attacker_team"],
                  victim=r["victim"], victim_team=r["victim_team"], assister=r["assister"], weapon=r["weapon"] or "",
                  headshot=bool(r["headshot"]), noscope=bool(r["noscope"]), thrusmoke=bool(r["thrusmoke"]),
                  wallbang=bool(r["wallbang"]), attackerblind=bool(r["attackerblind"]),
                  flash_assist=bool(r["flash_assist"]))
             for r in conn.execute("SELECT * FROM kills WHERE demo_id = ? ORDER BY tick", (demo_id,))]
    map_row = conn.execute("SELECT map FROM demos WHERE id = ?", (demo_id,)).fetchone()
    team_names = {p.team: p.team_name for p in players}
    return ParsedMatch(map=map_row["map"] if map_row else None, tickrate=tickrate, team_names=team_names,
                       players=players, rounds=rounds, kills=kills)


def save_highlights(conn: sqlite3.Connection, demo_id: int, highlights: list[Highlight]) -> None:
    conn.execute("DELETE FROM highlights WHERE demo_id = ?", (demo_id,))
    conn.executemany(
        "INSERT INTO highlights (demo_id, steamid, name, type, round, start_tick, end_tick, start_s, end_s,"
        " score, description, tags_json, segments_json) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
        [(demo_id, h.steamid, h.name, h.type, h.round, h.start_tick, h.end_tick, h.start_s, h.end_s, h.score,
          h.description, json.dumps(h.tags), json.dumps(h.segments)) for h in highlights],
    )


def get_highlights(demo_id: int, steamids: list[str] | None = None, home: Path | None = None,
                   ids: list[int] | None = None) -> list[Highlight]:
    """Cached highlights for a demo, optionally only for some players or highlight ids."""
    sql, args = "SELECT * FROM highlights WHERE demo_id = ?", [demo_id]
    if steamids:
        sql += f" AND steamid IN ({','.join('?' * len(steamids))})"
        args += steamids
    if ids:
        sql += f" AND id IN ({','.join('?' * len(ids))})"
        args += ids
    sql += " ORDER BY score DESC, round"
    with db.connect(home) as conn:
        return [Highlight(id=r["id"], demo_id=r["demo_id"], steamid=r["steamid"], name=r["name"], type=r["type"],
                          round=r["round"], start_tick=r["start_tick"], end_tick=r["end_tick"], start_s=r["start_s"],
                          end_s=r["end_s"], score=r["score"], description=r["description"],
                          tags=json.loads(r["tags_json"]),
                          segments=[tuple(x) for x in json.loads(r["segments_json"] or "[]")])
                for r in conn.execute(sql, args)]


def get_players(demo_id: int, home: Path | None = None) -> list[Player]:
    """Cached roster of a parsed demo (empty if not parsed yet)."""
    with db.connect(home) as conn:
        m = load_match(conn, demo_id, 64)
    return m.players if m else []


def analyze(demo: DemoInfo, settings: Settings, *, force: bool = False, home: Path | None = None,
            progress: Callable[[str], None] | None = None) -> ParsedMatch:
    """Parse a demo once (cached) and (re)compute highlights for every player.

    Re-running without `force` re-scores from the cache, which is how weight and
    padding changes apply without re-parsing.
    """
    with db.connect(home) as conn:
        match = None if force else load_match(conn, demo.id, settings.tickrate)
    if match is None:
        try:
            match = parse_demo(Path(demo.path), settings.tickrate, progress)
        except Exception as e:
            with db.connect(home) as conn:
                conn.execute("UPDATE demos SET error = ? WHERE id = ?", (str(e), demo.id))
            raise
    if progress:
        progress("Finding highlights")
    highlights = detect(match, settings.weights, settings.pad_before, settings.pad_after, settings.merge_gap)
    with db.connect(home) as conn:
        save_match(conn, demo.id, match)
        save_highlights(conn, demo.id, highlights)
        conn.execute("UPDATE demos SET analyzed = 1, analyzed_at = ?, error = NULL WHERE id = ?",
                     (datetime.now(timezone.utc).isoformat(), demo.id))
    return match


def ensure_parsed(demo: DemoInfo, settings: Settings, home: Path | None = None,
                  progress: Callable[[str], None] | None = None) -> ParsedMatch:
    """Return the cached parse, analysing the demo first if it has never been parsed."""
    with db.connect(home) as conn:
        match = load_match(conn, demo.id, settings.tickrate)
    return match or analyze(demo, settings, home=home, progress=progress)
