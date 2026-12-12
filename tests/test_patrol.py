from escape.world import World
from escape.patrol import patrol, exposure
from escape.game import valid_commands


def sample():
    return dict(roundId="arena", size=[823, 823], turnNo=13,
                cells=[[x, y] for x in range(390, 430) for y in range(16, 23)],
                mice=[dict(id=str(n), position=[407 + n, 18], facing="right", hp=100,
                           speed=8, dashCooldown=0, pocket={"coins": 0}) for n in range(7)])


def test_patrol_keeps_the_ring_and_unique_cells():
    a = sample()
    w = World()
    w.observe(a)
    body = patrol(w, a)
    assert len(body["mice"]) == 7
    assert valid_commands(a, body)
    assert all(16 <= m["path"][-1][1] <= 20 for m in body["mice"])


def test_ring_enemy_seen_by_one_mouse_only():
    a = sample()
    a["enemy"] = [dict(id="rival", position=[416, 18], hp=25, facing="right", seenBy=["6"])]
    w = World()
    w.observe(a)
    body = patrol(w, a)
    assert valid_commands(a, body)
    assert [m["id"] for m in body["mice"] if "target" in m] == ["6"]
    a["enemy"][0]["immunityTurns"] = 2
    assert not any("target" in m for m in patrol(w, a)["mice"])


def test_no_patrol_recall_with_three_active_mice():
    a = sample()
    a["mice"] = a["mice"][:3]
    w = World()
    for turn in range(14):
        a["turnNo"] = turn
        w.observe(a)
    assert not patrol(w, a).get("recall")
    a["turnNo"] += 1
    a["mice"].pop()
    w.observe(a)
    assert patrol(w, a)["recall"]


def test_exposure_prefers_the_blind_side_and_facing_an_opponent():
    threats = [(409, 18, 1, 0)]
    assert exposure((405, 18), (1, 0), threats) == 0
    assert exposure((423, 18), (1, 0), threats) == 0
    assert 0 < exposure((411, 18), (-1, 0), threats) < exposure((411, 18), (1, 0), threats)


def test_occluded_landing_never_overrides_known_wall():
    a = sample()
    a["enemy"] = [dict(id="rival", position=[416, 18], hp=25, facing="right", seenBy=["6"])]
    a["cells"].remove([415, 18])
    w = World()
    w.observe(a)
    assert any("target" in m for m in patrol(w, a)["mice"])
    a["turnNo"] += 1
    a["walls"] = [[415, 18]]
    w.observe(a)
    assert not any("target" in m for m in patrol(w, a)["mice"])
