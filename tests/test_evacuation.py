"""Reproduce the collect strategy's decisions near the end of a round."""

import json
import sys

import httpx
import pytest

from escape.__main__ import main
from escape.api import Client
from escape.game import Bot, valid_commands
from escape.patrol import patrol
from escape.strategy import plan
from escape.world import World


def corridor(*, coins=1, hp=100, cheese=0, speed=8, belt=0, **fields):
    mouse = dict(id="a", hp=hp, speed=speed, facing="right", position=[1, 1],
                 pocket=dict(coins=coins, cheese=cheese), equipment=dict(belt=belt))
    # Only the far end of this corridor leads to unexplored space.
    return dict(roundId="round", turnNo=70, nextTurnIn=1.5, size=[21, 3],
                cells=[[x, 1] for x in range(1, 10)], mice=[mouse],
                walls=[[x, y] for x in range(10) for y in (0, 2)] + [[0, 1]], **fields)


def decide(frame, last_turn=None, world=None):
    world = world or World()
    assert world.observe(frame)
    body = plan(world, frame, last_turn=last_turn)
    assert valid_commands(frame, body)
    return body["mice"]


def test_last_move_includes_exit_instead_of_healing():
    a = corridor(hp=25, cheese=1, evacuationCells=[[7, 1]])
    assert decide(a, 70)[0]["path"][-1] == [7, 1]
    for last in (71, None, 69):
        assert decide(a, last) == [{"id": "a", "heal": 1}]


def test_count_actual_steps_around_wall_and_remember_exit():
    a = corridor(hp=50, cheese=1, speed=4, evacuationCells=[[5, 1]])
    a.update(cells=[[1, 1], [1, 2], [2, 2], [3, 2], [4, 2], [5, 2], [5, 1]],
             walls=[[2, 1], [3, 1], [4, 1]])
    # Four steps in a straight line, six through the open corridor.
    w = World()
    cmd = decide(a, 71, w)[0]
    assert cmd["path"] == [[1, 2], [2, 2], [3, 2], [4, 2]]
    a.pop("evacuationCells")
    a["mice"][0]["position"] = [4, 2]
    a["turnNo"] += 1
    assert decide(a, 71, w)[0]["path"] == [[5, 2], [5, 1]]


def test_pickup_needs_its_own_turn_and_must_leave_time_to_finish():
    a = corridor(coins=0, speed=4, evacuationCells=[[9, 1]])
    a["coins"] = [[2, 1], [5, 1]]
    # The first coin would leave seven steps with only one move left.
    assert decide(a, 71)[0]["path"][-1] == [5, 1]
    assert decide(a, 72)[0]["path"][-1] == [2, 1]
    a["mice"][0]["speed"] = 8
    assert decide(a, 70)[0]["path"][-1] == [9, 1]


@pytest.mark.parametrize("options", [
    {"coins": 5}, {"coins": 7, "belt": 1}, {"hp": 50},
    {"enemy": [dict(id="rival", position=[6, 1], hp=100, facing="left")]},
])
def test_carrier_heads_toward_centre_without_stopping_for_loot(options):
    a = corridor(**options, bags=[{"position": [2, 1]}])
    a["coins"] = [[3, 1]]
    assert decide(a)[0]["path"][-1] == [9, 1]


def test_belt_and_time_budget_before_exit_discovery():
    a = corridor(coins=5, belt=1)
    a["coins"] = [[2, 1]]
    assert decide(a)[0]["path"][-1] == [2, 1]
    assert decide(a, 71)[0]["path"][-1] == [9, 1]


def test_healthy_carrier_picks_up_supplies_without_a_detour():
    a = corridor(bags=[{"position": [1, 2]}])
    a["walls"].remove([1, 2])
    assert decide(a)[0]["path"][-1] == [9, 1]
    a["cheese"] = [[3, 1]]
    assert decide(a)[0]["path"][-1] == [3, 1]


def test_wounded_carrier_only_stops_for_fresh_cheese_with_time_to_heal():
    a = corridor(hp=25)
    a["cheese"] = [[3, 1]]
    assert decide(a, 72)[0]["path"][-1] == [3, 1]
    assert decide(a, 71)[0]["path"][-1] == [9, 1]
    w = World()
    w.observe(a)
    a.pop("cheese")
    a["turnNo"] += 1
    a["cells"].remove([3, 1])
    assert decide(a, world=w)[0]["path"][-1] == [9, 1]


def test_reachable_exit_wins_over_nearer_hazard_and_standing_ally():
    a = corridor(evacuationCells=[[3, 1], [4, 2], [6, 1]])
    a["mice"].append(dict(id="b", position=[3, 1], hp=25, speed=0, pocket={"cheese": 1}))
    w = World()
    w.traps[(4, 2)] = 2
    w.round_id = a["roundId"]
    cmds = decide(a, 70, w)
    assert cmds[0]["path"][-1] == [6, 1]
    assert cmds[1] == {"id": "b", "heal": 1}


def test_carriers_can_cross_reserved_exit_to_reach_next_one():
    a = corridor(coins=5, evacuationCells=[[5, 1], [6, 1]])
    a["mice"].append(dict(id="b", position=[2, 1], hp=25, speed=4,
                          pocket={"coins": 2, "cheese": 1}))
    first, second = decide(a, 70)
    assert first["path"][-1] == [5, 1]
    assert second["path"][-2:] == [[5, 1], [6, 1]]


def test_equal_length_route_keeps_last_two_moves_around_healing_ally():
    a = corridor(coins=3, speed=4, evacuationCells=[[5, 5]])
    a.update(size=[11, 11], cells=[[x, y] for x in range(1, 6) for y in range(1, 6)], walls=[])
    a["mice"].append(dict(id="b", position=[1, 5], hp=50, speed=4, pocket={"cheese": 1}))
    w = World()
    first, ally = decide(a, 71, w)
    assert ally == {"id": "b", "heal": 1}
    assert len(first["path"]) == 4 and first["path"][-1] != [1, 5]
    a["turnNo"] += 1
    a["mice"][0]["position"] = first["path"][-1]
    a["mice"][1].update(hp=100, pocket={})
    a.pop("evacuationCells")
    assert decide(a, 71, w)[0]["path"][-1] == [5, 5]


def test_distant_known_exit_outside_exploration_budget():
    a = corridor(coins=5, evacuationCells=[[80, 80]])
    a.update(size=[161, 161], cells=[[x, y] for x in range(161) for y in range(161)], walls=[])
    # Blind breadth-first search runs out of its 5200-cell budget here.
    x, y = decide(a, 89)[0]["path"][-1]
    assert abs(x - 80) + abs(y - 80) == 158 - 8


def test_closing_turns_do_not_recall_the_last_mouse():
    a = corridor(coins=0, hp=25)
    w = World()
    for turn in range(51, 71):
        w.observe(dict(a, turnNo=turn))
    assert plan(w, a, last_turn=81).get("recall")
    assert not plan(w, a, last_turn=80).get("recall")
    assert not patrol(w, a, last_turn=70).get("recall")


def test_live_replay_and_patrol_fallback_use_same_deadline(tmp_path, monkeypatch, capsys):
    a = corridor(hp=50, cheese=1, evacuationCells=[[7, 1]])
    path = tmp_path / "frame.json"
    path.write_text(json.dumps(a), encoding="utf-8")
    monkeypatch.setattr(sys, "argv", ["escape", "--replay", str(path), "--last-turn", "70"])
    assert main() == 0
    replay = json.loads(capsys.readouterr().out)
    assert replay["mice"][0]["path"][-1] == [7, 1]

    sent = []

    def handle(request):
        if request.method == "GET":
            return httpx.Response(200, json=a)
        sent.append(json.loads(request.content))
        return httpx.Response(200, json={"errors": []})

    client = Client("dummy", transport=httpx.MockTransport(handle), clock=lambda: 0.0)
    try:
        bot = Bot(client, last_turn=70)
        bot.run(1)
        assert sent == [replay]
        assert patrol(bot.world, a, last_turn=70) == replay
    finally:
        client.close()
