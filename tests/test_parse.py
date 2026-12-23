from clipper.parse import build_match, norm_steamid

from . import fakematch as fm


def test_norm_steamid() -> None:
    assert norm_steamid(76561198000000001) == "76561198000000001"
    assert norm_steamid("76561198000000001") == "76561198000000001"
    assert norm_steamid(0, "BOT Kurt") == "BOT:BOT Kurt"
    assert norm_steamid(None, None) is None
    assert norm_steamid(float("nan"), "") is None


def test_rounds_sides_and_winners() -> None:
    m = build_match(fm.build())
    assert m.map == "de_mirage"
    assert [r.number for r in m.rounds] == [1, 2, 3]
    assert [r.ct_team for r in m.rounds] == ["A", "A", "B"]
    assert [r.winner_team for r in m.rounds] == ["A", "B", "A"]
    assert sorted(m.rounds[0].alive["A"]) == sorted(fm.A)
    assert m.team_names == {"A": "team_A1", "B": "team_B1"}


def test_roster_and_stats() -> None:
    m = build_match(fm.build())
    by_name = {p.name: p for p in m.players}
    assert "caster" not in by_name  # spectators dropped
    assert len(m.players) == 10
    a1, b2 = by_name["A1"], by_name["B2"]
    assert a1.team == "A" and b2.team == "B"
    assert (a1.kills, a1.deaths) == (8, 1)  # warmup kill ignored
    assert a1.hs_kills == 4
    assert a1.damage == 100  # 150 dmg capped at remaining HP
    assert by_name["A2"].damage == 0  # team damage ignored
    assert (b2.kills, b2.deaths) == (7, 2)
    assert a1.rounds == 3 and a1.adr == round(100 / 3, 1)


def test_kills_are_team_relative_after_swap() -> None:
    m = build_match(fm.build())
    r3 = [k for k in m.kills if k.round == 3]
    assert all(k.attacker_team != k.victim_team for k in r3)
    assert {k.attacker_team for k in r3 if k.attacker in fm.A} == {"A"}
    assert len(m.kills) == 19
