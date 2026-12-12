import json
from pathlib import Path

import pytest

from tools.check_arena import audit


FIXTURES = Path(__file__).parent / "fixtures" / "arena"


def snapshot(turn=0, **changes):
    return {"size": [5, 3], "roundId": "r", "turnNo": turn, "nextTurnIn": 1.5, **changes}


def mouse(**changes):
    return {"id": "a", "position": [3, 1], "speed": 8, "facing": "right", **changes}


def result(**changes):
    return {"mouseId": "a", "position": [4, 1], "action": "move", "facing": "right",
            "alive": True, "completed": True, "requested": 1, "steps": 1, **changes}


def recording(folder, *frames):
    for i, frame in enumerate(frames):
        (folder / f"{i:03}.json").write_text(json.dumps(frame), encoding="utf-8")
    return audit(folder)


def test_final_excerpts():
    counts = audit(FIXTURES)
    assert counts["frames"] == 11 and counts["pairs"] == 5
    assert counts["moves"] == counts["matched"] == 5
    assert counts["immunity:0->7"] == counts["one_step:up"] == 1
    assert counts["dash_facing"] == counts["distant_bags_with_zeros"] == 1
    for reason in ("teleport", "trap", "spawn"):
        assert counts["reason:" + reason] == 1


@pytest.mark.parametrize("changes,field", [
    ({"size": [True, 3]}, "size"),
    ({"turnNo": False}, "turnNo"),
    ({"nextTurnIn": float("nan")}, "nextTurnIn"),
    ({"cells": [[4, 3]]}, "cells"),
    ({"walls": [[-1, 0]]}, "walls"),
    ({"evacuationCells": [[1.0, 0]]}, "evacuationCells"),
    ({"traps": [{"type": "ball", "facing": "south", "position": [1, 1]}]}, "facing"),
    ({"mice": [mouse(), mouse()]}, "duplicate"),
    ({"enemy": [mouse(id="e", seenBy=["somebody"])]}, "seenBy"),
    ({"moves": [result(steps=2)]}, "steps"),
    ({"moves": [result(alive=1)]}, "alive"),
    ({"moves": [result(), result()]}, "mouseId"),
    ({"moves": [result()], "mice": [mouse()]}, "position differs"),
    ({"moves": [result()], "mice": [mouse(position=[4, 1], facing="up")]}, "facing differs"),
])
def test_bad_frame_reports_field(tmp_path, changes, field):
    with pytest.raises(ValueError, match=field):
        recording(tmp_path, snapshot(**changes))


@pytest.mark.parametrize("changes,field", [
    ({"mouseId": "missing"}, "mouseId"),
    ({"facing": "left"}, "one-step facing"),
    ({"action": "dash", "facing": "down"}, "dash facing"),
    ({"requested": 9}, "speed"),
    ({"requested": 2, "steps": 2}, "displacement"),
])
def test_cross_frame_mismatch(tmp_path, changes, field):
    with pytest.raises(ValueError, match=field):
        recording(tmp_path, snapshot(mice=[mouse()]), snapshot(1, moves=[result(**changes)]))


def test_exit_memory_is_round_local_even_when_frames_are_missing(tmp_path):
    counts = recording(tmp_path,
                       snapshot(mice=[mouse()], evacuationCells=[[4, 1]]),
                       snapshot(3, moves=[result(mouseId="b")]),
                       snapshot(0, roundId="new", moves=[result()]))
    assert counts["pairs"] == 0
    assert counts["possible_exits"] == counts["alive_missing"] == 1
    assert counts["matched"] == 0


def test_death_on_exit_is_not_an_evacuation(tmp_path):
    counts = recording(tmp_path, snapshot(mice=[mouse()], evacuationCells=[[4, 1]]),
                       snapshot(1, moves=[result(alive=False, completed=False, reason="trap")]))
    assert counts["possible_exits"] == counts["alive_missing"] == 0
    assert counts["not_alive"] == 1


def test_exit_requires_both_landing_and_disappearance(tmp_path):
    counts = recording(tmp_path,
                       snapshot(mice=[mouse()], evacuationCells=[[4, 1]]),
                       snapshot(1, mice=[mouse(position=[4, 1])], moves=[result()]))
    assert counts["still_on_exit"] == 1 and counts["possible_exits"] == 0


def test_disappearing_on_remembered_exit_after_one_step(tmp_path):
    counts = recording(tmp_path, snapshot(mice=[mouse()], evacuationCells=[[4, 1]]),
                       snapshot(1, moves=[result()]))
    assert counts["possible_exits"] == counts["one_step:right"] == 1
    assert counts["alive_missing"] == counts["still_on_exit"] == 0


@pytest.mark.parametrize("next_frame,field", [
    (snapshot(1, size=[4, 3]), "size changed"),
    (snapshot(0), "turnNo order"),
])
def test_recording_order_and_map_size(tmp_path, next_frame, field):
    with pytest.raises(ValueError, match=field):
        recording(tmp_path, snapshot(), next_frame)


def test_missing_personal_vision_and_empty_arrays_are_optional(tmp_path):
    counts = recording(tmp_path, snapshot(enemy=[mouse(id="e")]), snapshot(1))
    assert counts["enemy_without_seenBy"] == 1 and counts["frames"] == 2


@pytest.mark.parametrize("path", [[], [[2, 0]], [[3, 1]], [[4, 1], [5, 1]]])
def test_recorded_path_starts_at_mouse_and_stays_inside(tmp_path, path):
    with pytest.raises(ValueError, match="acceptedPaths"):
        recording(tmp_path, snapshot(mice=[mouse()], acceptedPaths={"a": path}))


@pytest.mark.parametrize("change,field", [
    ({"requested": 4}, "requested"),
    ({"position": [2, 2]}, "position"),
    ({"facing": "right"}, "facing"),
])
def test_check_exact_prefix_even_when_distance_is_possible(tmp_path, change, field):
    first = snapshot(mice=[mouse()], acceptedPaths={"a": [[4, 1], [4, 2], [3, 2]]})
    move = result(requested=3, steps=2, position=[4, 2], facing="down",
                  completed=False, reason="spawn")
    with pytest.raises(ValueError, match=field + " differs from acceptedPaths"):
        recording(tmp_path, first, snapshot(1, moves=[move | change]))


def test_recorded_paths_are_checked_only_across_neighboring_frames(tmp_path):
    first = snapshot(mice=[mouse()], acceptedPaths={"a": [[4, 1]]})
    teleported = result(reason="teleport", position=[0, 0], completed=False)
    counts = recording(tmp_path, first, snapshot(1, moves=[teleported]),
                       dict(first, turnNo=2), snapshot(3),
                       dict(first, turnNo=4), snapshot(6, moves=[result(requested=4)]))
    assert counts["recorded_paths"] == 3
    assert counts["checked_paths"] == counts["paths_without_result"] == 1
    assert counts["paths_without_next_frame"] == 1


def test_bad_json_does_not_print_data(tmp_path):
    with pytest.raises(ValueError, match="no JSON"):
        audit(tmp_path)
    (tmp_path / "bad.json").write_text("private data", encoding="utf-8")
    with pytest.raises(ValueError, match="bad.json") as error:
        audit(tmp_path)
    assert "private data" not in str(error.value)
