"""Run one team. Diagnostics never print HTTP headers or raw server errors."""

import json
import re
import time
from collections import Counter
from pathlib import Path

from .api import RateLimit
from .strategy import plan, money
from .world import World, DIRECTIONS, neighbors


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
    ends = {i: tuple(m["position"]) for i, m in squad.items()}
    commanded = set()
    for action in body["mice"]:
        i = action["id"]
        if i not in squad or i in commanded:
            return False
        commanded.add(i)
        if set(action) == {"id", "path"}:
            if not 0 < len(action["path"]) <= squad[i]["speed"]:
                return False
            for step in action["path"]:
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


def save_frame(folder, a, names):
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
            snapshot[key].append(item)
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    name = f"{snapshot['roundId']}-{a['turnNo']:06}.json"
    (folder / name).write_text(json.dumps(snapshot, separators=(",", ":")), encoding="utf-8")


class Bot:
    def __init__(self, client, *, dry_run=False, record=None, emit=print):
        self.client = client
        self.dry_run = dry_run
        self.record = record
        self.names = {}
        self.emit = emit
        self.world = World()
        self.stats = Counter()
        self.need_logs = False
        self.reported = set()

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
        body = plan(world, a)
        if self.dry_run:
            self.emit(json.dumps(body))
            result = "preview"
        elif not body["mice"]:
            result = "wait"
        elif not valid_commands(a, body):
            result = "invalid_plan"
        else:
            r = client.request("move", body, deadline=deadline)
            result = r.outcome() if r.status else "late"
            if r.status:
                self.stats["submitted"] += 1
            if result in ("unknown", "accepted"):
                world.remember(body)
            if result == "rejected":
                next_read = client.clock() + 0.08
        self.stats[result] += 1
        if self.record:
            try:
                save_frame(self.record, a, self.names)
            except OSError:
                self.emit("recording disabled: write failed")
                self.record = None
        mice = a.get("mice") or []
        self.emit(f"turn={world.turn} {result} actions={len(body['mice'])}/{len(mice)} "
                  f"cargo={sum(map(money, mice))} floor={len(world.floor)} "
                  f"exits={len(world.exits)} steps={self.stats['steps']} "
                  f"cut={self.stats['cut']} missed={self.stats['missed']} "
                  f"dead={self.stats['dead']} checked={self.stats['checked']}")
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
                    self.emit(f"arena status={r.status} retry={failures} fields={fields}")
                    client.sleep(min(5, 0.5 * failures))
                    continue
                failures = 0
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
