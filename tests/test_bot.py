import json

import httpx
import pytest

from escape.api import Client, RateLimit, Reply, TEST, FINAL
from escape.game import Bot, save_frame, valid_commands
from escape.strategy import plan
from escape.world import World


def mouse(mid="a", pos=(1, 1), coins=0, **extra):
    return {"id": mid, "position": list(pos), "hp": 100, "speed": 8, "facing": "right",
            "pocket": {"coins": coins}, **extra}


def frame(turn=1, **overrides):
    return {"roundId": "r", "turnNo": turn, "size": [21, 3], "nextTurnIn": 1.5,
            "mice": [mouse()], "cells": [[x, 1] for x in range(1, 11)],
            "walls": [[x, y] for x in range(11) for y in (0, 2)] + [[0, 1]],
            "coins": [[4, 1]], **overrides}


def actions(a, w=None):
    world = w or World()
    world.observe(a)
    return plan(world, a)["mice"]


def test_collect_then_deliver_and_verify():
    w = World()
    a = frame(evacuationCells=[[10, 1]])
    assert actions(a, w) == [{"id": "a", "path": [[2, 1], [3, 1], [4, 1]]}]
    w.remember(plan(w, a))
    b = frame(2, coins=[], mice=[mouse(pos=(4, 1), coins=1)])
    assert actions(b, w)[0]["path"][-1] == [10, 1]
    assert not w.coins
    assert w.exits == {(10, 1)}
    assert actions(frame(3, mice=[]), w) == []
    w.observe(frame(0, roundId="new", cells=[], coins=[]))
    assert not w.exits and not w.coins and (4, 1) not in w.floor


def test_stop_on_first_exit_and_never_cut_corner():
    a = frame(mice=[mouse(coins=1)], evacuationCells=[[5, 1]], coins=[[9, 1]])
    assert actions(a)[0]["path"][-1] == [5, 1]
    a["walls"].append([3, 1])
    assert not actions(a) or [3, 1] not in actions(a)[0].get("path", [])


def test_destination_conflicts_and_waiting_ally():
    squad = [mouse(speed=2), mouse("b", (3, 1), hp=50, pocket={"cheese": 1}),
             mouse("c", (5, 1), speed=1)]
    a = frame(mice=squad, coins=[[4, 1], [2, 1]])
    result = actions(a)
    assert {"id": "b", "heal": 1} in result
    ends = set()
    for m in squad:
        p = m["position"]
        command = next((v for v in result if v["id"] == m["id"]), {})
        assert len(command.get("path", [])) <= m["speed"]
        for q in command.get("path", []):
            assert abs(q[0] - p[0]) + abs(q[1] - p[1]) == 1
            p = q
        assert tuple(p) not in ends
        ends.add(tuple(p))


def test_teleport_entrance_and_new_origin():
    w = World()
    a = frame()
    w.observe(a)
    w.remember(plan(w, a))
    b = frame(2, moves=[{"mouseId": "a", "reason": "teleport", "steps": 2}],
              mice=[mouse(pos=(8, 1))], coins=[[6, 1]])
    assert actions(b, w)[0]["path"] == [[7, 1], [6, 1]]
    assert w.traps == {(3, 1): 1}
    assert [3, 1] in actions(frame(6), w)[0]["path"]
    assert all([3, 1] not in cmd.get("path", []) for cmd in actions(frame(7), w))


def test_ball_and_equipment():
    assert len(actions(frame(mice=[mouse(speed=2)]))[0]["path"]) == 2
    assert len(actions(frame(mice=[mouse(speed=10)], coins=[[10, 1]]))[0]["path"]) == 9
    ball = {"type": "ball", "position": [8, 1], "facing": "left"}
    assert actions(frame(traps=[ball])) == []


@pytest.mark.parametrize("data,expected", [
    ({"errors": [], "code": 0}, "accepted"),
    ({"errors": ["command already submitted this turn"], "code": 0}, "duplicate"),
    ({"errors": ["invalid"]}, "rejected"), ({"code": 0}, "unknown"),
    (None, "unknown"), ({"errors": None}, "unknown")])
def test_reply(data, expected):
    assert Reply(200, data).outcome() == expected


class Clock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


def test_loop_timeout_repeat_jump_new_round_and_stale():
    clock = Clock()
    calls, posts = [], []
    snapshots = iter([frame(), frame(), frame(2), frame(4), frame(0, roundId="new")])

    def handler(req):
        calls.append(clock())
        assert str(req.url).startswith(TEST)
        assert req.headers["x-auth-token"] == "dummy"
        if req.method == "GET":
            return httpx.Response(200, json=next(snapshots))
        body = json.loads(req.content)
        posts.append((body["roundId"], body["turnNo"]))
        if len(posts) == 1:
            raise httpx.ReadTimeout("timeout")
        if len(posts) == 2:
            return httpx.Response(400, json={"errors": ["stale turn"]})
        return httpx.Response(200, json={"errors": []})

    c = Client("dummy", clock=clock, sleep=clock.sleep, transport=httpx.MockTransport(handler))
    Bot(c).run(5)
    c.close()
    assert posts == [("r", 1), ("r", 2), ("r", 4), ("new", 0)]
    assert all(b - a >= 1.0 for a, b in zip(calls, calls[3:]))


def test_arena_reconnect_keeps_budget_and_uses_fresh_turn(capsys):
    clock = Clock()
    calls, posts = [], []

    def handler(req):
        calls.append(clock())
        if len(calls) <= 5:
            raise httpx.ConnectTimeout("private connection detail")
        if req.method == "GET":
            return httpx.Response(200, json=frame(43))
        posts.append(json.loads(req.content)["turnNo"])
        return httpx.Response(200, json={"errors": []})

    c = Client("dummy", clock=clock, sleep=clock.sleep, transport=httpx.MockTransport(handler))
    Bot(c).run(1)
    c.close()
    assert posts == [43]
    log = capsys.readouterr().out
    assert log.count("cause=ConnectTimeout") == 5
    assert "private connection detail" not in log
    assert calls[-1] < 3
    assert all(b - a >= 1.0 for a, b in zip(calls, calls[3:]))


def test_budget_diagnostics_and_deadline():
    clock = Clock()
    calls = []

    def handler(req):
        calls.append(clock())
        return httpx.Response(429 if len(calls) == 4 else 200, json={})

    c = Client("dummy", clock=clock, sleep=clock.sleep, transport=httpx.MockTransport(handler))
    for endpoint in ("rounds", "arena", "logs"):
        c.request(endpoint)
    assert c.request("move", {}, deadline=0.1).status == 0
    with pytest.raises(RateLimit):
        c.request("arena")
    assert calls == [0, 0, 0, 1.04]
    c.close()


def test_budget_uses_completion_time_when_network_latency_varies():
    clock = Clock()
    starts = []

    def handler(req):
        starts.append(clock())
        if len(starts) == 1:
            clock.sleep(.6)
        return httpx.Response(200, json={})

    c = Client("dummy", clock=clock, sleep=clock.sleep, transport=httpx.MockTransport(handler))
    for path in ("arena", "move", "logs"):
        c.request(path)
    assert c.request("move", {}, deadline=1.5).status == 0
    c.request("arena")
    c.close()
    assert starts == pytest.approx([0, .6, .6, 1.64])


def test_patrol_can_switch_between_turns_without_extra_requests(tmp_path):
    clock = Clock()
    mode = tmp_path / "strategy.txt"
    c = Client("dummy", clock=clock, sleep=clock.sleep,
               transport=httpx.MockTransport(lambda req: pytest.fail("unexpected request")))
    bot = Bot(c, dry_run=True, mode_file=mode, strategy="patrol")
    for turn, (requested, expected) in enumerate((
            ("patrol-push", "patrol-push"), ("bad", "patrol-push"),
            ("patrol-guard", "patrol-guard"), ("patrol", "patrol")), 1):
        mode.write_text(requested, encoding="utf-8-sig")
        bot.turn(frame(turn), clock())
        assert bot.strategy == expected
        assert bot.world.turn == turn and bot.world.party_age == turn
    c.close()


def test_recording_is_anonymous(tmp_path):
    a = frame(roundId="secret-round", mice=[mouse("secret-mouse")], token="secret")
    save_frame(tmp_path, a, {})
    text = next(tmp_path.glob("*.json")).read_text()
    assert "secret" not in text
    assert actions(json.loads(text))[0]["path"][-1] == [4, 1]


def test_short_deadline_is_skipped_and_dry_run_never_posts():
    clock = Clock()
    c = Client("dummy", clock=clock, sleep=clock.sleep,
               transport=httpx.MockTransport(lambda req: pytest.fail("unexpected request")))
    bot = Bot(c)
    bot.turn(frame(nextTurnIn=0.01), 0)
    assert bot.stats["late"] == 1
    Bot(c, dry_run=True).turn(frame(), 0)
    c.close()


def test_last_check_rejects_stale_diagonal_collision_and_duplicate():
    a = frame(mice=[mouse(), mouse("b", pos=(3, 1))])
    ok = {"id": "a", "path": [[2, 1]]}
    body = {"turnNo": 1, "roundId": "r", "mice": [ok]}
    assert valid_commands(a, body)
    assert not valid_commands(a, dict(body, turnNo=0))
    for cmds in ([ok, ok], [{"id": "a", "path": [[2, 2]]}],
                 [{"id": "a", "path": [[2, 1], [3, 1]]}],
                 [{"id": "b", "heal": 1}], [{"id": "bad", "facing": "up"}]):
        assert not valid_commands(a, dict(body, mice=cmds))


def test_final_session_confirmation_and_logs_are_redacted():
    clock = Clock()
    output = []
    events = iter([
        ("arena", frame(mice=[mouse(coins=1)], evacuationCells=[[5, 1]])),
        ("move", {"code": 0, "errors": []}),
        ("arena", frame(2, mice=[], moves=[{"mouseId": "a", "position": [5, 1],
            "action": "move", "completed": True, "steps": 4, "alive": True}])),
        ("logs", [{"time": "now", "message": "mouse abcdef0123456789abcd evacuated 15 points"}]),
    ])

    def handler(req):
        path, data = next(events)
        assert str(req.url) == FINAL + "/api/" + path
        return httpx.Response(200, json=data)

    c = Client("dummy", final=True, clock=clock, sleep=clock.sleep,
               transport=httpx.MockTransport(handler))
    bot = Bot(c, emit=output.append)
    bot.run(2)
    c.close()
    assert bot.stats["steps"] == 4 and bot.stats["possible_exits"] == 1
    assert any("15 points" in line for line in output)
    assert "dummy" not in str(output) and "abcdef" not in str(output)


def test_prioritize_healing_supply_and_discard_empty_cells():
    w = World()
    a = frame(mice=[mouse(hp=25)], cheese=[[6, 1]])
    assert actions(a, w)[0]["path"][-1] == [6, 1]
    assert actions(frame(2, mice=[mouse(pos=(6, 1), hp=25, pocket={"cheese": 1})]), w) == [
        {"id": "a", "heal": 1}]
    assert not w.cheese


def test_visible_target_is_not_a_movement_step():
    enemy = dict(id="rival", position=[5, 1], hp=25, facing="right", seenBy=["a"])
    w = World()
    a = frame(enemy=[enemy])
    cmd = actions(a, w)[0]
    assert cmd["target"] == "rival" and cmd["path"][-1] == [5, 1]
    body = plan(w, a)
    assert valid_commands(a, body)
    w.remember(body)
    assert w.previous_paths["a"][-1] == (4, 1)
    assert not valid_commands(dict(a, mice=[mouse(facing="left")]), body)
    assert not valid_commands(dict(a, enemy=[dict(enemy, seenBy=[])]), body)
    for edit in (dict(seenBy=["b"]), dict(immunityTurns=1), dict(equipment={"armor": 1})):
        assert "target" not in actions(frame(enemy=[dict(enemy, **edit)]))[0]
    for m in (mouse(coins=1), mouse(dashCooldown=1)):
        assert "target" not in actions(frame(mice=[m], enemy=[enemy]))[0]


def test_dashboard_reads_only_recordings(tmp_path):
    from escape.dashboard import Tracker
    names = {}
    tracker = Tracker(tmp_path)
    assert not tracker.read()
    save_frame(tmp_path, frame(evacuationCells=[[10, 1]]), names)
    assert tracker.read()["exits"] == [(10, 1)]
    save_frame(tmp_path, frame(2, mice=[mouse(pos=(4, 1))]), names)
    state = tracker.read()
    assert state["frame"]["mice"][0]["trail"] == [[1, 1], [4, 1]]
    assert state["exits"] == [(10, 1)]


def test_same_round_resume_and_no_cross_round_leak(tmp_path):
    folder = tmp_path / "run"
    folder.mkdir()
    save_frame(folder, frame(23, evacuationCells=[[10, 1]]), {})
    folder.with_suffix(".log").write_text("turn=23 accepted steps=424 dashes=31 recalls=4\n")
    bot = Bot(None, resume=folder)
    bot.recover(frame(24))
    assert bot.world.exits == {(10, 1)}
    assert bot.world.round_id == "r"
    assert bot.stats["steps"] == 424 and bot.stats["dashes"] == 31 and bot.stats["recalls"] == 4
    other = Bot(None, resume=folder)
    other.recover(frame(0, roundId="new"))
    assert not other.world.exits
    assert not other.stats


def test_joint_dash_reserves_two_distinct_landings():
    a = frame(mice=[mouse("a", (1, 1)), mouse("b", (8, 1), facing="left")],
              enemy=[dict(id="rival", position=[5, 1], hp=60, facing="up", seenBy=["a", "b"])])
    w = World()
    result = actions(a, w)
    assert len(result) == 2 and all(m.get("target") == "rival" for m in result)
    assert valid_commands(a, plan(w, a))
    a["enemy"][0]["seenBy"] = ["b"]
    assert not any("target" in m for m in actions(a))


def test_recall_only_when_stranded_empty_and_hurt():
    w = World()
    for i in range(20):
        a = frame(i, coins=[], mice=[mouse(hp=25)])
        w.observe(a)
    body = plan(w, a)
    assert body.get("recall") and valid_commands(a, body)
    assert not valid_commands(dict(a, mice=[mouse(k) for k in "abc"]), body)
    b = frame(20, mice=[mouse(hp=25, coins=1)])
    w.observe(b)
    assert not plan(w, b).get("recall")
