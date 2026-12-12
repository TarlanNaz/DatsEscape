"""An alternative for rounds where traps dominate the approach to the centre."""

from collections import deque
from itertools import combinations
from math import hypot

from .strategy import dash_choices, distance, hazards_at, money
from .world import DIRECTIONS, neighbors


def group_dash(world, mice, enemies, reserved):
    # A mouse has at most one landing cell per visible target. Keep alternatives
    # for the same landing: a shorter route can belong to a mouse needed elsewhere.
    choices = {}
    ring = (min(world.size) - 1) / 2 - 17.5
    landings = {}
    for i, mouse in enumerate(mice):
        for foe, damage, end, cmd in dash_choices(world, mouse, enemies, reserved,
                                                  protect_cargo=False, ring=ring):
            choices.setdefault(foe["id"], (foe, []))[1].append((1 << i, damage, end, cmd))
            landings.setdefault(end, set()).add(foe["id"])

    # Use one bit per mouse and one per landing disputed by different targets.
    disputed = {end: 1 << (len(mice) + i) for i, (end, rivals) in enumerate(landings.items())
                if len(rivals) > 1}
    plans = {0: (0, ())}
    for foe, options in choices.values():
        hp = foe["hp"]
        # A target that can dash often escapes unharmed in recorded turns.
        # This is a relative weight, not a rule.
        chance = 1.0 if foe.get("dashCooldown") else .76
        earlier = list(plans.items())
        for count in range(1, min(4, len(options)) + 1):
            for subset in combinations(options, count):
                ends = {v[2] for v in subset}
                if len(ends) != count:
                    continue
                damage = sum(v[1] for v in subset)
                if count > 1 and damage - min(v[1] for v in subset) >= hp:
                    continue
                mask = sum(v[0] for v in subset) | sum(disputed.get(p, 0) for p in ends)
                used = sum(len(v[3]["path"]) - 1 for v in subset)
                value = min(damage, hp) + (100 if damage >= hp else 10 * damage / hp)
                if 20 * count >= hp:
                    value += 18
                value = chance * value - .35 * used
                for busy, (score, selected) in earlier:
                    if busy & mask:
                        continue
                    key = mask | busy
                    if score + value > plans.get(key, (0,))[0]:
                        plans[key] = (score + value, selected + subset)
        # Bound work in crowded corridors with many contested cells.
        if len(plans) > 256:
            plans = dict(sorted(plans.items(), key=lambda p: p[1][0], reverse=True)[:256])
    hits = {}
    for _, _, end, cmd in max(plans.values(), key=lambda p: p[0])[1]:
        hits[cmd["id"]] = cmd
        reserved.add(end)
    return hits


def defensive_turn(world, mouse, foes, style="patrol"):
    """Turn before hits when an ordinary move would come too late."""
    # Guard also covers a vulnerable back before a second hit becomes fatal.
    cutoff = 70 if style == "patrol-guard" else 50
    if (mouse.get("dashCooldown", 0) <= 1 or mouse.get("immunityTurns")
            or (mouse.get("equipment") or {}).get("armor") or not 20 < mouse["hp"] <= cutoff):
        return None
    x, y = mouse["position"]
    if (x, y) in world.balls:
        return None
    threats = []
    for foe in foes:
        if foe.get("dashCooldown"):
            continue
        vx, vy = DIRECTIONS[foe["facing"]]
        ex, ey = foe["position"]
        dx, dy = x - ex, y - ey
        d = abs(dx - vx) + abs(dy - vy)
        if dx*vx + dy*vy < 0 or d > 11 or (x-vx, y-vy) in world.walls:
            continue
        threats.append((vx, vy, 1 / (d + 4)))
    if not threats:
        return None

    def cost(facing):
        dx, dy = DIRECTIONS[facing]
        total = 0
        for vx, vy, weight in threats:
            alignment = dx*vx + dy*vy
            damage = 50 if alignment == 1 else 20 if alignment == -1 else 30
            total += weight * (damage + 40 * (damage >= mouse["hp"]))
        return total

    best = min(DIRECTIONS, key=cost)
    if cost(mouse["facing"]) - cost(best) >= 3:
        return {"facing": best}
    return None


def exposure(cell, heading, threats):
    """Approximate next-turn risk from visible opponents on the open ring."""
    x, y = cell
    dx, dy = heading
    cost = 0
    for ex, ey, vx, vy in threats:
        ox, oy = x - ex, y - ey
        d = abs(ox) + abs(oy)
        if d > 11 or ox*vx + oy*vy < 0:
            continue
        # A mouse directly in front of this opponent can be struck next turn.
        cost += 3 + 1.5 * (dx*vx + dy*vy) + .25 * max(0, 7 - d)
    return cost


def sight_value(x, y, dx, dy, rivals, walls=()):
    """Prefer a view with several follow-up options over a single rival."""
    first = second = 0
    for ex, ey, vx, vy, hp in rivals:
        ox, oy = ex - x, ey - y
        ahead = ox*dx + oy*dy
        d = abs(ox) + abs(oy)
        # A visible rival can still have a wall on the required landing cell.
        if ahead < 0 or d > 12 or (ex-dx, ey-dy) in walls:
            continue
        alignment = dx*vx + dy*vy
        damage = 50 if alignment == 1 else 20 if alignment == -1 else 30
        score = 9 + damage/5 + 6*(hp <= damage) - .9*abs(d - 5)
        if ahead > 2:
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


def position(world, m, foes, reserved, directions, ring, center, style="patrol"):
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
    risk_weight, spacing = (4.5 if cooling else .9), 9
    if style == "patrol-push":
        risk_weight, spacing = (3.0 if cooling else .45), 6
    elif style == "patrol-guard":
        risk_weight, spacing = (6.0 if cooling else 1.45), 10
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
                    value += .5 * progress - .8 * abs(dist - spacing) + 1.1 * forward
                else:
                    value += sight_value(x, y, dx, dy, rivals, world.walls)
                    value += -.65 * abs(dist - 5) - 5.2 * directions.count(direction)
                    value += .2 * progress + (4 if ahead > 0 else 0)
            else:
                value += 1.5 * progress + 3.5 * forward
            if m.get("immunityTurns", 0) <= 1:
                risk = exposure(q, (dx, dy), threats)
                value -= risk * risk_weight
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


def patrol(world, arena, *, last_turn=None, style="patrol"):
    from .strategy import plan
    mice = arena.get("mice") or []
    enemies = arena.get("enemy") or []
    center = tuple((n - 1) / 2 for n in world.size)
    ring = min(center) - 17.5
    # A mid-round strategy switch must not send a deep carrier back to spawn.
    if not mice or ring < 40 or all(hypot(m["position"][0] - center[0], m["position"][1] - center[1])
                                    < ring - 21 for m in mice):
        return plan(world, arena, last_turn=last_turn)
    reserved = set(world.previous.values())
    hits = group_dash(world, mice, enemies, reserved)
    body = {"roundId": arena["roundId"], "turnNo": arena["turnNo"], "mice": []}
    # A recall costs the survivors and five turns before a fresh party can
    # even start leaving spawn. Preserve the squad for the closing turns.
    closing = last_turn is not None and 0 <= last_turn - arena["turnNo"] <= 10
    if (not closing and len(mice) <= 2 and world.party_age > 10 and not hits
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
            action = (defensive_turn(world, m, enemies, style)
                      or position(world, m, enemies, reserved, directions, ring, center, style))
        if action:
            body["mice"].append({"id": m["id"], **action})
    return body
