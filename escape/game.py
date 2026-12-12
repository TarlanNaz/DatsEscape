"""Run one team. Diagnostics never print HTTP headers or raw server errors."""

import json
import re
import time
from collections import Counter
from pathlib import Path

from .api import RateLimit
from .strategy import plan, money
from .patrol import patrol
from .world import World, DIRECTIONS, neighbors

STRATEGIES = ("collect", "patrol", "patrol-push", "patrol-guard")


def arena_ok(a):
    return (isinstance(a, dict) and isinstance(a.get("turnNo"), int)
            and isinstance(a.get("roundId"), str) and a["roundId"]
            and isinstance(a.get("nextTurnIn"), (int, float))
            and isinstance(a.get("size"), list) and len(a["size"]) == 2
            and all(isinstance(n, int) and n > 0 for n in a["size"])
            and all(isinstance(m, dict) and m.get("id") and len(m.get("position") or []) == 2
                    and isinstance(m.get("speed"), int) and isinstance(m.get("hp"), int)
                    for m in a.get("mice") or []))


def valid_commands(a, body):
    """Last check against the actual snapshot, including stationary mice."""
    if any(a[k] != body[k] for k in ("roundId", "turnNo")):
        return False
    squad = {m["id"]: m for m in a.get("mice") or []}
    if body.get("recall"):
        return 0 < len(squad) <= 2 and not body["mice"]
    ends = {i: tuple(m["position"]) for i, m in squad.items()}
    commanded = set()
    for action in body["mice"]:
        i = action["id"]
        if i not in squad or i in commanded:
            return False
        commanded.add(i)
        if set(action) in ({"id", "path"}, {"id", "path", "target"}):
            path = action["path"]
            if not path:
                return False
            if "target" in action:
                goal = next((e for e in a.get("enemy") or [] if e["id"] == action["target"]), None)
                if (not goal or i not in (goal.get("seenBy") or [])
                        or squad[i].get("dashCooldown") or path[-1] != goal["position"]):
                    return False
                path = path[:-1]
                if len(path) > 11 + 2 * (squad[i].get("equipment") or {}).get("boots", 0):
                    return False
                x, y = path[-1] if path else ends[i]
                if DIRECTIONS.get(squad[i]["facing"]) != (goal["position"][0]-x, goal["position"][1]-y):
                    return False
            elif len(path) > squad[i]["speed"]:
                return False
            for step in path:
                if tuple(step) not in neighbors(ends[i]):
                    return False
                ends[i] = tuple(step)
        elif set(action) == {"id", "facing"}:
            if action["facing"] not in DIRECTIONS:
                return False
        elif set(action) == {"id", "heal"}:
            if not 0 < action["heal"] <= (squad[i].get("pocket") or {}).get("cheese", 0):
                return False
        else:
            return False
    return len(set(ends.values())) == len(ends)


def save_frame(folder, a, names, *, accepted_paths=None):
    # Use a whitelist. Logs and raw HTTP responses never enter the recording.
    snapshot = {k: a[k] for k in (
        "turnNo", "size", "nextTurnIn", "evacuationCells", "walls", "cells",
        "cheese", "coins", "bags", "traps") if k in a}
    def alias(value):
        return names.setdefault(value, f"entity-{len(names)}")
    snapshot["roundId"] = alias(a["roundId"])
    for key in ("mice", "enemy", "moves"):
        snapshot[key] = []
        for obj in a.get(key) or []:
            item = {k: v for k, v in obj.items() if k in (
                "hp", "pocket", "equipment", "action", "speed", "facing", "position",
                "completed", "requested", "steps", "alive", "reason",
                "immunityTurns", "dashCooldown")}
            for k in ("id", "mouseId"):
                if k in obj:
                    item[k] = alias(obj[k])
            if "seenBy" in obj:
                item["seenBy"] = [alias(i) for i in obj["seenBy"] or []]
            snapshot[key].append(item)
    if accepted_paths:
        # World.remember already strips the dash target. Never store raw commands.
        paths = {alias(mid): path for mid, path in accepted_paths.items() if path}
        if paths:
            snapshot["acceptedPaths"] = paths
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    name = f"{snapshot['roundId']}-{a['turnNo']:06}.json"
    (folder / name).write_text(json.dumps(snapshot, separators=(",", ":")), encoding="utf-8")


class Bot:
    def __init__(self, client, *, dry_run=False, record=None, emit=print, resume=None,
                 strategy="collect", mode_file=None, last_turn=None):
        self.client = client
        self.dry_run = dry_run
        self.record = record
        self.names = {}
        self.emit = emit
        self.world = World()
        self.stats = Counter()
        self.need_logs = False
        self.reported = set()
        self.resume = Path(resume) if resume else None
        self.strategy = strategy
        self.mode_file = Path(mode_file) if mode_file else None
        self.last_turn = last_turn

    def recover(self, arena):
        """Recover static observations after an explicit same-round restart."""
        folder, self.resume = self.resume, None
        files = list(folder.glob("entity-*-*.json"))
        if not files:
            return
        newest = max(files, key=lambda p: p.stat().st_mtime)
        if time.time() - newest.stat().st_mtime > 45:
            return
        last = json.loads(newest.read_text(encoding="utf-8"))
        if last["size"] != arena["size"] or not 0 <= arena["turnNo"] - last["turnNo"] <= 30:
            return
        restored = World()
        for path in sorted(folder.glob(last["roundId"] + "-*.json")):
            snap = json.loads(path.read_text(encoding="utf-8"))
            consecutive = snap["turnNo"] == restored.turn + 1
            recorded = restored.previous_paths if consecutive else {}
            balls = restored.balls if consecutive else set()
            restored.observe_recording(snap)
            # Legacy frames have no route. Don't override the path check or
            # turn a known ball hit into a permanent hatch on the map.
            for m in snap.get("moves", []):
                if (m.get("reason") == "trap" and m["mouseId"] not in recorded
                        and tuple(m["position"]) not in balls):
                    restored.traps[tuple(m["position"])] = snap["turnNo"] - 1
        restored.round_id = arena["roundId"]
        restored.previous.clear()
        restored.previous_paths.clear()
        self.world = restored
        log = folder.with_suffix(".log")
        if log.exists():
            lines = log.read_text(encoding="utf-8", errors="replace").splitlines()
            for line in reversed(lines):
                if line.startswith(f"turn={last['turnNo']} "):
                    for key, value in re.findall(r"(steps|checked|cut|missed|dead|dashes|recalls)=(\d+)", line):
                        self.stats[key] = int(value)
                    break
        self.emit(f"recovered turn={restored.turn} floor={len(restored.floor)}")

    def diagnostics(self, next_read):
        if not self.need_logs or self.dry_run or next_read - self.client.clock() < 0.6:
            return
        r = self.client.request("logs", deadline=next_read - 0.5)
        if r.status != 200 or not isinstance(r.data, list):
            return
        self.need_logs = False
        for event in r.data:
            message = str(event.get("message", ""))
            if not re.search(r"evacuat|scored|эваку", message, re.I):
                continue
            key = event.get("time"), message
            if key not in self.reported:
                self.reported.add(key)
                self.emit("evacuation " + re.sub(r"[a-zA-Z0-9-]{18,}", "[id]", message)[:220])

    def turn(self, a, started):
        client, world = self.client, self.world
        remaining = max(0, a["nextTurnIn"])
        deadline = started + remaining - 0.06
        next_read = client.clock() + remaining + 0.015
        old_turn = world.turn
        same = world.round_id == a["roundId"]
        expected = world.previous_paths
        if not world.observe(a):
            self.stats["repeat"] += 1
            return next_read
        if same and old_turn >= 0:
            self.stats["missed"] += a["turnNo"] - old_turn - 1
        else:
            self.emit(f"round size={world.size} previous={dict(self.stats)}")
            self.stats.clear()
            self.need_logs = False
        if same and old_turn + 1 == world.turn:
            for move in a.get("moves") or []:
                mid = move["mouseId"]
                if mid not in expected:
                    continue
                self.stats["checked"] += 1
                self.stats["steps"] += move.get("steps", 0)
                if move.get("alive") is False:
                    self.stats["dead"] += 1
                if move.get("completed") is False:
                    self.stats["cut"] += 1
                    self.stats["cut:" + (move.get("reason") or "other")] += 1
                if move.get("alive") and mid not in world.previous and move.get("action") != "recall":
                    self.stats["possible_exits"] += 1
                    self.need_logs = True
                if mid in world.previous and expected[mid] and world.previous[mid] != expected[mid][-1]:
                    self.stats["off_target"] += 1
        self.stats["frames"] += 1
        if self.mode_file:
            try:
                choice = self.mode_file.read_text(encoding="utf-8-sig").strip()
                if choice in STRATEGIES:
                    self.strategy = choice
            except (OSError, UnicodeError):
                pass
        body = (patrol(world, a, last_turn=self.last_turn, style=self.strategy)
                if self.strategy in STRATEGIES[1:]
                else plan(world, a))
        if self.dry_run:
            self.emit(json.dumps(body))
            result = "preview"
        elif not body["mice"] and not body.get("recall"):
            result = "wait"
        elif not valid_commands(a, body):
            result = "invalid_plan"
        else:
            r = client.request("move", body, deadline=deadline)
            result = r.outcome() if r.status else "late"
            if r.status:
                self.stats["submitted"] += 1
            self.stats["dashes"] += sum("target" in m for m in body["mice"])
            if body.get("recall"):
                self.stats["recalls"] += 1
            if result in ("unknown", "accepted"):
                world.remember(body)
            if result == "rejected":
                next_read = client.clock() + 0.08
        self.stats[result] += 1
        if self.record:
            try:
                save_frame(self.record, a, self.names,
                           accepted_paths=world.previous_paths if result == "accepted" else None)
            except OSError:
                self.emit("recording disabled: write failed")
                self.record = None
        mice = a.get("mice") or []
        self.emit(f"turn={world.turn} {result} actions={len(body['mice'])}/{len(mice)} "
                  f"cargo={sum(map(money, mice))} floor={len(world.floor)} "
                  f"exits={len(world.exits)} steps={self.stats['steps']} "
                  f"cut={self.stats['cut']} missed={self.stats['missed']} "
                  f"dead={self.stats['dead']} checked={self.stats['checked']} "
                  f"dashes={self.stats['dashes']} heals={sum('heal' in m for m in body['mice'])} "
                  f"recalls={self.stats['recalls']} strategy={self.strategy}")
        return next_read

    def run(self, turns=0, stop=None, until=None):
        client = self.client
        count = failures = 0
        while not turns or count < turns:
            if (stop and Path(stop).exists()) or (until is not None and time.time() >= until):
                break
            try:
                started = client.clock()
                r = client.request("arena")
                if r.status != 200 or not arena_ok(r.data):
                    failures += 1
                    fields = sorted(r.data) if isinstance(r.data, dict) else []
                    detail = f" cause={r.network_error}" if r.network_error else ""
                    self.emit(f"arena status={r.status} retry={failures} fields={fields}{detail}")
                    # A failed connection may itself span multiple turns.
                    # The client still meters every retry in its rolling budget.
                    if r.status == -1:
                        client.sleep(min(.65, .15 * failures))
                    else:
                        client.sleep(min(5, .5 * failures))
                    continue
                failures = 0
                if self.resume:
                    try:
                        self.recover(r.data)
                    except (OSError, ValueError, KeyError):
                        self.emit("map recovery skipped")
                next_read = self.turn(r.data, started)
                count += 1
                self.diagnostics(next_read)
                if not turns or count < turns:
                    client.sleep(max(0.03, next_read - client.clock()))
            except RateLimit:
                self.emit("rate limited, backing off")
                client.sleep(2)
            except (TypeError, ValueError, KeyError, IndexError, AttributeError) as error:
                self.emit(f"invalid state {type(error).__name__} turn={self.world.turn}")
                client.sleep(0.5)
        self.emit(f"summary {dict(self.stats)}")
