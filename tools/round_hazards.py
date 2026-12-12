"""Compare recorded expeditions without launching the client or reading a token."""

import argparse
import json
from collections import Counter
from dataclasses import dataclass
from math import dist
from pathlib import Path
from statistics import median

from .ball_forecast import compare

WINDOW = 5


@dataclass
class Frame:
    turn: int
    mice: dict
    moves: dict
    balls: list
    cheese: list
    walls: set
    paths: dict

    @classmethod
    def read(cls, arena):
        return cls(
            arena["turnNo"],
            {m["id"]: m for m in arena.get("mice") or []},
            {m["mouseId"]: m for m in arena.get("moves") or []},
            [t for t in arena.get("traps") or [] if t["type"] == "ball"],
            arena.get("cheese") or [],
            set(map(tuple, arena.get("walls") or [])),
            arena.get("acceptedPaths") or {},
        )


def coins(mouse):
    return (mouse.get("pocket") or {}).get("coins", 0)


def is_recall(move):
    return move.get("action") == "recall" or move.get("reason") == "recalled"


def is_heal(move):
    return move.get("action") == "heal" and move.get("completed") is True


def injury(before, after, move):
    """Classify only nonfatal injuries with a single, consistent HP signature."""
    if not after or move.get("alive") is not True:
        return None
    loss = before["hp"] - after["hp"]
    if loss == 50 and move.get("reason") == "trap":
        return "hatch"
    if (loss == 75 and move.get("action") == "move" and move.get("completed") is True
            and not move.get("reason")):
        return "possible_ball"
    return None


def follow(frames, index, mid):
    """Start at the result of the injury. Never follow an alias into a new life."""
    healed = False
    for offset in range(1, WINDOW + 1):
        if index + offset >= len(frames):
            return "unknown", healed
        frame = frames[index + offset]
        if frame.turn != frames[index].turn + offset:
            return "unknown", healed
        move = frame.moves.get(mid, {})
        if is_recall(move):
            return "unknown", healed
        if move.get("alive") is False:
            return "dead", healed
        if mid not in frame.mice:
            return "unknown", healed
        if is_heal(move):
            healed = True
    return "survived", healed


def possible_crossing(ball, age, start, end, steps):
    """Upper bound only. Ignore walls and allow either direction along the axis."""
    x, y = ball["position"]
    vertical = ball["facing"] in ("up", "down")
    reach = 6 * (age + 1)
    for shift in range(-reach, reach + 1):
        u, v = (x, y + shift) if vertical else (x + shift, y)
        # Any path through this cell has at least this many steps.
        if abs(start[0] - u) + abs(start[1] - v) + abs(end[0] - u) + abs(end[1] - v) <= steps:
            return True
    return False


def ball_evidence(frames, index, start, end, steps):
    for age in range(min(WINDOW + 1, index + 1)):
        frame = frames[index - age]
        if frames[index].turn - frame.turn != age:
            break
        if any(possible_crossing(ball, age, start, end, steps) for ball in frame.balls):
            return "current" if age == 0 else "earlier_only"
    return "none"


def nearby_cheese(frames, index, mid):
    """Optimistic one-turn reach, before the fatal action and in the preceding turns."""
    for age in range(min(WINDOW + 1, index + 1)):
        frame = frames[index - age]
        mouse = frame.mice.get(mid)
        if not mouse or frames[index].turn - frame.turn != age:
            break
        x, y = mouse["position"]
        if any(abs(u - x) + abs(v - y) <= mouse["speed"] for u, v in frame.cheese):
            return "current" if age == 0 else "earlier_only"
    return "none"


def cargo_stats(frames, size):
    center = tuple((side - 1) / 2 for side in size)
    active = {}
    closest = []
    best = None
    peak = 0
    previous = None
    for frame in frames:
        if previous is None or frame.turn != previous + 1:
            active.clear()
        previous = frame.turn
        carriers = {mid: m for mid, m in frame.mice.items() if coins(m)}
        for mid in active.keys() - carriers.keys():
            del active[mid]
        for mid, mouse in carriers.items():
            radius = dist(mouse["position"], center)
            if mid not in active:
                active[mid] = len(closest)
                closest.append(radius)
            i = active[mid]
            closest[i] = min(closest[i], radius)
            peak = max(peak, coins(mouse))
            if best is None or radius < best["radius"]:
                best = dict(radius=radius, turn=frame.turn, position=mouse["position"],
                            coins=coins(mouse))
    if best:
        best["radius"] = round(best["radius"], 2)
    return dict(stretches=len(closest), max_coins=peak, closest=best,
                median_min_radius=round(median(closest), 2) if closest else None)


def analyze(arenas):
    """Analyze one directory at a time. Pseudonyms restart in each recording."""
    frames = []
    for arena in arenas:
        if not frames:
            round_id, size = arena["roundId"], arena["size"]
        if arena["roundId"] != round_id or arena["size"] != size:
            raise ValueError("use one map and one round per recording")
        if frames and frames[-1].turn >= arena["turnNo"]:
            raise ValueError("turns must be strictly increasing")
        frames.append(Frame.read(arena))
    if not frames:
        raise ValueError("no recorded frames")

    totals = Counter(mouse_turns=0, deaths=0, trap_deaths=0, heals=0, missing_outcomes=0,
                     carriers_killed_by_traps=0, coins_before_trap_deaths=0)
    injuries = {key: Counter(dead=0, survived=0, unknown=0, healed=0)
                for key in ("hatch", "possible_ball")}
    evidence = Counter(current=0, earlier_only=0, none=0, missing_steps=0)
    cheese = Counter(in_pocket=0, low_hp=0, current=0, earlier_only=0, none=0)
    for i, current in enumerate(frames[1:], 1):
        previous = frames[i - 1]
        if current.turn != previous.turn + 1:
            continue
        totals["mouse_turns"] += len(previous.mice)
        for mid, mouse in previous.mice.items():
            after = current.mice.get(mid)
            move = current.moves.get(mid, {})
            if is_recall(move):
                continue
            if move.get("alive") is False:
                totals["deaths"] += 1
                if move.get("reason") == "trap":
                    totals["trap_deaths"] += 1
                    cheese["low_hp"] += mouse["hp"] <= 50
                    cheese["in_pocket"] += (mouse.get("pocket") or {}).get("cheese", 0) > 0
                    cheese[nearby_cheese(frames, i - 1, mid)] += 1
                    if coins(mouse):
                        totals["carriers_killed_by_traps"] += 1
                        totals["coins_before_trap_deaths"] += coins(mouse)
                continue
            if after is None:
                if move.get("alive") is not True:
                    totals["missing_outcomes"] += 1
                continue
            if is_heal(move):
                totals["heals"] += 1
            kind = injury(mouse, after, move)
            if not kind:
                continue
            outcome, healed = follow(frames, i, mid)
            injuries[kind][outcome] += 1
            injuries[kind]["healed"] += healed
            if kind == "possible_ball":
                source = "missing_steps"
                if "steps" in move:
                    source = ball_evidence(frames, i - 1, mouse["position"],
                                           after["position"], move["steps"])
                evidence[source] += 1

    return dict(first_turn=frames[0].turn, last_turn=frames[-1].turn, frames=len(frames),
                totals=totals, follow_turns=WINDOW, injuries=injuries,
                possible_ball_sightings=evidence, before_trap_death=cheese,
                cargo=cargo_stats(frames, size), ball_forecast=compare(frames, size))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("recordings", type=Path, nargs="+", help="one directory per segment")
    args = parser.parse_args()
    reports = []
    for directory in args.recordings:
        files = sorted(directory.glob("entity-*-*.json"))
        try:
            reports.append(analyze(json.loads(path.read_bytes()) for path in files))
        except (OSError, ValueError, KeyError, TypeError, IndexError) as exc:
            parser.error(f"Cannot analyze recording {len(reports) + 1}: {type(exc).__name__}. "
                         "Check files, round, size and turn order.")
    print(json.dumps(reports, indent=2))


if __name__ == "__main__":
    main()
