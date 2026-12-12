"""Reproduce the lost ball on the second map and test forecast expiry."""

import pytest

from escape.game import valid_commands
from escape.strategy import plan
from escape.world import World


def arena(turn, **fields):
    return {"roundId": "round", "turnNo": turn, "size": [823, 823], **fields}


def ball(x, y, facing="right"):
    return {"type": "ball", "position": [x, y], "facing": facing}


def test_second_round_reflection_blocks_a_collect_route_for_one_turn():
    # The wall, ball and mouse start are from frames 30 and 31. Reduce the
    # corridors to two choices, putting a synthetic coin on the old route.
    world = World()
    world.observe(arena(30, traps=[ball(552, 63, "down")], walls=[[552, 69]],
                        cells=[[552, y] for y in range(63, 69)]))
    assert world.balls == {(552, y) for y in range(63, 69)}
    snapshot = arena(
        31,
        mice=[dict(id="a", hp=100, position=[556, 65], speed=8, facing="down")],
        cells=[[x, 64] for x in range(553, 559)] + [[558, 65]],
        coins=[[552, 66]],
    )
    world.observe(snapshot)
    assert world.balls == {(552, y) for y in range(61, 68)}
    body = plan(world, snapshot)
    assert valid_commands(snapshot, body)
    assert body["mice"] and not any(tuple(p) in world.balls for p in body["mice"][0]["path"])
    assert not world.traps
    later = dict(snapshot, turnNo=32)
    world.observe(later)
    assert not world.balls
    assert plan(world, later)["mice"][0]["path"][-1] == [552, 66]


def test_repeated_frame_does_not_consume_history_and_a_new_wall_changes_the_bounce():
    world = World()
    world.observe(arena(2, traps=[ball(10, 4)]))
    assert not world.observe(arena(2))
    world.observe(arena(3, walls=[[15, 4]]))
    assert world.balls == {(x, 4) for x in range(6, 13)}
    assert (15, 4) in world.walls
    assert (12, 4) not in world.floor


@pytest.mark.parametrize("next_frame", [
    arena(3), arena(2, roundId="new"), arena(2, cells=[[16, 4]]),
])
def test_gaps_round_changes_and_visible_empty_cells_cancel_predictions(next_frame):
    world = World()
    world.observe(arena(1, traps=[ball(10, 4)]))
    world.observe(next_frame)
    assert not world.balls


def test_new_sighting_overrides_prediction_without_erasing_other_balls():
    world = World()
    world.observe(arena(1, traps=[ball(10, 4), ball(30, 7)]))
    world.observe(arena(2, traps=[ball(16, 4, "left")]))
    assert world.balls == {(x, 4) for x in range(10, 17)} | {(x, 7) for x in range(36, 43)}
    world.observe(arena(3))
    assert world.balls == {(x, 4) for x in range(4, 11)}


def test_nonfatal_hatch_report_wins_over_a_projected_ball():
    world = World()
    world.observe(arena(1, traps=[ball(10, 4)]))
    world.observe(arena(2, mice=[dict(id="a", position=[17, 4])]))
    assert (17, 4) in world.balls
    world.remember({"mice": [{"id": "a", "heal": 1}]})
    world.observe(arena(3, moves=[dict(mouseId="a", reason="trap", alive=True, steps=0)]))
    assert world.traps == {(17, 4): 2}
    assert not world.balls


def test_collect_then_cross_after_hidden_ball_passes():
    # The vertical ball crosses the only known route to the exit on turn 1.
    # Its true trajectory is independent of the planner's prediction.
    world = World()
    position = [0, 9]
    coin = [1, 9]
    exit_cell = [5, 9]
    cargo = 0
    moves = []
    for turn in range(3):
        mouse = dict(id="a", hp=50, position=position, speed=4, facing="right",
                     pocket={"coins": cargo})
        snapshot = arena(turn, size=[11, 19], mice=[mouse], moves=moves,
                         cells=[[x, 9] for x in range(6)])
        if turn == 0:
            snapshot.update(traps=[ball(3, 0, "down")], coins=[coin],
                            evacuationCells=[exit_cell])
        world.observe(snapshot)
        body = plan(world, snapshot)
        assert valid_commands(snapshot, body)
        world.remember(body)
        path = body["mice"][0].get("path", []) if body["mice"] else []
        actual_ball = {(3, y) for y in range(turn * 6, turn * 6 + 7)}
        assert actual_ball.isdisjoint(map(tuple, [position, *path]))
        moves = []
        if path:
            position = path[-1]
            moves.append(dict(mouseId="a", action="move", alive=True, completed=True,
                              steps=len(path), requested=len(path), position=position))
        if position == coin:
            cargo = 1
        assert cargo == 1
        if turn == 1:
            assert position[0] < 3
    assert position == exit_cell and cargo == 1
