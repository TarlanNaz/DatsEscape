from escape.world import World
from escape.patrol import patrol, exposure, sight_value, defensive_turn
from escape.game import valid_commands
from escape.strategy import avoid_spawn_detour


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
    assert patrol(w, a, last_turn=a["turnNo"] + 11)["recall"]
    for remaining in (10, 4, 0):
        body = patrol(w, a, last_turn=a["turnNo"] + remaining)
        assert not body.get("recall") and len(body["mice"]) == 2
        assert valid_commands(a, body)


def test_exposure_prefers_the_blind_side_and_facing_an_opponent():
    threats = [(409, 18, 1, 0)]
    assert exposure((405, 18), (1, 0), threats) == 0
    assert exposure((423, 18), (1, 0), threats) == 0
    assert 0 < exposure((411, 18), (-1, 0), threats) < exposure((411, 18), (1, 0), threats)
    assert exposure((411, 18), (-1, 0), threats) > exposure((418, 18), (-1, 0), threats)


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


def test_sight_prefers_two_followups_and_ignores_out_of_view():
    rivals = [(5, 0, 1, 0, 100), (6, 1, 0, 1, 25)]
    score = sight_value(0, 0, 1, 0, rivals)
    assert score > sight_value(0, 0, 1, 0, rivals[:1]) > 0
    assert sight_value(0, 0, -1, 0, rivals) == 0
    assert sight_value(-15, 0, 1, 0, rivals) == 0
    assert score == sight_value(0, 0, 1, 0, rivals[::-1])


def test_sight_ignores_blocked_landing_and_out_of_reach():
    rivals = [(5, 0, 1, 0, 35)]
    assert sight_value(0, 0, 1, 0, rivals, {(4, 0)}) == 0
    assert sight_value(-7, 0, 1, 0, rivals) > 0
    assert sight_value(-8, 0, 1, 0, rivals) == 0


def test_joint_assignment_keeps_the_only_observer_free_for_second_target():
    a = sample()
    a["mice"] = a["mice"][:2]
    a["enemy"] = [
        dict(id="common", position=[411, 18], hp=20, facing="right", seenBy=["0", "1"]),
        dict(id="single", position=[414, 18], hp=20, facing="right", seenBy=["1"]),
    ]
    w = World()
    w.observe(a)
    body = patrol(w, a)
    assert valid_commands(a, body)
    assert {m["id"]: m["target"] for m in body["mice"]} == {"0": "common", "1": "single"}


def test_prefer_cooling_rival_at_equal_damage():
    a = sample()
    a["mice"] = a["mice"][:1]
    a["enemy"] = [
        dict(id="ready", position=[411, 18], hp=50, facing="right", seenBy=["0"]),
        dict(id="cooling", position=[414, 18], hp=50, facing="right", dashCooldown=1, seenBy=["0"]),
    ]
    w = World()
    w.observe(a)
    body = patrol(w, a)
    assert valid_commands(a, body)
    assert body["mice"][0]["target"] == "cooling"


def test_defensive_turn_needs_a_threat_and_two_turns_to_cool():
    a = sample()
    w = World()
    w.observe(a)
    m = dict(a["mice"][0], dashCooldown=2, hp=40)
    foe = dict(id="foe", position=[404, 18], hp=100, facing="right")
    assert defensive_turn(w, m, [foe]) == {"facing": "left"}
    assert defensive_turn(w, dict(m, hp=60), [foe], "patrol-guard") == {"facing": "left"}
    for changed in (dict(dashCooldown=1), dict(immunityTurns=1), dict(facing="left"),
                    dict(equipment={"armor": 1}), dict(hp=20), dict(hp=60)):
        assert defensive_turn(w, dict(m, **changed), [foe]) is None
    for changed in (dict(dashCooldown=1), dict(facing="left"), dict(position=[390, 18])):
        assert defensive_turn(w, m, [dict(foe, **changed)]) is None


def test_limit_allows_leaving_spawn_but_prevents_reentry():
    a = sample()
    a["mice"] = [dict(a["mice"][0], position=[411, 12], facing="down")]
    a["cells"] += [[411, y] for y in range(12, 16)]
    w = World()
    w.observe(a)
    assert patrol(w, a)["mice"][0]["path"][-1][1] >= 16
    a["turnNo"] += 1
    a["mice"][0]["position"] = [411, 18]
    a["cheese"] = [[411, 15]]
    a["bags"] = [{"position": [411, 14]}]
    w.observe(a)
    assert all(y >= 16 for x, y in patrol(w, a)["mice"][0]["path"])


def test_new_party_can_leave_spawn_previously_blocked_from_outside():
    a = sample()
    w = World()
    w.observe(dict(a, mice=[], turnNo=12))
    w.forbidden.update({(411, 15), (30, 60)})
    w.traps[(400, 18)] = 9
    a["cells"] += [[411, 15]] + [[x, y] for x in range(410, 413) for y in range(12, 15)]
    for i, mouse in enumerate(a["mice"]):
        mouse.update(position=[410 + i % 3, 12 + i // 3], facing="down")
    w.observe(a)
    assert w.forbidden == {(30, 60)}
    assert w.traps == {(400, 18): 9}
    body = patrol(w, a)
    assert valid_commands(a, body)
    assert len(body["mice"]) == 7
    assert all([411, 15] in action["path"] for action in body["mice"])


def test_dash_avoids_spawn_gate_only_with_equal_length_alternative():
    w = World()
    w.floor = {(x, y) for x in range(3) for y in (2, 3)}
    original = [[1, 3], [2, 3], [2, 2]]
    start = (0, 3)
    assert avoid_spawn_detour(w, start, original, set(), (0, 0), 3.1) == [
        [0, 2], [1, 2], [2, 2]]
    assert avoid_spawn_detour(w, start, original, {(0, 2)}, (0, 0), 3.1) == original
    w.walls.add((1, 2))
    assert avoid_spawn_detour(w, start, original, set(), (0, 0), 3.1) == original
