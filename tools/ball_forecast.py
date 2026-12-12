"""Backtest rolling-ball warnings on completed ordinary moves from arena snapshots."""

from collections import Counter
from itertools import pairwise

DIRECTIONS = {"up": (0, -1), "down": (0, 1), "left": (-1, 0), "right": (1, 0)}
HORIZONS = (0, 1, 5)


def project(ball, age, walls, size):
    """Project an old sighting to the current turn. Unknown cells are treated as open."""
    x, y = ball["position"]
    dx, dy = DIRECTIONS[ball["facing"]]
    cells = set()
    for step in range(6 * (age + 1) + 1):
        if step >= 6 * age:
            cells.add((x, y))
        if (x + dx, y + dy) in walls or not (0 <= x + dx < size[0] and 0 <= y + dy < size[1]):
            dx, dy = -dx, -dy
        x, y = x + dx, y + dy
    return cells


def distance(p, q):
    return abs(p[0] - q[0]) + abs(p[1] - q[1])


def unavoidable(start, end, steps, facing, danger, walls, size):
    """Could any path matching the result have avoided all projected ball cells?

    Only entered cells count. Keep revisits at different steps, since neither
    shortest paths nor a specific route can be assumed from the recording.
    """
    if not any(distance(start, p) + distance(p, end) <= steps for p in danger):
        return False
    dx, dy = DIRECTIONS[facing]
    penultimate = end[0] - dx, end[1] - dy
    frontier = {start}
    for remaining in range(steps - 2, -1, -1):
        frontier = {
            (x + u, y + v)
            for x, y in frontier
            for u, v in DIRECTIONS.values()
            if 0 <= x + u < size[0] and 0 <= y + v < size[1]
            and (x + u, y + v) not in walls
            and (x + u, y + v) not in danger
            and distance((x + u, y + v), penultimate) <= remaining
        }
    return end in danger or penultimate not in frontier


def matches_result(path, start, end, move, walls, size):
    """Use a recorded route only when the next snapshot confirms its execution."""
    if (not isinstance(path, list) or not path or len(path) != move["steps"]
            or move.get("requested", len(path)) != len(path)
            or move.get("position", list(end)) != list(end)):
        return False
    previous = start
    for cell in path:
        if (not isinstance(cell, list) or len(cell) != 2 or not all(type(v) is int for v in cell)
                or not (0 <= cell[0] < size[0] and 0 <= cell[1] < size[1])
                or tuple(cell) in walls or distance(previous, cell) != 1):
            return False
        direction = cell[0] - previous[0], cell[1] - previous[1]
        previous = tuple(cell)
    return previous == end and direction == DIRECTIONS[move["facing"]]


def compare(frames, size):
    """Compare prediction horizons using only data available before each move."""
    reports = {age: Counter(loss_75=0, unchanged=0, warned_loss_75=0, warned_unchanged=0)
               for age in HORIZONS}
    sources = Counter(recorded=0, inferred=0, inconsistent=0)
    walls = set()
    for i, (before, after) in enumerate(pairwise(frames)):
        walls.update(before.walls)
        if after.turn != before.turn + 1:
            continue
        forecasts = {age: set() for age in HORIZONS}
        for age in range(min(i, max(HORIZONS)) + 1):
            previous = frames[i - age]
            if previous.turn != before.turn - age:
                break
            for ball in previous.balls:
                path = project(ball, age, walls, size)
                for limit in HORIZONS:
                    if age <= limit:
                        forecasts[limit].update(path)

        for mid, mouse in before.mice.items():
            move = after.moves.get(mid, {})
            new = after.mice.get(mid)
            if (not new or move.get("action") != "move" or move.get("completed") is not True
                    or move.get("alive") is not True or move.get("reason")
                    or move.get("steps", 0) <= 0 or move.get("facing") not in DIRECTIONS
                    or (mouse.get("equipment") or {}).get("cap")):
                continue
            loss = mouse["hp"] - new["hp"]
            if loss not in (0, 75):
                continue
            start, end = tuple(mouse["position"]), tuple(new["position"])
            route = None
            if mid in before.paths:
                path = before.paths[mid]
                if not matches_result(path, start, end, move, walls, size):
                    sources["inconsistent"] += 1
                    continue
                route = set(map(tuple, path))
            sources["recorded" if route is not None else "inferred"] += 1
            label = "loss_75" if loss == 75 else "unchanged"
            for age, danger in forecasts.items():
                reports[age][label] += 1
                if not danger:
                    continue
                if route is not None:
                    warned = not danger.isdisjoint(route)
                else:
                    warned = unavoidable(start, end, move["steps"], move["facing"],
                                         danger, walls, size)
                if warned:
                    reports[age]["warned_" + label] += 1
    reports["paths"] = sources
    return reports
