"""Plan using the visible map and facts remembered from previous turns."""

from collections import deque
from math import hypot

from .world import DIRECTIONS, neighbors


def money(m):
    return (m.get("pocket") or {}).get("coins", 0)


def distance(a, b):
    return abs(a[0] - b[0]) + abs(a[1] - b[1])


def hazards_at(world):
    return world.balls | world.forbidden | {
        p for p, turn in world.traps.items() if world.turn >= turn + 6
    }


def avoid_spawn_detour(world, start, path, blocked, center, limit):
    """Keep the original landing and distance if a shortest route skirts a spawn."""
    cx, cy = center

    def inside(p):
        return hypot(p[0]-cx, p[1]-cy) <= limit

    if len(path) < 2 or not inside(start) or not inside(path[-1]) or all(map(inside, path)):
        return path
    end = tuple(path[-1])
    queue, seen = deque([(start, [])]), {start}
    while queue:
        p, prefix = queue.popleft()
        for q in neighbors(p):
            if q in seen or q in blocked or q in world.walls or not inside(q):
                continue
            if len(prefix) + 1 + distance(q, end) > len(path):
                continue
            if q == end:
                return prefix + [list(q)]
            if q in world.floor:
                seen.add(q)
                queue.append((q, prefix + [list(q)]))
    return path


def dash_choices(world, mouse, enemies, reserved, protect_cargo=True, ring=None):
    """Possible end cells for one mouse, using only its personal field of view."""
    if mouse.get("dashCooldown") or (protect_cargo and money(mouse)):
        return []
    facing = DIRECTIONS.get(mouse.get("facing"))
    if not facing:
        return []
    start = tuple(mouse["position"])
    reach = 11 + 2 * (mouse.get("equipment") or {}).get("boots", 0)
    options = {}
    for enemy in enemies:
        if (mouse["id"] not in (enemy.get("seenBy") or [])
                or enemy.get("immunityTurns") or (enemy.get("equipment") or {}).get("armor")):
            continue
        x, y = enemy["position"]
        end = x - facing[0], y - facing[1]
        if (end != start and end in reserved) or distance(start, end) > reach:
            continue
        other = DIRECTIONS.get(enemy.get("facing"))
        damage = 50 if facing == other else 20 if other == (-facing[0], -facing[1]) else 30
        if enemy.get("hp", 0) > 0:
            options[end] = (enemy, damage)
    if not options:
        return []
    choices = []
    blocked = hazards_at(world) | world.exits
    queue, seen = deque([(start, [])]), {start}
    cx, cy = ((n - 1) / 2 for n in world.size)
    while queue:
        p, path = queue.popleft()
        if p in options:
            enemy, damage = options.pop(p)
            if p not in world.enemies or p == start:
                route = path
                if ring and world.size == (823, 823):
                    route = avoid_spawn_detour(world, start, path, blocked, (cx, cy), ring + 2.1)
                cmd = {"id": mouse["id"], "target": enemy["id"], "path": route + [enemy["position"]]}
                choices.append((enemy, damage, p, cmd))
            if not options:
                break
        if len(path) < reach and p in world.floor:
            for q in neighbors(p):
                if q in seen or q in blocked or q in world.walls:
                    continue
                if q not in world.floor:
                    # The target can obscure the last square of a dash.
                    # Only infer that single cell in the open part of the ring.
                    if ring is None or q not in options or abs(hypot(q[0]-cx, q[1]-cy) - ring) > 1.4:
                        continue
                queue.append((q, path + [list(q)]))
                seen.add(q)
    return choices


def scoring_moves(world, squad, enemies, reserved):
    # One strike per direction. A shorter route wins a contested landing.
    by_enemy = {}
    for m in squad:
        for enemy, damage, end, command in dash_choices(world, m, enemies, reserved):
            spots = by_enemy.setdefault(enemy["id"], {})
            if end not in spots or len(command["path"]) < len(spots[end][2]["path"]):
                spots[end] = (damage, enemy["hp"], command)
    attacks = {}
    for spots in sorted(by_enemy.values(), key=lambda s: min(v[1] for v in s.values())):
        group, dealt = [], 0
        for end, (damage, hp, cmd) in sorted(spots.items(), key=lambda x: (-x[1][0], len(x[1][2]["path"]))):
            if cmd["id"] in attacks or end in reserved - {world.previous[cmd["id"]]}:
                continue
            group.append((end, cmd))
            dealt += damage
            if dealt >= hp:
                for p, action in group:
                    attacks[action["id"]] = action
                    reserved.add(p)
                break
    return attacks


def choose(world, mouse, reserved, assigned, scouts):
    start = tuple(mouse["position"])
    speed = mouse["speed"]
    cargo = money(mouse)
    hp = mouse["hp"]
    cap = 5 + 2 * (mouse.get("equipment") or {}).get("belt", 0)
    center = ((world.size[0] - 1) / 2, (world.size[1] - 1) / 2)
    radius = hypot(start[0] - center[0], start[1] - center[1])
    hazards = hazards_at(world)
    cheese = (mouse.get("pocket") or {}).get("cheese", 0)
    # The next snapshot may expose more corridors. Limit work per mouse.
    parent = {start: None}
    first_end = {start: start}
    queue = deque([(start, 0)])
    best, goal, mode = float("inf"), None, None
    history = world.history[mouse["id"]]
    stalled = len(history) >= 12 and distance(start, history[0]) < 22
    horizon = 100 if stalled else 48
    # Extend the search only when a mouse is circling or has a known exit.
    while queue and len(parent) <= 5200:
        p, d = queue.popleft()
        if d > horizon and goal is not None and not world.exits:
            break
        if d and p not in assigned and p not in reserved:
            score, kind = float("inf"), None
            delta = hypot(p[0] - center[0], p[1] - center[1]) - radius
            if p in world.exits:
                score, kind = d - (2000 if cargo else 65), "exit"
            elif p in world.cheese and cheese < 2:
                age = world.turn - world.cheese[p]
                if age < 30 and d <= (45 if hp <= 50 else 24):
                    score, kind = 2*d + age + delta - (145 if hp <= 50 else 80), "cheese"
            elif p in world.coins and cargo < cap:
                age = world.turn - world.coins[p]
                if age < 30 and (not cargo or (hp > 50 and d <= speed * 2)):
                    score, kind = 2*d + age + delta - (90 if not cargo else 65), "coin"
            elif p in world.bags and (cargo < cap or cheese < 2) and world.visits[p] == 0:
                age = world.turn - world.bags[p]
                if age < 26 and d <= 24:
                    score, kind = 2*d + age + delta - (105 if hp <= 50 else 75), "bag"
            elif any(q not in world.seen and world.inside(q) for q in neighbors(p)):
                spread = sum(max(0, 12 - distance(p, q)) for q in scouts)
                score = (d + (3.1 if stalled else 2.4) * delta + 20 * world.visits[p]
                         + (0.25 if cargo else 0.75) * spread)
                if not stalled:
                    u, v = first_end[p]
                    score += 1.65 * (hypot(u - center[0], v - center[1]) - radius)
                kind = "scout"
            if score < best:
                best, goal, mode = score, p, kind
        if p in world.exits and d:
            continue
        # Among equally short branches, follow cells crossed by a scout first.
        candidates = [q for q in neighbors(p) if q not in parent and q in world.floor and q not in hazards]
        if len(candidates) > 1:
            candidates.sort(key=world.crossed.__contains__, reverse=True)
        for q in candidates:
            parent[q] = p
            first_end[q] = q if d < speed else first_end[p]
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
    if mode != "exit" and not (mode == "cheese" and hp <= 50):
        for index, cell in enumerate(path):
            if cell in reserved or cell in assigned or cell in world.enemies:
                continue
            if ((cell in world.cheese and cheese < 2)
                    or (cell in world.coins and cargo < cap)
                    or (cell in world.bags and world.visits[cell] == 0)):
                path = path[:index + 1]
                goal, mode = cell, "pickup"
                break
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
    attacks = scoring_moves(world, squad, arena.get("enemy") or [], reserved)
    if len(squad) == 1 and not attacks and world.party_age >= 20:
        last = squad[0]
        center = tuple((n - 1) / 2 for n in world.size)
        history = world.history[last["id"]]
        if (not money(last) and last["hp"] <= 50 and not (last.get("pocket") or {}).get("cheese")
                and len(history) >= 12 and distance(history[0], history[-1]) < 22
                and hypot(last["position"][0] - center[0], last["position"][1] - center[1]) > min(world.size)*0.32):
            return {"roundId": arena["roundId"], "turnNo": arena["turnNo"], "mice": [], "recall": True}
    for m in sorted(squad, key=money, reverse=True):
        if m["id"] in attacks:
            commands.append(attacks[m["id"]])
            continue
        cheese = (m.get("pocket") or {}).get("cheese", 0)
        if m["hp"] <= 50 and cheese and tuple(m["position"]) not in world.balls:
            action = {"heal": min(cheese, (100 - m["hp"] + 49) // 50)}
        else:
            action = choose(world, m, reserved, assigned, scouts)
        if action:
            commands.append({"id": m["id"], **action})
    return {"roundId": arena["roundId"], "turnNo": arena["turnNo"], "mice": commands}
