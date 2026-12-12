"""Offline checks for ball sightings, reflection and path ambiguity."""

from tools.ball_forecast import project, unavoidable
from tools.round_hazards import analyze


def test_second_round_turns_30_to_32():
    # Minimal slice of the second map. Only one of the three survivors is needed.
    ball = dict(type="ball", position=[552, 63], facing="down")
    size = [823, 823]
    assert project(ball, 1, {(552, 69)}, size) == {(552, y) for y in range(61, 68)}

    def frame(turn, pos, hp, **extra):
        return dict(roundId="r", size=size, turnNo=turn,
                    mice=[dict(id="m", position=pos, hp=hp)], **extra)

    sighting = frame(30, [559, 60], 100, traps=[ball], walls=[[552, 69]])
    before = frame(31, [556, 65], 100)
    result = frame(32, [552, 67], 25, moves=[
        dict(mouseId="m", action="move", completed=True, alive=True, steps=8, facing="down"),
    ])
    counts = analyze([sighting, before, result])["ball_forecast"]
    assert counts[0]["warned_loss_75"] == 0
    assert counts[1]["warned_loss_75"] == counts[5]["warned_loss_75"] == 1
    assert counts[1]["loss_75"] == 1

    # No projection through a missing turn or using a wall first seen at the end.
    gap = analyze([dict(sighting, turnNo=29), before, result])
    assert gap["ball_forecast"][5]["warned_loss_75"] == 0
    future = analyze([dict(sighting, walls=[]), before, dict(result, walls=[[552, 69]])])
    assert future["ball_forecast"][1]["warned_loss_75"] == 0


def test_different_paths_to_same_end_may_avoid_a_warning():
    # Can go right or down first. The final step must be right.
    args = ((0, 0), (2, 1), 3, "right", {(1, 0)})
    assert not unavoidable(*args, set(), (3, 2))
    assert unavoidable(*args, {(0, 1)}, (3, 2))
    assert unavoidable((0, 0), (2, 1), 3, "down", {(1, 0)}, set(), (3, 2))


def test_start_is_not_a_step_but_revisiting_it_can_be_required():
    args = ("right", {(0, 0)}, set(), (2, 1))
    assert not unavoidable((0, 0), (1, 0), 1, *args)
    assert unavoidable((0, 0), (1, 0), 3, *args)


def test_control_group_excludes_caps_and_incomplete_moves():
    mice = [dict(id=i, hp=100, position=[2, i], equipment={"cap": i == 1}) for i in range(3)]
    before = dict(roundId="r", turnNo=10, size=[9, 3], mice=mice,
                  traps=[dict(type="ball", facing="down", position=[3, 0])])
    after = dict(roundId="r", turnNo=11, size=[9, 3],
                 mice=[dict(m, position=[3, i]) for i, m in enumerate(mice)],
                 moves=[dict(mouseId=i, action="move", alive=True, completed=i != 2,
                             facing="right", steps=1) for i in range(3)])
    counts = analyze([before, after])["ball_forecast"]
    assert counts[0]["unchanged"] == counts[0]["warned_unchanged"] == 1


def test_confirmed_path_resolves_ambiguous_movement():
    before = dict(roundId="r", turnNo=7, size=[9, 9],
                  mice=[dict(id="m", position=[0, 0], hp=100)],
                  traps=[dict(type="ball", position=[1, 0], facing="right")])
    after = dict(roundId="r", turnNo=8, size=[9, 9],
                 mice=[dict(id="m", position=[2, 1], hp=25)],
                 moves=[dict(mouseId="m", action="move", completed=True, alive=True,
                             steps=3, requested=3, position=[2, 1], facing="right")])
    legacy = analyze([before, after])["ball_forecast"]
    assert legacy["paths"]["inferred"] == 1
    assert legacy[0]["warned_loss_75"] == 0

    # Both paths have the same endpoints and final direction. Only one crossed.
    for path, warnings in [([[1, 0], [1, 1], [2, 1]], 1), ([[0, 1], [1, 1], [2, 1]], 0)]:
        before["acceptedPaths"] = {"m": path}
        report = analyze([before, after])["ball_forecast"]
        assert report["paths"]["recorded"] == 1
        assert report[0]["warned_loss_75"] == warnings

    for path in [[], [[0, 1], [2, 0], [2, 1]], [[1, 0], [2, 0], [2, 1]],
                 [[1, 0], [1, 1], [1, 2]], [[True, 0], [1, 1], [2, 1]]]:
        before["acceptedPaths"] = {"m": path}
        report = analyze([before, after])["ball_forecast"]
        assert report["paths"] == {"inconsistent": 1, "recorded": 0, "inferred": 0}
        assert report[0]["loss_75"] == 0
