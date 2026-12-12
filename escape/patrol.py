"""An alternative for rounds where traps dominate the approach to the centre."""

from collections import deque
from itertools import combinations
from math import hypot

from .strategy import dash_choices, distance, hazards_at, money
from .world import DIRECTIONS, neighbors


def group_dash(world, mice, enemies, reserved):
    # Score combinations, including partial damage when a second mouse can
    # follow next turn. Do not spend two commands on the same landing cell.
    possible = {}
    ring = (min(world.size) - 1) / 2 - 17.5
    for mouse in mice:
        for foe, damage, end, cmd in dash_choices(world, mouse, enemies, reserved,
                                                  protect_cargo=False, ring=ring):
            options = possible.setdefault(foe["id"], (foe["hp"], {}))[1]
            if end not in options or len(cmd["path"]) < len(options[end][1]["path"]):
                options[end] = damage, cmd
    offers = []
    for foe_id, (hp, choices) in possible.items():
        for count in range(1, len(choices) + 1):
            for subset in combinations(choices.items(), count):
                damage = sum(pair[0] for _, pair in subset)
                used = sum(len(pair[1]["path"]) - 1 for _, pair in subset)
                if damage >= hp:
                    rank = (1, -count, min(damage - hp, 10), -used)
                else:
                    rank = (0, damage / hp, damage, -used)
                offers.append((rank, foe_id, subset))
    hits, targeted = {}, set()
    for rank, foe_id, subset in sorted(offers, key=lambda x: x[0], reverse=True):
        if foe_id in targeted:
            continue
        if any(cmd["id"] in hits or (end in reserved and end != world.previous[cmd["id"]])
               for end, (_, cmd) in subset):
            continue
        targeted.add(foe_id)
        for end, (_, cmd) in subset:
            hits[cmd["id"]] = cmd
            reserved.add(end)
    return hits


def exposure(cell, heading, threats):
    """Approximate next-turn risk from visible opponents on the open ring."""
    x, y = cell
    dx, dy = heading
    cost = 0
    for ex, ey, vx, vy in threats:
        ox, oy = x - ex, y - ey
        if abs(ox) + abs(oy) > 11 or ox*vx + oy*vy < 0:
            continue
        # A mouse directly in front of this opponent can be struck next turn.
        cost += 3 + 1.5 * (dx*vx + dy*vy)
    return cost


def sight_value(x, y, dx, dy, rivals):
    """Prefer a view with several follow-up options over a single rival."""
    first = second = 0
    for ex, ey, vx, vy, hp in rivals:
        ox, oy = ex - x, ey - y
        ahead = ox*dx + oy*dy
        d = abs(ox) + abs(oy)
        if ahead < 0 or d > 13:
            continue
        alignment = dx*vx + dy*vy
        damage = 50 if alignment == 1 else 20 if alignment == -1 else 30
        score = 9 + damage/5 + 6*(hp <= damage) - .9*abs(d - 5)
        if ahead > 1:
            score += 4
        if ahead == 0:
            score -= 4
        if ox*vx + oy*vy > 0:
            score += 3
        if score > first:
            first, second = score, first
        elif score > second:
            second = score
    return first + .65 * second


def position(world, m, foes, reserved, directions, ring, center):
    start = tuple(m["position"])
    cx, cy = center
    rx, ry = start[0] - cx, start[1] - cy
    length = max(1, hypot(rx, ry))
    # On the 823-wide arena, radial steps past 395.6 often re-enter a
    # spawn. Allow an outward spawn to be left through its own corridor.
    limit = ring + 2.1 if world.size == (823, 823) else None
    tx, ty = -ry / length, rx / length
    danger = hazards_at(world)
    budget = m["speed"]
    cooling = m.get("dashCooldown", 0) > 1
    threats = [(*e["position"], *DIRECTIONS[e["facing"]]) for e in foes
               if e.get("dashCooldown", 0) <= 1 and distance(e["position"], start) <= budget + 11]
    nearby = sorted((e for e in foes if e.get("immunityTurns", 0) <= 2
                     and distance(e["position"], start) <= budget + 15),
                    key=lambda e: (e.get("immunityTurns", 0), e["hp"] / 12 + distance(start, e["position"])))
    target = nearby[0] if nearby else None
    rivals = [(*e["position"], *DIRECTIONS[e["facing"]], e["hp"])
              for e in nearby[:8] if e.get("immunityTurns", 0) <= 1]
    # Enumerate final headings explicitly. A shortest path to an endpoint can
    # face away from the useful part of the corridor.
    queue = deque([(start, [])])
    visited = {start}
    best = None
    best_value = -float("inf")
    while queue:
        p, path = queue.popleft()
        if len(path) >= budget:
            continue
        for direction, q in zip(("right", "down", "left", "up"), neighbors(p)):
            if q not in world.floor or q in danger:
                continue
            if limit and hypot(q[0] - cx, q[1] - cy) > limit:
                if length <= limit or hypot(p[0] - cx, p[1] - cy) <= limit:
                    continue
            if q not in visited:
                visited.add(q)
                queue.append((q, path + [list(q)]))
            if q in reserved or q in world.enemies:
                continue
            x, y = q
            dx, dy = DIRECTIONS[direction]
            deviation = abs(hypot(x - cx, y - cy) - ring)
            progress = (x - start[0])*tx + (y - start[1])*ty
            forward = dx*tx + dy*ty
            value = -4 * max(0, deviation - 1.25) - .55 * deviation
            if length > ring + 2.5:
                value -= 3 * deviation
            if target:
                ex, ey = target["position"]
                dist = abs(x - ex) + abs(y - ey)
                ahead = (ex - x) * dx + (ey - y) * dy
                if cooling:
                    value += 1.15 * progress - .6 * abs(dist - 7) + 1.4 * forward
                else:
                    value += sight_value(x, y, dx, dy, rivals)
                    value += -.65 * abs(dist - 5) - 3.2 * directions.count(direction)
                    value += .35 * progress + (2 if ahead >= 0 else 0)
            else:
                value += 1.5 * progress + 3.5 * forward
            if m.get("immunityTurns", 0) <= 1:
                risk = exposure(q, (dx, dy), threats)
                value -= risk * (1.9 if cooling else 0.9)
            value -= min(4, world.visits[q]) * 1.5
            if q in world.cheese and not (m.get("pocket") or {}).get("cheese"):
                value += 16
            elif q in world.bags and world.visits[q] == 0:
                value += 8
            if value > best_value:
                best = (q, path + [list(q)], direction)
                best_value = value
    if best is None or (length > ring + 2.5 and best_value < -28):
        # The squad can spawn looking directly at the outside wall.
        toward = min(DIRECTIONS, key=lambda k: DIRECTIONS[k][0]*rx + DIRECTIONS[k][1]*ry)
        if m["facing"] != toward:
            return {"facing": toward}
        if best is None:
            return {}
    end, path, direction = best
    reserved.add(end)
    directions.append(direction)
    return {"path": path}


def patrol(world, arena):
    from .strategy import plan
    mice = arena.get("mice") or []
    enemies = arena.get("enemy") or []
    center = tuple((n - 1) / 2 for n in world.size)
    ring = min(center) - 17.5
    # A mid-round strategy switch must not send a deep carrier back to spawn.
    if not mice or ring < 40 or all(hypot(m["position"][0] - center[0], m["position"][1] - center[1])
                                    < ring - 21 for m in mice):
        return plan(world, arena)
    reserved = set(world.previous.values())
    hits = group_dash(world, mice, enemies, reserved)
    body = {"roundId": arena["roundId"], "turnNo": arena["turnNo"], "mice": []}
    if (len(mice) <= 2 and world.party_age > 10 and not hits
            and not any(money(m) >= 3 for m in mice)):
        return dict(body, recall=True)
    directions = []
    for m in sorted(mice, key=lambda m: m.get("dashCooldown", 0)):
        if m["id"] in hits:
            body["mice"].append(hits[m["id"]])
            continue
        if (m["hp"] <= 50 and (m.get("pocket") or {}).get("cheese")
                and tuple(m["position"]) not in world.balls):
            action = {"heal": 1}
        else:
            action = position(world, m, enemies, reserved, directions, ring, center)
        if action:
            body["mice"].append({"id": m["id"], **action})
    return body
