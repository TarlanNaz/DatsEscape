"""Plan using the visible map and facts remembered from previous turns."""

from collections import deque
from math import hypot

from .world import DIRECTIONS, neighbors


def money(m):
    return (m.get("pocket") or {}).get("coins", 0)


def distance(a, b):
    return abs(a[0] - b[0]) + abs(a[1] - b[1])


def choose(world, mouse, reserved, assigned, scouts):
    start = tuple(mouse["position"])
    speed = mouse["speed"]
    cargo = money(mouse)
    hp = mouse["hp"]
    cap = 5 + 2 * (mouse.get("equipment") or {}).get("belt", 0)
    center = ((world.size[0] - 1) / 2, (world.size[1] - 1) / 2)
    radius = hypot(start[0] - center[0], start[1] - center[1])
    hazards = world.balls | world.forbidden | {
        p for p, turn in world.traps.items() if world.turn >= turn + 6
    }
    # The next snapshot may expose more corridors. Limit work per mouse.
    parent = {start: None}
    queue = deque([(start, 0)])
    best, goal, mode = float("inf"), None, None
    nearest_frontier = None
    while queue and len(parent) <= 4800:
        p, d = queue.popleft()
        if nearest_frontier is not None and d > nearest_frontier + 48:
            break
        if d and p not in assigned and p not in reserved:
            score, kind = float("inf"), None
            if p in world.exits:
                score, kind = d - (250 if cargo else 14), "exit"
            elif p in world.coins and cargo < cap:
                age = world.turn - world.coins[p]
                if age < 60 and (not cargo or (hp > 50 and d <= speed * 2)):
                    score, kind = d + age * 0.6 - (44 if not cargo else 18), "coin"
            elif p in world.bags and cargo < cap and hp > 50:
                age = world.turn - world.bags[p]
                if age < 20 and d <= speed + 3:
                    score, kind = d + age - 12, "bag"
            elif any(q not in world.seen and world.inside(q) for q in neighbors(p)):
                nearest_frontier = nearest_frontier or d
                delta = hypot(p[0] - center[0], p[1] - center[1]) - radius
                spread = sum(max(0, 7 - distance(p, q)) for q in scouts)
                score = (d + 1.65 * delta + 12 * world.visits[p]
                         + (0.25 if cargo else 0.85) * spread)
                kind = "scout"
            if score < best:
                best, goal, mode = score, p, kind
        if p in world.exits and d:
            continue
        for q in neighbors(p):
            if q in parent or q not in world.floor or q in hazards:
                continue
            parent[q] = p
            queue.append((q, d + 1))

    if goal is None:
        # A dead end may hide a corridor behind the current field of view.
        for facing, (dx, dy) in DIRECTIONS.items():
            q = start[0] + dx, start[1] + dy
            if world.inside(q) and q not in world.seen and facing != mouse.get("facing"):
                return {"facing": facing}
        return {}
    path = []
    p = goal
    while p != start:
        path.append(p)
        p = parent[p]
    path.reverse()
    path = path[:speed]
    while path and (path[-1] in reserved or path[-1] in world.enemies):
        path.pop()
    if not path:
        return {}
    if mode == "scout":
        scouts.append(goal)
    if mode != "exit" or goal == path[-1]:
        assigned.add(goal)
    reserved.add(path[-1])
    return {"path": [list(p) for p in path]}


def plan(world, arena):
    squad = arena.get("mice") or []
    reserved = {tuple(m["position"]) for m in squad}
    assigned, scouts, commands = set(), [], []
    for m in sorted(squad, key=money, reverse=True):
        cheese = (m.get("pocket") or {}).get("cheese", 0)
        if m["hp"] <= 50 and cheese and tuple(m["position"]) not in world.balls:
            action = {"heal": min(cheese, (100 - m["hp"] + 49) // 50)}
        else:
            action = choose(world, m, reserved, assigned, scouts)
        if action:
            commands.append({"id": m["id"], **action})
    return {"roundId": arena["roundId"], "turnNo": arena["turnNo"], "mice": commands}
