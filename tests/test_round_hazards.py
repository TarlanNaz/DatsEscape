import json
import sys

import pytest

from tools.round_hazards import analyze, main


def frame(turn, hp=100, coins=0, pos=(5, 6), **move):
    arena = dict(roundId="first", turnNo=turn, size=[21, 13])
    if hp is not None:
        arena["mice"] = [dict(id="a", hp=hp, position=list(pos), speed=8, pocket={"coins": coins})]
    if move:
        arena["moves"] = [dict(mouseId="a", **move)]
    return arena


def hatch():
    return frame(1, hp=50, action="move", completed=False, reason="trap", alive=True)


def test_fifth_turn_included_but_sixth_excluded():
    history = [frame(0), hatch(), frame(2, action="heal", completed=True, alive=True),
               frame(3), frame(4), frame(5)]
    fatal = frame(6, None, alive=False, reason="trap")
    result = analyze([*history, fatal])
    assert result["totals"]["heals"] == 1
    assert result["injuries"]["hatch"] == dict(dead=1, healed=1, survived=0, unknown=0)
    late = analyze([*history, frame(6), dict(fatal, turnNo=7)])
    assert late["injuries"]["hatch"]["survived"] == 1
    assert late["totals"]["trap_deaths"] == 1


@pytest.mark.parametrize("event", [
    [], [frame(2, None)], [frame(2, None, alive=True)],
    [frame(2, None, action="recall", alive=False)],
    [frame(2, None, reason="recalled", alive=False)],
    [frame(3, None, reason="trap", alive=False)],
])
def test_incomplete_follow_up_excludes_unknowns_and_reused_ids(event):
    result = analyze([frame(0), hatch(), *event, frame(4), frame(5), frame(6)])
    assert result["injuries"]["hatch"] == dict(dead=0, healed=0, survived=0, unknown=1)
    assert result["totals"]["deaths"] == 0


def test_ambiguous_damage_and_death_do_not_identify_a_trap_type():
    result = analyze([frame(1), frame(2, hp=20, reason="trap", alive=True),
                      frame(3, hp=20, coins=2, reason="trap", alive=True),
                      frame(4, None, reason="trap", alive=False)])
    assert result["totals"]["trap_deaths"] == 1
    assert result["totals"]["coins_before_trap_deaths"] == 2
    assert result["totals"]["carriers_killed_by_traps"] == 1
    assert not any(sum(group.values()) for group in result["injuries"].values())


@pytest.mark.parametrize(("ball", "source"), [
    (dict(position=[6, 0], facing="down"), "current"),
    (dict(position=[6, 0], facing="right"), "earlier_only"),
    (dict(position=[8, 6], facing="up"), "earlier_only"),
])
def test_possible_ball_uses_only_past_sightings_and_possible_mouse_path(ball, source):
    earlier = dict(frame(0), traps=[dict(type="ball", position=[17, 6], facing="left")])
    current = dict(frame(1), traps=[dict(ball, type="ball")])
    hit = frame(2, hp=25, action="move", completed=True, alive=True, pos=(7, 6), steps=2)
    hit["traps"] = [dict(type="ball", position=[6, 6], facing="left")]
    result = analyze([earlier, current, hit, frame(3, None, alive=False, reason="dead")])
    assert result["possible_ball_sightings"][source] == 1
    assert result["injuries"]["possible_ball"]["dead"] == 1
    gap = analyze([dict(earlier, turnNo=-1), frame(1), hit])
    assert gap["possible_ball_sightings"]["none"] == 1


def test_cheese_visibility_before_death_excludes_other_lives_and_distant_cells():
    cheese = dict(frame(0), cheese=[[13, 6]])
    fatal = frame(2, None, alive=False, reason="trap")
    result = analyze([cheese, dict(hatch(), cheese=[[14, 6]]), fatal])
    assert result["before_trap_death"] == dict(
        low_hp=1, in_pocket=0, current=0, earlier_only=1, none=0,
    )
    respawn = dict(frame(2, hp=25), cheese=[[5, 5]])
    respawn["mice"][0]["pocket"]["cheese"] = 1
    new = analyze([cheese, frame(1, None), respawn, dict(fatal, turnNo=3)])
    assert new["before_trap_death"]["current"] == new["before_trap_death"]["in_pocket"] == 1
    del respawn["cheese"]
    assert analyze([cheese, frame(1, None), respawn, dict(fatal, turnNo=3)])[
        "before_trap_death"
    ]["none"] == 1


def test_carriers_are_grouped_by_continuous_possession():
    result = analyze([frame(0, coins=1), frame(1, coins=2, pos=(7, 6)), frame(2, None),
                      frame(3, coins=5, pos=(10, 5)), frame(6, coins=1, pos=(8, 6))])
    assert result["totals"]["missing_outcomes"] == 1
    assert result["totals"]["mouse_turns"] == 2
    assert result["cargo"] == dict(
        stretches=3, max_coins=5, median_min_radius=2,
        closest=dict(turn=3, position=[10, 5], coins=5, radius=1),
    )


@pytest.mark.parametrize("records", [
    [], [frame(1), frame(1)], [frame(1), frame(0)],
    [frame(1), dict(frame(2), roundId="next")], [frame(1), dict(frame(2), size=[3, 5])],
])
def test_refuse_mixed_or_invalid_input(records):
    with pytest.raises(ValueError):
        analyze(records)


def test_cli_separates_recordings_with_same_aliases(tmp_path, monkeypatch, capsys):
    argv = ["round_hazards"]
    for i, record in enumerate([frame(0), hatch()]):
        folder = tmp_path / str(i)
        folder.mkdir()
        (folder / f"entity-0-{i:06}.json").write_text(json.dumps(record), encoding="utf-8")
        argv.append(str(folder))
    monkeypatch.setattr(sys, "argv", argv)
    main()
    reports = json.loads(capsys.readouterr().out)
    assert len(reports) == 2
    assert all(r["totals"]["mouse_turns"] == 0 for r in reports)
