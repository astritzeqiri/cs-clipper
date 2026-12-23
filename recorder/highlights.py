#!/usr/bin/env python3
"""
Demo -> highlight jobs for one player (uses demoparser2; needs the .venv).

    .venv\\Scripts\\python.exe highlights.py <demo.dem> <player name or SteamID64> [--out jobs.json]

Lists the player's kills (warmup excluded), groups them into clips with
clip_service.jobs_from_kills (multi-kills within --merge-gap seconds become one
clip) and writes a jobs file for `recorder.py --jobs`.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import asdict
from pathlib import Path

from demoparser2 import DemoParser

from clip_service import jobs_from_kills


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("demo")
    ap.add_argument("player", help="in-game name (case-insensitive) or SteamID64")
    ap.add_argument("--out", default=None)
    ap.add_argument("--pad-before", type=float, default=3.0)
    ap.add_argument("--pad-after", type=float, default=2.0)
    ap.add_argument("--merge-gap", type=float, default=5.0)
    ap.add_argument("--min-kills", type=int, default=1, help="only clips with >= N kills")
    a = ap.parse_args(argv)

    demo = str(Path(a.demo).resolve())
    p = DemoParser(demo)
    header = p.parse_header()

    # players: name <-> steamid (from the last tick's player info)
    info = p.parse_player_info()
    players = {str(r["steamid"]): r["name"] for _, r in info.iterrows()}
    target = a.player.strip()
    if target.isdigit():
        sid = target
    else:
        hits = [s for s, n in players.items() if n.lower() == target.lower()] or \
               [s for s, n in players.items() if target.lower() in n.lower()]
        if len(hits) != 1:
            print(f"player {target!r} matched {len(hits)} players. All players:")
            for s, n in sorted(players.items(), key=lambda x: x[1].lower()):
                print(f"  {n:<24} {s}")
            return 2
        sid = hits[0]
    name = players.get(sid, sid)

    deaths = p.parse_event("player_death", other=["total_rounds_played", "is_warmup_period"])
    deaths = deaths[(deaths["attacker_steamid"].astype(str) == sid)
                    & (deaths["user_steamid"].astype(str) != sid)
                    & (~deaths["is_warmup_period"].astype(bool))]
    if deaths.empty:
        print(f"no kills for {name} ({sid})")
        return 1

    print(f"demo: {Path(demo).name}  map: {header.get('map_name')}")
    print(f"player: {name}  steamid: {sid}  kills: {len(deaths)}")
    print(f"{'tick':>7} {'rnd':>3}  {'weapon':<14} {'hs':<2} victim")
    for _, k in deaths.sort_values("tick").iterrows():
        print(f"{int(k['tick']):>7} {int(k['total_rounds_played']) + 1:>3}  "
              f"{str(k['weapon']):<14} {'HS' if k['headshot'] else '':<2} {k['user_name']}")

    jobs = jobs_from_kills(demo, sid, deaths["tick"].tolist(), player_name=name,
                           pad_before_s=a.pad_before, pad_after_s=a.pad_after,
                           merge_gap_s=a.merge_gap)
    rounds = dict(zip(deaths["tick"].astype(int), deaths["total_rounds_played"].astype(int) + 1))
    safe = re.sub(r"[^A-Za-z0-9_-]", "_", name)
    out_jobs = []
    for j in jobs:
        n = sum(1 for t in rounds if j.start_tick <= t <= j.end_tick)
        if n < a.min_kills:
            continue
        j.job_id = f"{safe}_r{rounds[j.start_tick]:02d}_{n}k_t{j.start_tick}"
        out_jobs.append(asdict(j))

    out = Path(a.out or f"jobs_{safe}.json")
    out.write_text(json.dumps(out_jobs, indent=2), encoding="utf-8")
    secs = sum((j["end_tick"] + j["pad_after_ticks"] - j["start_tick"] + j["pad_before_ticks"])
               for j in out_jobs) / 64
    print(f"\n{len(out_jobs)} clips ({secs:.0f} s of footage) -> {out}")
    for j in out_jobs:
        print("  ", j["job_id"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
