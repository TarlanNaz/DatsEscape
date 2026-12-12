"""Check saved GET /api/arena observations without credentials or network access."""

import argparse
import json
import math
from collections import Counter
from pathlib import Path


FACING = {"up": (0, -1), "right": (1, 0), "down": (0, 1), "left": (-1, 0)}
ACTIONS = ("move", "dash", "turn", "heal", "wait", "recall")
REASONS = ("border", "wall", "spawn", "collision", "trap", "teleport",
           "invalid", "noCheese", "dead", "recalled")


def require(condition, field):
    if not condition:
        # Do not echo values, identifiers or raw server responses.
        raise ValueError(field)


def pair(value):
    return isinstance(value, list) and len(value) == 2 and all(type(n) is int for n in value)


def check_frame(frame, previous, exits, counts):
    """Validate a frame and compare only consecutive observations of one round."""
    require(isinstance(frame, dict), "arena")
    require(isinstance(frame.get("roundId"), str) and frame["roundId"], "roundId")
    require(type(frame.get("turnNo")) is int and frame["turnNo"] >= 0, "turnNo")
    delay = frame.get("nextTurnIn")
    require(type(delay) is int or (type(delay) is float and math.isfinite(delay)), "nextTurnIn")
    size = frame.get("size")
    require(pair(size) and min(size) > 0, "size")
    if not previous or previous["roundId"] != frame["roundId"]:
        previous = None
        exits.clear()
    else:
        require(size == previous["size"], "size changed within round")
        require(frame["turnNo"] > previous["turnNo"], "turnNo order")
        if frame["turnNo"] != previous["turnNo"] + 1:
            previous = None
    counts["frames"] += 1
    counts[f"size:{size[0]}x{size[1]}"] += 1
    if previous:
        counts["pairs"] += 1

    def position(p, field):
        require(pair(p) and 0 <= p[0] < size[0] and 0 <= p[1] < size[1], field)

    for key in ("cells", "walls", "coins", "cheese", "evacuationCells"):
        require(isinstance(frame.get(key, []), list), key)
        for i, p in enumerate(frame.get(key, [])):
            position(p, f"{key}[{i}]")
    if frame.get("evacuationCells"):
        counts["frames_with_exits"] += 1
        exits.update(map(tuple, frame["evacuationCells"]))

    mice = check_entities(frame, position, counts)
    paths = frame.get("acceptedPaths", {})
    require(isinstance(paths, dict), "acceptedPaths")
    for mid, path in paths.items():
        require(mid in mice and isinstance(path, list) and path, "acceptedPaths")
        x, y = mice[mid]["position"]
        for i, step in enumerate(path):
            position(step, f"acceptedPaths step {i + 1}")
            require(abs(step[0] - x) + abs(step[1] - y) == 1, f"acceptedPaths step {i + 1}")
            x, y = step
        counts["recorded_paths"] += 1
    old = {m["id"]: m for m in previous.get("mice", [])} if previous else None
    if old:
        for mid in mice.keys() & old.keys():
            before, after = old[mid].get("immunityTurns"), mice[mid].get("immunityTurns")
            if before is not None and after is not None and after > before:
                counts[f"immunity:{before}->{after}"] += 1
    previous_paths = previous.get("acceptedPaths", {}) if previous else {}
    check_results(frame.get("moves", []), mice, old, previous_paths, exits, counts)


def check_entities(frame, position, counts):
    mice = {}
    for key in ("mice", "enemy", "traps", "bags", "moves"):
        require(isinstance(frame.get(key, []), list), key)
        for i, obj in enumerate(frame.get(key, [])):
            field = f"{key}[{i}]"
            require(isinstance(obj, dict), field)
            position(obj.get("position"), field + ".position")
            if key != "bags":
                facing = obj.get("facing")
                require(isinstance(facing, str) and facing in FACING, field + ".facing")
            if key in ("mice", "enemy"):
                require(isinstance(obj.get("id"), str) and obj["id"], field + ".id")
                if "immunityTurns" in obj:
                    turns = obj["immunityTurns"]
                    require(type(turns) is int and turns >= 0, field + ".immunityTurns")
            if key == "mice":
                require(obj["id"] not in mice, field + ".id duplicate")
                require(type(obj.get("speed")) is int and obj["speed"] > 0, field + ".speed")
                mice[obj["id"]] = obj
            elif key == "enemy":
                if "seenBy" not in obj:
                    counts["enemy_without_seenBy"] += 1
                viewers = obj.get("seenBy", [])
                require(isinstance(viewers, list) and all(
                    isinstance(mid, str) and mid in mice for mid in viewers), field + ".seenBy")
            elif key == "traps":
                require(obj.get("type") == "ball", field + ".type")
            elif key == "bags" and all(m["position"] != obj["position"] for m in mice.values()):
                items = ("cheese", "coins", "armor", "cap", "belt", "boots")
                counts["distant_bags"] += 1
                if all(obj.get(k) == 0 for k in items):
                    counts["distant_bags_with_zeros"] += 1

    return mice


def check_results(moves, mice, old, previous_paths, exits, counts):
    results = set()
    for i, move in enumerate(moves):
        field = f"moves[{i}]"
        mid = move.get("mouseId")
        require(isinstance(mid, str) and mid and mid not in results, field + ".mouseId")
        results.add(mid)
        require(move.get("action") in ACTIONS, field + ".action")
        if "reason" in move:
            require(move["reason"] in REASONS, field + ".reason")
            counts["reason:" + move["reason"]] += 1
        for key in ("alive", "completed"):
            require(type(move.get(key)) is bool, field + "." + key)
        for key in ("requested", "steps"):
            require(type(move.get(key)) is int and move[key] >= 0, field + "." + key)
        require(move["steps"] <= move["requested"], field + ".steps > requested")
        counts["moves"] += 1
        on_exit = tuple(move["position"]) in exits
        if mid in mice:
            require(move["alive"], field + ".alive")
            for key in ("position", "facing"):
                require(move[key] == mice[mid][key], field + "." + key + " differs from mice")
            counts["matched"] += 1
            if on_exit:
                counts["still_on_exit"] += 1
        elif move["alive"]:
            # Results precede evacuation. A missing mouse alone cannot confirm points.
            candidate = on_exit and move["action"] != "recall"
            counts["possible_exits" if candidate else "alive_missing"] += 1
        else:
            counts["not_alive"] += 1
        if old is not None:
            require(mid in old, field + ".mouseId missing from previous frame")
            check_motion(old[mid], move, field, counts)
            if mid in previous_paths:
                check_path(old[mid], move, previous_paths[mid], field)
                counts["checked_paths"] += 1
    missing = previous_paths.keys() - results
    if missing:
        counts["paths_without_result"] += len(missing)


def check_path(mouse, move, path, field):
    require(move["action"] in ("move", "dash"), field + ".action differs from acceptedPaths")
    require(move["requested"] == len(path), field + ".requested differs from acceptedPaths")
    n = move["steps"]
    if move.get("reason") == "teleport":
        return
    end = path[n - 1] if n else mouse["position"]
    require(move["position"] == end, field + ".position differs from acceptedPaths")
    if move["action"] == "move" and n:
        x, y = path[n - 2] if n > 1 else mouse["position"]
        require(FACING[move["facing"]] == (end[0] - x, end[1] - y),
                field + ".facing differs from acceptedPaths")


def check_motion(mouse, move, field, counts):
    if move["action"] == "dash":
        require(move["facing"] == mouse["facing"], field + ".dash facing")
        counts["dash_facing"] += 1
    if move["action"] == "move" and move.get("reason") != "invalid":
        require(move["requested"] <= mouse["speed"], field + ".requested > speed")
    if move.get("reason") == "teleport":
        return  # The landing is not the entrance and adds no steps.
    x, y = mouse["position"]
    dx, dy = move["position"][0] - x, move["position"][1] - y
    extra = move["steps"] - abs(dx) - abs(dy)
    require(extra >= 0 and extra % 2 == 0, field + ".steps inconsistent with displacement")
    if move["action"] == "move" and move["steps"] == 1:
        require(FACING[move["facing"]] == (dx, dy), field + ".one-step facing")
        counts["one_step:" + move["facing"]] += 1


def audit(source):
    """One recording per directory. Aliases are local to the recording."""
    files = sorted(source.glob("*.json")) if source.is_dir() else [source]
    require(files, "no JSON snapshots")
    counts, exits, previous = Counter(), set(), None
    for path in files:
        try:
            frame = json.loads(path.read_text(encoding="utf-8-sig"))
            check_frame(frame, previous, exits, counts)
        except (OSError, UnicodeError, json.JSONDecodeError):
            raise ValueError(f"{path.name}: unreadable JSON") from None
        except ValueError as exc:
            raise ValueError(f"{path.name}: {exc}") from None
        previous = frame
    unpaired = counts["recorded_paths"] - counts["checked_paths"] - counts["paths_without_result"]
    if unpaired:
        counts["paths_without_next_frame"] = unpaired
    return counts


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("sources", type=Path, nargs="+", help="JSON file or recording directory")
    args = parser.parse_args()
    totals = Counter(frames_with_exits=0, possible_exits=0, alive_missing=0, still_on_exit=0)
    for source in args.sources:
        try:
            totals.update(audit(source))
        except ValueError as exc:
            parser.error(f"{source.name}: {exc}")
    print(json.dumps(totals, sort_keys=True, indent=2))


if __name__ == "__main__":
    main()
