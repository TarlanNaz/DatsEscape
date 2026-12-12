"""Plan using the visible map and facts remembered from previous turns."""

from collections import deque
from heapq import heappop, heappush
from math import ceil, hypot

from .world import DIRECTIONS, neighbors

SEARCH_LIMIT = 5200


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


def reconstruct(parent, goal):
    path = []
    while parent[goal] is not None:
        path.append(goal)
        goal = parent[goal]
    return path[::-1]


def exit_route(world, start, exits, hazards, limit=None, *, speed=None, occupied=()):
    """A* to a free exit. Break distance ties in favour of a full first move."""
    if not exits:
        return []
    parent, cost = {start: None}, {start: (0, False)}
    queue = [(0, False, 0, start)]
    while queue and len(parent) <= SEARCH_LIMIT:
        _, cut, neg, p = heappop(queue)
        if cost[p] != (-neg, cut):
            continue
        if p in exits:
            return reconstruct(parent, p)
        d = 1 - neg
        for q in neighbors(p):
            if q not in world.floor or q in hazards:
                continue
            # Mice can be crossed. Only the end of this turn is contested.
            blocked = cut or (d == speed and q in occupied)
            if q in cost and cost[q] <= (d, blocked):
                continue
            estimate = d + min(distance(q, end) for end in exits)
            if limit is not None and estimate > limit:
                continue
            parent[q], cost[q] = p, (d, blocked)
            heappush(queue, (estimate, blocked, -d, q))
    return []


def move_along(path, reserved, enemies):
    while path and (path[-1] in reserved or path[-1] in enemies):
        path.pop()
    if not path:
        return {}
    reserved.add(path[-1])
    return {"path": [list(p) for p in path]}


def choose(world, mouse, reserved, assigned, scouts, hazards, remaining):
    start = tuple(mouse["position"])
    speed = mouse["speed"]
    cargo = money(mouse)
    hp = mouse["hp"]
    extra = 2 * (mouse.get("equipment") or {}).get("belt", 0)
    cap = 5 + extra
    center = ((world.size[0] - 1) / 2, (world.size[1] - 1) / 2)
    radius = hypot(start[0] - center[0], start[1] - center[1])
    cheese = (mouse.get("pocket") or {}).get("cheese", 0)

    exits = (world.exits & world.floor) - hazards - reserved - world.enemies
    route = exit_route(world, start, exits, hazards, speed=speed, occupied=reserved | world.enemies)
    # The centre is only an estimate until a reachable exit is known.
    steps = len(route) if route else max(1, distance(start, center))
    urgent = speed > 0 and remaining is not None and remaining <= ceil(steps / speed)
    if hp <= 50 and cheese and start not in world.balls and not urgent:
        return {"heal": min(cheese, (100 - hp + 49) // 50)}
    if speed <= 0:
        return {}
    if route and (cargo or remaining == 1):
        return move_along(route[:speed], reserved, world.enemies)
    # A nearby rival is a risk signal, not proof it can see or reach us.
    returning = cargo > 0 and (cargo >= cap or hp <= 50 or urgent
                               or any(distance(start, q) <= 12 for q in world.enemies))

    def time_to_bank(p, d, heal=False):
        if remaining is None:
            return True
        # Picking up loot and using cheese each consume an entire turn.
        budget = (remaining - ceil(d / speed) - int(heal)) * speed
        if budget <= 0:
            return False
        if not route:
            return distance(p, center) <= budget
        # Going back via the starting cell is an upper bound. Only search
        # for a shorter path when that detour would be too long.
        return d + len(route) <= budget or bool(exit_route(world, p, exits, hazards, budget))

    def pickup(p, d, *, on_route=False):
        if returning:
            # Stop for fresh cheese on the way only if there is time to use it.
            if (on_route and hp <= 50 and not cheese and world.cheese.get(p) == world.turn
                    and time_to_bank(p, d, heal=True)):
                return "cheese"
            return None
        if p not in world.coins and p not in world.cheese and p not in world.bags:
            return None
        # A healthy carrier can collect supplies en route, without chasing
        # bags of unknown contents or doubling back for cheese.
        if cargo and p not in world.coins and not on_route:
            return None
        if not time_to_bank(p, d):
            return None
        if p in world.coins and cargo < cap and world.turn - world.coins[p] < 30:
            return "coin"
        if urgent:
            return None
        if p in world.cheese and cheese < 2 + extra and world.turn - world.cheese[p] < 30:
            return "cheese"
        if p in world.bags and world.visits[p] == 0 and world.turn - world.bags[p] < 26:
            return "bag"
        return None

    # The next snapshot may expose more corridors. Limit work per mouse.
    parent = {start: None}
    first_end = {start: start}
    queue = deque([(start, 0)])
    best, goal, mode = float("inf"), None, None
    history = world.history[mouse["id"]]
    stalled = len(history) >= 12 and distance(start, history[0]) < 22
    horizon = 100 if stalled else 48
    while queue and len(parent) <= SEARCH_LIMIT:
        p, d = queue.popleft()
        if d > horizon and (goal is not None or route):
            break
        # An occupied exit can still be crossed on the way to a free one.
        if p in exits:
            continue
        if d and p not in assigned and p not in reserved and p not in world.enemies:
            score, kind = float("inf"), None
            delta = hypot(p[0] - center[0], p[1] - center[1]) - radius
            item = pickup(p, d)
            if item == "cheese" and d <= (45 if hp <= 50 else 24):
                age = world.turn - world.cheese[p]
                score, kind = 2*d + age + delta - (145 if hp <= 50 else 80), "cheese"
            elif item == "coin" and (not cargo or d <= speed * 2):
                age = world.turn - world.coins[p]
                score, kind = 2*d + age + delta - (90 if not cargo else 65), "coin"
            elif item == "bag" and d <= 24:
                age = world.turn - world.bags[p]
                score, kind = 2*d + age + delta - (105 if hp <= 50 else 75), "bag"
            elif not (urgent and route) and any(
                    q not in world.seen and world.inside(q) for q in neighbors(p)):
                spread = sum(max(0, 12 - distance(p, q)) for q in scouts)
                score = (d + (3.1 if stalled else 2.4) * delta + 20 * world.visits[p]
                         + (0.25 if cargo else 0.75) * spread)
                if not stalled:
                    u, v = first_end[p]
                    score += 1.65 * (hypot(u - center[0], v - center[1]) - radius)
                kind = "scout"
            if score < best:
                best, goal, mode = score, p, kind
        # Among equally short branches, follow cells crossed by a scout first.
        candidates = [q for q in neighbors(p) if q not in parent and q in world.floor and q not in hazards]
        if len(candidates) > 1:
            candidates.sort(key=world.crossed.__contains__, reverse=True)
        for q in candidates:
            parent[q] = p
            first_end[q] = q if d < speed else first_end[p]
            queue.append((q, d + 1))

    if route and len(route) - 65 <= best:
        return move_along(route[:speed], reserved, world.enemies)
    if goal is None:
        # A dead end may hide a corridor behind the current field of view.
        for facing, (dx, dy) in DIRECTIONS.items():
            q = start[0] + dx, start[1] + dy
            if world.inside(q) and q not in world.seen and facing != mouse.get("facing"):
                return {"facing": facing}
        return {}
    path = reconstruct(parent, goal)[:speed]
    if not (mode == "cheese" and hp <= 50):
        for index, cell in enumerate(path):
            if cell in reserved or cell in assigned or cell in world.enemies:
                continue
            if pickup(cell, index + 1, on_route=True):
                path = path[:index + 1]
                goal, mode = cell, "pickup"
                break
    action = move_along(path, reserved, world.enemies)
    if action:
        if mode == "scout":
            scouts.append(goal)
        assigned.add(goal)
    return action


def plan(world, arena, *, last_turn=None):
    squad = arena.get("mice") or []
    reserved = {tuple(m["position"]) for m in squad}
    assigned, scouts, commands = set(), [], []
    attacks = scoring_moves(world, squad, arena.get("enemy") or [], reserved)
    remaining = last_turn - world.turn + 1 if last_turn is not None and last_turn >= world.turn else None
    if (len(squad) == 1 and not attacks and world.party_age >= 20
            and (remaining is None or remaining > 11)):
        last = squad[0]
        center = tuple((n - 1) / 2 for n in world.size)
        history = world.history[last["id"]]
        if (not money(last) and last["hp"] <= 50 and not (last.get("pocket") or {}).get("cheese")
                and len(history) >= 12 and distance(history[0], history[-1]) < 22
                and hypot(last["position"][0] - center[0], last["position"][1] - center[1]) > min(world.size)*0.32):
            return {"roundId": arena["roundId"], "turnNo": arena["turnNo"], "mice": [], "recall": True}
    hazards = hazards_at(world)
    for m in sorted(squad, key=money, reverse=True):
        if m["id"] in attacks:
            commands.append(attacks[m["id"]])
            continue
        action = choose(world, m, reserved, assigned, scouts, hazards, remaining)
        if action:
            commands.append({"id": m["id"], **action})
    return {"roundId": arena["roundId"], "turnNo": arena["turnNo"], "mice": commands}
