import json
import sys

import httpx
import pytest

from escape.__main__ import main
from escape.api import Client
from escape.game import Bot, save_frame
from escape.world import World


def arena(turn=1, x=1, **extra):
    return dict(roundId="private-round", turnNo=turn, size=[9, 3], nextTurnIn=1.5,
                mice=[dict(id="private-mouse", position=[x, 1], hp=100, speed=8,
                           facing="right", pocket={})],
                cells=[[i, 1] for i in range(1, 8)], coins=[[4, 1]]) | extra


def stopped(reason, steps, x, **changes):
    return {"mouseId": "private-mouse", "position": [x, 1], "action": "move",
            "facing": "right", "requested": 3, "steps": steps, "reason": reason,
            "completed": False, "alive": True, **changes}


def record(folder, frame, reply, *, dry_run=False):
    def handle(request):
        assert not dry_run and request.url.path == "/api/move"
        if reply is None:
            raise httpx.ReadTimeout("private-error")
        return httpx.Response(200, json=reply)

    client = Client("private-token", clock=lambda: 0, transport=httpx.MockTransport(handle))
    try:
        bot = Bot(client, record=folder, dry_run=dry_run, emit=lambda line: None)
        bot.turn(frame, 0)
        data = next(folder.glob("*.json")).read_text(encoding="utf-8")
        assert "private-" not in data
        return bot, json.loads(data)
    finally:
        client.close()


def test_record_and_replay_uses_original_path_for_spawn(tmp_path, monkeypatch, capsys):
    bot, first = record(tmp_path, arena(), {"errors": []})
    mid = first["mice"][0]["id"]
    assert first["acceptedPaths"] == {mid: [[2, 1], [3, 1], [4, 1]]}
    second = arena(2, 2, moves=[stopped("spawn", 1, 2)])
    save_frame(tmp_path, second, bot.names)
    assert bot.world.observe(second)
    assert bot.world.forbidden == {(3, 1)}

    # A different replay plan must not replace the real first route.
    first["coins"] = [[2, 1]]
    min(tmp_path.glob("*.json")).write_text(json.dumps(first), encoding="utf-8")
    monkeypatch.setattr(sys, "argv", ["escape", "--replay", str(tmp_path)])
    assert main() == 0
    before, after = map(json.loads, capsys.readouterr().out.splitlines())
    assert before["mice"][0]["path"] == [[2, 1]]
    assert all([3, 1] not in m.get("path", []) for m in after["mice"])

    resumed = Bot(None, resume=tmp_path)
    resumed.recover(arena(3))
    assert resumed.world.forbidden == bot.world.forbidden
    assert resumed.world.crossed == bot.world.crossed == {(2, 1): 1}


def test_dash_excludes_target_and_identifiers(tmp_path):
    enemy = dict(id="private-rival", position=[5, 1], facing="right", hp=25,
                 seenBy=["private-mouse"])
    bot, frame = record(tmp_path, arena(enemy=[enemy]), {"errors": []})
    assert bot.stats["dashes"] == 1
    mid = frame["mice"][0]["id"]
    assert frame["acceptedPaths"][mid] == [[2, 1], [3, 1], [4, 1]]
    assert frame["enemy"][0]["seenBy"] == [mid]
    assert "target" not in json.dumps(frame)


@pytest.mark.parametrize("reply,preview", [
    (None, False), ({"code": 0}, False), ({"errors": ["stale"]}, False),
    ({"errors": ["command already submitted this turn"]}, False), (None, True),
])
def test_unconfirmed_or_preview_paths_are_not_recorded(tmp_path, reply, preview):
    _, frame = record(tmp_path, arena(), reply, dry_run=preview)
    assert "acceptedPaths" not in frame


def test_recording_uses_only_the_current_submission(tmp_path):
    replies = iter([{"errors": []}, {"errors": ["stale"]}])
    client = Client("private-token", clock=lambda: 0, transport=httpx.MockTransport(
        lambda req: httpx.Response(200, json=next(replies))))
    bot = Bot(client, record=tmp_path)
    try:
        bot.turn(arena(), 0)
        bot.turn(arena(2, 2, moves=[stopped("collision", 1, 2)]), 0)
        bot.turn(arena(3, 2, nextTurnIn=0.01), 0)
    finally:
        client.close()
    assert bot.stats["accepted"] == bot.stats["rejected"] == bot.stats["late"] == 1
    files = sorted(tmp_path.glob("*.json"))
    assert ["acceptedPaths" in json.loads(p.read_bytes()) for p in files] == [True, False, False]


@pytest.mark.parametrize("steps,entrance", [(0, (1, 1)), (2, (3, 1))])
def test_resume_recovers_teleport_entrance_not_landing(tmp_path, steps, entrance):
    bot, _ = record(tmp_path, arena(), {"errors": []})
    save_frame(tmp_path, arena(2, 7, moves=[stopped("teleport", steps, 7)]),
               bot.names, accepted_paths={"private-mouse": [(6, 1)]})
    resumed = Bot(None, resume=tmp_path)
    resumed.recover(arena(3))
    assert resumed.world.traps == {entrance: 1}
    assert not resumed.world.previous_paths
    assert resumed.world.round_id == "private-round"


@pytest.mark.parametrize("kind", ["gap", "round", "wrong-position", "wrong-length",
                                  "invalid-path", "legacy", "unknown-mouse"])
def test_never_infer_a_blocked_cell_from_an_unrelated_path(kind):
    w = World()
    a = arena(acceptedPaths={"private-mouse": [[2, 1], [3, 1], [4, 1]]})
    b = arena(2, 2, moves=[stopped("spawn", 1, 2)])
    if kind == "gap":
        b["turnNo"] += 1
    elif kind == "round":
        b["roundId"] = "new"
    elif kind == "wrong-position":
        b["moves"][0]["position"] = [5, 1]
    elif kind == "wrong-length":
        b["moves"][0]["requested"] = 4
    elif kind == "invalid-path":
        a["acceptedPaths"]["private-mouse"][1] = [7, 1]
    elif kind == "legacy":
        del a["acceptedPaths"]
    elif kind == "unknown-mouse":
        a["acceptedPaths"] = {"other": [[2, 1], [3, 1], [4, 1]]}
    assert w.observe_recording(a)
    assert not w.observe_recording(a)
    assert w.observe_recording(b)
    assert not w.crossed and not w.forbidden and not w.traps


@pytest.mark.parametrize("recorded", [True, False])
def test_resume_does_not_mark_ball_as_hatch(tmp_path, recorded):
    names = {}
    ball = {"type": "ball", "position": [6, 1], "facing": "left"}
    paths = {"private-mouse": [(2, 1), (3, 1), (4, 1)]} if recorded else None
    save_frame(tmp_path, arena(traps=[ball]), names, accepted_paths=paths)
    killed = arena(2, mice=[], moves=[stopped("trap", 2, 3, alive=False)])
    save_frame(tmp_path, killed, names)
    bot = Bot(None, resume=tmp_path)
    bot.recover(arena(3))
    assert not bot.world.traps


def test_resume_preserves_hatch_from_legacy_recording(tmp_path):
    names = {}
    save_frame(tmp_path, arena(), names)
    save_frame(tmp_path, arena(2, 3, moves=[stopped("trap", 2, 3)]), names)
    bot = Bot(None, resume=tmp_path)
    bot.recover(arena(3))
    assert bot.world.traps == {(3, 1): 1}
