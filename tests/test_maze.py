"""An offline, deterministic seven-mouse run with limited visibility."""

import pytest

from escape.game import valid_commands
from escape.world import World
from escape.strategy import plan


@pytest.mark.parametrize("last_turn", [None, 16])
def test_seven_mouse_expedition(last_turn):
    # Several paths to a central opening. The wall forces a detour.
    size = 121
    floor = {(x, y) for x in range(1, 120) for y in range(1, 120)
             if (x % 10 == 0 or y % 10 == 0)}
    floor -= {(30, y) for y in range(41, 79)}
    floor.update((x, 60) for x in range(1, 11))
    positions = {str(i): (1 + i, 60) for i in range(7)}
    coins = {(x, y) for x in (9, 20, 40, 50, 80) for y in range(20, 90, 10)} & floor
    exits = {(60, 60)}
    pocket = dict.fromkeys(positions, 0)
    delivered = 0
    steps = 0
    w = World()
    for turn in range(60 if last_turn is None else last_turn + 1):
        visible = {(x, y) for a, b in positions.values()
                   for x in range(max(a - 9, 0), min(a + 10, size))
                   for y in range(max(b - 9, 0), min(b + 10, size))}
        arena = dict(roundId="maze", turnNo=turn, nextTurnIn=1.5, size=[size, size],
                     cells=sorted(visible & floor), walls=sorted(visible - floor),
                     coins=sorted(coins & visible), evacuationCells=sorted(exits & visible),
                     mice=[dict(id=i, position=p, hp=100, speed=8, pocket={"coins": pocket[i]})
                           for i, p in positions.items()])
        w.observe(arena)
        commands = plan(w, arena, last_turn=last_turn)
        assert valid_commands(arena, commands)
        assert commands["roundId"] == "maze" and commands["turnNo"] == turn
        for cmd in commands["mice"]:
            i = cmd["id"]
            assert len(cmd.get("path", [])) <= 8
            for x, y in cmd.get("path", []):
                a, b = positions[i]
                assert abs(x - a) + abs(y - b) == 1
                assert (x, y) in floor
                positions[i] = x, y
                steps += 1
        assert len(set(positions.values())) == len(positions)
        for i, p in list(positions.items()):
            if p in coins and pocket[i] < 5:
                coins.remove(p)
                pocket[i] += 1
            if p in exits:
                delivered += pocket[i]
                del positions[i]
        if not positions:
            break
    print(f"turns={turn+1}, delivered={delivered}, steps={steps}, left={len(positions)}")
    assert delivered > 0
    if last_turn is None:
        assert not positions
