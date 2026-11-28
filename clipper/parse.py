"""Turn a CS2 demo into rounds, kills and a roster.

Two layers:
- `load_raw()` is the ONLY place that talks to demoparser2. It returns plain DataFrames.
- `build_match()` is a pure function over those DataFrames, so it can be unit-tested
  with hand-made tables and is where all CS2 rules (warmup, restarts, side swaps,
  bots, spectators, leavers) live.
"""

from __future__ import annotations

import math
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

import pandas as pd

from .errors import CorruptDemoError
from .models import Kill, ParsedMatch, Player, Round, Team

T_SIDE, CT_SIDE = 2, 3
DEATH_FLAGS = ("headshot", "noscope", "thrusmoke", "penetrated", "attackerblind", "assistedflash")
SNAPSHOT_PROPS = ["team_num", "is_alive", "team_clan_name"]
SCOREBOARD_PROPS = ["kills_total", "deaths_total", "assists_total", "damage_total", "headshot_kills_total"]


@dataclass
class RawDemo:
    """The demoparser2 output we need, as DataFrames (empty when an event is absent)."""

    header: dict[str, str]
    deaths: pd.DataFrame
    hurts: pd.DataFrame
    round_starts: pd.DataFrame
    freeze_ends: pd.DataFrame
    round_ends: pd.DataFrame
    match_starts: pd.DataFrame
    snapshots: pd.DataFrame  # parse_ticks at each freeze-end tick
    scoreboard: pd.DataFrame = field(default_factory=pd.DataFrame)  # game's own totals at the end
    tickrate: int = 64
    events: list[str] = field(default_factory=list)


# --------------------------------------------------------------------------- demoparser2 layer


def _call(fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
    try:
        return fn(*args, **kwargs)
    except (KeyboardInterrupt, SystemExit):
        raise
    except BaseException as e:  # Rust panics are pyo3 PanicException (BaseException)
        raise CorruptDemoError(f"demoparser2 failed: {e}") from e


def load_raw(path: Path, tickrate: int = 64, progress: Callable[[str], None] | None = None) -> RawDemo:
    """Parse the events and per-round snapshots we need from one .dem file."""
    from demoparser2 import DemoParser

    step = progress or (lambda _msg: None)
    parser = _call(DemoParser, str(path))
    step("Reading header")
    header = _call(parser.parse_header)
    # Note: list_game_events() omits events demoparser2 synthesises itself (round_start,
    # round_end), so we can't use it to decide what to ask for. Missing events just come
    # back empty or raise; both become an empty table.
    events = set(_call(parser.list_game_events))

    def event(name: str, **kw: Any) -> pd.DataFrame:
        try:
            df = parser.parse_event(name, **kw)
        except (KeyboardInterrupt, SystemExit):
            raise
        except BaseException:
            return pd.DataFrame()
        return df if isinstance(df, pd.DataFrame) else pd.DataFrame(df)

    step("Reading kills")
    deaths = event("player_death", player=["team_num"], other=["is_warmup_period"])
    step("Reading damage")
    hurts = event("player_hurt", player=["team_num"], other=["is_warmup_period"])
    step("Reading rounds")
    round_starts = event("round_start")
    if not len(round_starts):
        round_starts = event("round_prestart")
    freeze_ends = event("round_freeze_end")
    round_ends = event("round_end")
    match_starts = pd.concat([event("begin_new_match"), event("round_announce_match_start")], ignore_index=True)

    live_ticks = sorted(int(t) for t in freeze_ends.get("tick", []))
    step("Reading player snapshots")
    snapshots = _call(parser.parse_ticks, SNAPSHOT_PROPS, ticks=live_ticks) if live_ticks else pd.DataFrame()

    # The game's scoreboard, read a few seconds after the last event so late deaths are in.
    step("Reading scoreboard")
    last = max([*_ticks(deaths), *_ticks(round_ends), *_ticks(event("cs_win_panel_match"))], default=0)
    scoreboard = pd.DataFrame()
    if last:
        try:
            scoreboard = parser.parse_ticks(SCOREBOARD_PROPS, ticks=[last + 3 * tickrate])
            if not len(scoreboard):
                scoreboard = parser.parse_ticks(SCOREBOARD_PROPS, ticks=[last])
        except (KeyboardInterrupt, SystemExit):
            raise
        except BaseException:
            scoreboard = pd.DataFrame()
    return RawDemo(header, deaths, hurts, round_starts, freeze_ends, round_ends, match_starts,
                   snapshots, scoreboard, tickrate, sorted(events))


# --------------------------------------------------------------------------- normalisation helpers


def _is_missing(v: Any) -> bool:
    return v is None or (isinstance(v, float) and math.isnan(v)) or v is pd.NA


def norm_steamid(sid: Any, name: Any = None) -> str | None:
    """SteamID64 as a string; bots (steamid 0) become 'BOT:<name>'; world/unknown becomes None."""
    if not _is_missing(sid):
        s = str(int(sid)) if isinstance(sid, (int, float)) else str(sid).strip()
        if s and s != "0" and s.isdigit():
            return s
    if not _is_missing(name) and str(name).strip():
        return f"BOT:{str(name).strip()}"
    return None


def _side(v: Any) -> int | None:
    """team_num / winner values -> 2 (T) or 3 (CT); accepts ints and 'T'/'CT' strings."""
    if _is_missing(v):
        return None
    if isinstance(v, str):
        v = v.strip().upper()
        return {"T": T_SIDE, "TERRORIST": T_SIDE, "CT": CT_SIDE, "2": T_SIDE, "3": CT_SIDE}.get(v)
    try:
        iv = int(v)
    except (TypeError, ValueError):
        return None
    return iv if iv in (T_SIDE, CT_SIDE) else None


def _col(df: pd.DataFrame, *names: str) -> str | None:
    """First of `names` present in df.columns (field names vary across demoparser2 versions)."""
    return next((n for n in names if n in df.columns), None)


def _ticks(df: pd.DataFrame) -> list[int]:
    return sorted(int(t) for t in df["tick"]) if "tick" in df.columns and len(df) else []


def _truthy(v: Any) -> bool:
    return not _is_missing(v) and bool(v)


# --------------------------------------------------------------------------- pure match building


def build_match(raw: RawDemo) -> ParsedMatch:
    """Build rounds, kills and the roster from raw demo tables."""
    match_start = max(_ticks(raw.match_starts), default=0)

    # ---- rounds: every round_end after the (last) match start with a real winner
    ends = raw.round_ends
    end_rows: list[tuple[int, int | None]] = []
    if len(ends):
        wcol = _col(ends, "winner", "winner_team")
        for _, r in ends.sort_values("tick").iterrows():
            tick = int(r["tick"])
            winner = _side(r[wcol]) if wcol else None
            if tick > match_start and winner is not None:
                end_rows.append((tick, winner))
    starts, lives = _ticks(raw.round_starts), _ticks(raw.freeze_ends)

    windows: list[tuple[int, int, int, int | None]] = []  # start, live, end, winner side
    prev_end = match_start
    for end_tick, winner in end_rows:
        start = max((t for t in starts if prev_end <= t <= end_tick), default=prev_end)
        live = max((t for t in lives if start <= t <= end_tick), default=start)
        windows.append((start, live, end_tick, winner))
        prev_end = end_tick
    if not windows:
        raise CorruptDemoError("No completed rounds found in demo (is it a full match demo?).")

    # ---- per-round snapshots: side and alive state of each player when the round went live
    snaps: dict[int, dict[str, tuple[int, bool, str | None, str]]] = defaultdict(dict)
    names: dict[str, str] = {}
    if len(raw.snapshots):
        ncol = _col(raw.snapshots, "name", "player_name")
        scol = _col(raw.snapshots, "steamid", "player_steamid")
        for _, r in raw.snapshots.iterrows():
            side = _side(r.get("team_num"))
            sid = norm_steamid(r[scol] if scol else None, r[ncol] if ncol else None)
            if side is None or sid is None:
                continue  # spectators, casters, unassigned
            name = str(r[ncol]) if ncol else sid
            snaps[int(r["tick"])][sid] = (side, _truthy(r.get("is_alive", True)), r.get("team_clan_name"), name)

    # ---- team identity: A = CT in round 1. Detect side swaps by majority vote vs round 1.
    first = snaps.get(windows[0][1], {})
    rounds: list[Round] = []
    team_votes: dict[str, Counter] = defaultdict(Counter)
    team_names: dict[str, str | None] = {"A": None, "B": None}
    rounds_present: Counter = Counter()

    def team_of(side: int | None, ct_team: Team) -> Team | None:
        if side is None:
            return None
        return ct_team if side == CT_SIDE else ("B" if ct_team == "A" else "A")

    last_ct: Team = "A"
    for number, (start, live, end, winner) in enumerate(windows, 1):
        snap = snaps.get(live, {})
        common = [sid for sid in snap if sid in first]
        if common:
            swapped = sum(snap[s][0] != first[s][0] for s in common) > len(common) / 2
            ct_team: Team = "B" if swapped else "A"
        else:
            ct_team = last_ct  # no overlap with round 1 (rare): keep previous orientation
        last_ct = ct_team
        alive: dict[str, list[str]] = {"A": [], "B": []}
        for sid, (side, is_alive, clan, name) in snap.items():
            team = team_of(side, ct_team)
            team_votes[sid][team] += 1
            rounds_present[sid] += 1
            names[sid] = name
            if is_alive:
                alive[team].append(sid)
            if clan and not _is_missing(clan) and not team_names[team]:
                team_names[team] = str(clan)
        rounds.append(Round(number=number, start_tick=start, live_tick=live, end_tick=end,
                            winner_team=team_of(winner, ct_team), ct_team=ct_team, alive=alive))

    def round_for(tick: int) -> Round | None:
        found = None
        for r in rounds:
            if tick >= r.start_tick:
                found = r
            else:
                break
        return found

    # ---- kills
    kills: list[Kill] = []
    deaths = raw.deaths
    if len(deaths):
        if "is_warmup_period" in deaths.columns:
            deaths = deaths[~deaths["is_warmup_period"].fillna(False).astype(bool)]
        for _, r in deaths.sort_values("tick").iterrows():
            tick = int(r["tick"])
            rnd = round_for(tick)
            if rnd is None:
                continue
            attacker = norm_steamid(r.get("attacker_steamid"), r.get("attacker_name"))
            victim = norm_steamid(r.get("user_steamid"), r.get("user_name"))
            if victim is None:
                continue
            for sid, nm in ((attacker, r.get("attacker_name")), (victim, r.get("user_name"))):
                if sid and sid not in names and not _is_missing(nm):
                    names[sid] = str(nm)
            a_team = team_of(_side(r.get("attacker_team_num")), rnd.ct_team) if attacker else None
            v_team = team_of(_side(r.get("user_team_num")), rnd.ct_team)
            for sid, team in ((attacker, a_team), (victim, v_team)):
                if sid and team:
                    team_votes[sid][team] += 0.01  # tie-breaker for leavers without snapshots
            assister = norm_steamid(r.get("assister_steamid"), r.get("assister_name"))
            flags = {f: _truthy(r.get(f)) for f in DEATH_FLAGS}
            kills.append(Kill(
                tick=tick, round=rnd.number, attacker=attacker, attacker_team=a_team, victim=victim,
                victim_team=v_team, assister=assister, weapon=str(r.get("weapon") or ""),
                headshot=flags["headshot"], noscope=flags["noscope"], thrusmoke=flags["thrusmoke"],
                wallbang=flags["penetrated"], attackerblind=flags["attackerblind"],
                flash_assist=flags["assistedflash"],
            ))

    # ---- damage (ADR): cap each hit at the victim's remaining HP; only enemy damage counts
    damage: Counter = Counter()
    hurts = raw.hurts
    if len(hurts):
        if "is_warmup_period" in hurts.columns:
            hurts = hurts[~hurts["is_warmup_period"].fillna(False).astype(bool)]
        hp: dict[tuple[int, str], int] = {}
        dcol = _col(hurts, "dmg_health", "damage")
        for _, r in hurts.sort_values("tick").iterrows():
            rnd = round_for(int(r["tick"]))
            attacker = norm_steamid(r.get("attacker_steamid"), r.get("attacker_name"))
            victim = norm_steamid(r.get("user_steamid"), r.get("user_name"))
            if rnd is None or not attacker or not victim or attacker == victim or not dcol:
                continue
            key = (rnd.number, victim)
            before = hp.get(key, 100)
            dealt = min(int(r[dcol] or 0), before)
            hp[key] = before - dealt
            if _side(r.get("attacker_team_num")) != _side(r.get("user_team_num")):
                damage[attacker] += dealt

    # ---- roster
    stats: dict[str, Counter] = defaultdict(Counter)
    for k in kills:
        stats[k.victim]["deaths"] += 1
        if k.is_enemy_kill:
            stats[k.attacker]["kills"] += 1
            stats[k.attacker]["hs"] += int(k.headshot)
        if k.assister and k.assister != k.attacker and k.victim_team and k.assister in team_votes \
                and team_votes[k.assister].most_common(1)[0][0] != k.victim_team:
            stats[k.assister]["assists"] += 1

    # Prefer the game's own end-of-match totals; fall back to event counts (e.g. for leavers)
    if len(raw.scoreboard):
        scol = _col(raw.scoreboard, "steamid", "player_steamid")
        for _, r in raw.scoreboard.iterrows():
            sid = norm_steamid(r[scol] if scol else None, r.get("name"))
            if sid not in team_votes:
                continue
            for key, prop in (("kills", "kills_total"), ("deaths", "deaths_total"), ("assists", "assists_total"),
                              ("hs", "headshot_kills_total")):
                if prop in r and not _is_missing(r[prop]):
                    stats[sid][key] = int(r[prop])
            if "damage_total" in r and not _is_missing(r["damage_total"]):
                damage[sid] = int(r["damage_total"])

    players: list[Player] = []
    for sid, votes in team_votes.items():
        team = votes.most_common(1)[0][0]
        s = stats[sid]
        players.append(Player(
            steamid=sid, name=names.get(sid, sid), team=team, team_name=team_names.get(team),
            is_bot=sid.startswith("BOT:"), kills=s["kills"], deaths=s["deaths"], assists=s["assists"],
            damage=damage[sid], hs_kills=s["hs"], rounds=rounds_present[sid] or 1,
        ))
    players.sort(key=lambda p: (p.team, -p.kills, p.name.lower()))
    return ParsedMatch(map=raw.header.get("map_name"), tickrate=raw.tickrate, team_names=team_names,
                       players=players, rounds=rounds, kills=kills)


def parse_demo(path: Path, tickrate: int = 64, progress: Callable[[str], None] | None = None) -> ParsedMatch:
    """Parse a demo file end to end."""
    return build_match(load_raw(path, tickrate, progress))
