"""A hand-built 3-round match in demoparser2's table shapes, for parse + highlight tests.

Teams: A1..A5 start CT (team_num 3), B1..B5 start T (team_num 2).
- warmup: a kill at tick 50 (must be ignored); match starts at tick 100
- R1 (CT win): A1 aces B1..B5, first three are headshots (headshot streak)
- R2 (T win):  B1 opens on A1 with an AWP noscope; B2 kills A2-A4 (3k);
               A5 is left 1v5, kills B3 and B4, then dies (lost clutch -> 2k)
- R3 (sides swapped, T win = team A): B2 kills A2-A5 (4k);
               A1 is left 1v5, kills B1, B2 (wallbang), B3 and the round is won (1v5 clutch)
"""

from __future__ import annotations

import pandas as pd

from clipper.parse import RawDemo

A = [f"7656119800000000{i}" for i in range(1, 6)]
B = [f"7656119900000000{i}" for i in range(1, 6)]
NAMES = {**{s: f"A{i}" for i, s in enumerate(A, 1)}, **{s: f"B{i}" for i, s in enumerate(B, 1)}}
SPECTATOR = "76561197000000001"


def _death(tick, att, vic, a_side, v_side, weapon="ak47", hs=False, noscope=False, pen=0, warm=False):
    return dict(tick=tick, attacker_steamid=att, attacker_name=NAMES.get(att), attacker_team_num=a_side,
                user_steamid=vic, user_name=NAMES.get(vic), user_team_num=v_side, assister_steamid=None,
                weapon=weapon, headshot=hs, noscope=noscope, thrusmoke=False, penetrated=pen,
                attackerblind=False, assistedflash=False, is_warmup_period=warm)


def build() -> RawDemo:
    deaths = [_death(50, A[0], B[0], 3, 2, warm=True)]
    # R1: A on CT (3)
    for i, t in enumerate((300, 350, 400, 450, 500)):
        deaths.append(_death(t, A[0], B[i], 3, 2, hs=i < 3))
    # R2
    deaths.append(_death(1300, B[0], A[0], 2, 3, weapon="awp", noscope=True))
    for i, t in enumerate((1400, 1500, 1600), 1):
        deaths.append(_death(t, B[1], A[i], 2, 3))
    deaths.append(_death(1700, A[4], B[2], 3, 2))
    deaths.append(_death(1750, A[4], B[3], 3, 2))
    deaths.append(_death(1800, B[4], A[4], 2, 3))
    # R3: sides swapped, A on T (2)
    for i, t in enumerate((2300, 2400, 2500, 2600), 1):
        deaths.append(_death(t, B[1], A[i], 3, 2))
    deaths.append(_death(2700, A[0], B[0], 2, 3))
    deaths.append(_death(2750, A[0], B[1], 2, 3, pen=1))
    deaths.append(_death(2800, A[0], B[2], 2, 3, hs=True))

    snaps = []
    for tick, a_side in ((200, 3), (1200, 3), (2200, 2)):
        b_side = 5 - a_side
        for s in A:
            snaps.append(dict(tick=tick, steamid=s, name=NAMES[s], team_num=a_side, is_alive=True,
                              team_clan_name="team_A1" if a_side == 3 or tick == 2200 else None))
        for s in B:
            snaps.append(dict(tick=tick, steamid=s, name=NAMES[s], team_num=b_side, is_alive=True,
                              team_clan_name="team_B1"))
        snaps.append(dict(tick=tick, steamid=SPECTATOR, name="caster", team_num=1, is_alive=False,
                          team_clan_name=None))

    hurts = pd.DataFrame([
        dict(tick=300, attacker_steamid=A[0], attacker_team_num=3, user_steamid=B[0], user_team_num=2,
             dmg_health=150, health=0, is_warmup_period=False),
        dict(tick=320, attacker_steamid=A[1], attacker_team_num=3, user_steamid=A[2], user_team_num=3,
             dmg_health=20, health=80, is_warmup_period=False),  # team damage: not counted
    ])
    return RawDemo(
        header={"map_name": "de_mirage", "server_name": "FACEIT"},
        deaths=pd.DataFrame(deaths),
        hurts=hurts,
        round_starts=pd.DataFrame({"tick": [110, 1100, 2100]}),
        freeze_ends=pd.DataFrame({"tick": [200, 1200, 2200]}),
        round_ends=pd.DataFrame({"tick": [1000, 2000, 3000], "winner": [3, "T", 2], "reason": [8, 9, 1]}),
        match_starts=pd.DataFrame({"tick": [20, 100]}),
        snapshots=pd.DataFrame(snaps),
    )
