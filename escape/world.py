"""State derived from arena snapshots. A map lives for exactly one round."""

from collections import Counter, deque
from dataclasses import dataclass, field

type Cell = tuple[int, int]

DIRECTIONS = {"up": (0, -1), "right": (1, 0), "down": (0, 1), "left": (-1, 0)}
BALL_SPEED = 6


def neighbors(p):
    x, y = p
    return ((x + 1, y), (x, y + 1), (x - 1, y), (x, y - 1))


def points(arena, key):
    return {tuple(p) for p in arena.get(key) or []}


@dataclass
class World:
    round_id: str = ""
    turn: int = -1
    size: Cell = (0, 0)
    floor: set[Cell] = field(default_factory=set)
    walls: set[Cell] = field(default_factory=set)
    exits: set[Cell] = field(default_factory=set)
    coins: dict[Cell, int] = field(default_factory=dict)
    cheese: dict[Cell, int] = field(default_factory=dict)
    bags: dict[Cell, int] = field(default_factory=dict)
    traps: dict[Cell, int] = field(default_factory=dict)
    forbidden: set[Cell] = field(default_factory=set)
    visits: Counter = field(default_factory=Counter)
    crossed: Counter = field(default_factory=Counter)
    party_age: int = 0
    spawn: set[Cell] = field(default_factory=set)
    history: dict = field(default_factory=dict)
    seen: set[Cell] = field(default_factory=set)
    balls: set[Cell] = field(default_factory=set)
    ball_sightings: list[tuple[int, Cell, Cell]] = field(default_factory=list)
    enemies: set[Cell] = field(default_factory=set)
    previous: dict = field(default_factory=dict)
    previous_paths: dict = field(default_factory=dict)

    def inside(self, p):
        return 0 <= p[0] < self.size[0] and 0 <= p[1] < self.size[1]

    def observe(self, a):
        if self.round_id != a["roundId"]:
            self.__init__(round_id=a["roundId"])
        if a["turnNo"] <= self.turn:
            return False
        if a["turnNo"] == self.turn + 1:
            for move in a.get("moves") or []:
                self._learn(move)
        self.turn = a["turnNo"]
        self.size = tuple(a["size"])
        self.exits.update(points(a, "evacuationCells"))
        self.walls.update(points(a, "walls"))
        old = self.previous
        self.previous = {m["id"]: tuple(m["position"]) for m in a.get("mice") or []}
        if not self.previous:
            self.party_age = 0
            self.spawn.clear()
            self.history.clear()
        else:
            self.party_age += 1
            if not old and len(self.previous) >= 5:
                self.spawn = set(self.previous.values())
                # The same gate that refused entry from the ring in a previous
                # life must now allow this party to leave. Clear only nearby
                # spawn restrictions, keeping walls and trap history intact.
                self.forbidden = {p for p in self.forbidden
                                  if all(abs(p[0]-x) + abs(p[1]-y) > 5 for x, y in self.spawn)}
            if self.party_age > 8:
                self.forbidden.update(self.spawn - set(self.previous.values()))
        for mid, position in self.previous.items():
            self.history.setdefault(mid, deque(maxlen=13)).append(position)
        self.previous_paths = {}
        self.visits.update(self.previous.values())
        self.enemies = {tuple(m["position"]) for m in a.get("enemy") or []}
        visible = points(a, "cells") | set(self.previous.values()) | self.enemies
        visible.update(points(a, "evacuationCells"))
        coins = points(a, "coins")
        bags = {tuple(b["position"]) for b in a.get("bags") or []}
        visible.update(coins | bags | points(a, "cheese"))
        self.floor.update(visible)
        self.floor.difference_update(self.walls)
        for items, current in ((self.coins, coins), (self.bags, bags),
                               (self.cheese, points(a, "cheese"))):
            for p in (items.keys() & visible) - current:
                items.pop(p)
            items.update(dict.fromkeys(current, self.turn))
        self.seen.update(visible)
        self.seen.update(self.walls)
        self._observe_balls(a.get("traps") or [], visible)
        return True

    def _ball_path(self, position, direction, steps):
        x, y = position
        dx, dy = direction
        path = [position]
        for _ in range(steps):
            if (x + dx, y + dy) in self.walls or not self.inside((x + dx, y + dy)):
                dx, dy = -dx, -dy
                if (x + dx, y + dy) in self.walls or not self.inside((x + dx, y + dy)):
                    break
            x, y = x + dx, y + dy
            path.append((x, y))
        return path

    def _observe_balls(self, traps, visible):
        previous = self.ball_sightings
        self.ball_sightings = []
        self.balls = set()
        observed = set()
        for ball in traps:
            if ball.get("type") != "ball":
                continue
            position = tuple(ball["position"])
            observed.add(position)
            direction = DIRECTIONS.get(ball.get("facing"))
            if direction is None:
                self.balls.add(position)
                continue
            self.ball_sightings.append((self.turn, position, direction))
            self.balls.update(self._ball_path(position, direction, BALL_SPEED))

        # Replay the last six steps with newly discovered walls. Use only the
        # next six steps for planning and never extend an unconfirmed forecast.
        for turn, position, direction in previous:
            if turn != self.turn - 1:
                continue
            path = self._ball_path(position, direction, 2 * BALL_SPEED)[BALL_SPEED:]
            if path and path[0] not in observed and path[0] not in visible:
                self.balls.update(path)

    def _learn(self, move):
        mid = move["mouseId"]
        path = self.previous_paths.get(mid, [])
        n = move.get("steps", 0)
        reason = move.get("reason")
        if not 0 <= n <= len(path) or mid not in self.previous:
            return
        self.floor.update(path[:n])
        self.seen.update(path[:n])
        self.crossed.update(path[:n])
        if n < len(path) and reason in ("wall", "border", "spawn"):
            blocked = path[n]
            if reason == "spawn":
                self.forbidden.add(blocked)
            else:
                self.walls.add(blocked)
            self.seen.add(blocked)
        if reason in ("teleport", "trap"):
            entrance = path[n - 1] if n else self.previous[mid]
            # A surviving trap interruption identifies a hatch even if a
            # projected ball path happened to overlap this cell.
            if reason == "teleport" or move.get("alive") is True or entrance not in self.balls:
                self.traps[entrance] = self.turn

    def remember(self, body):
        self.previous_paths = {}
        for m in body["mice"]:
            path = m.get("path", [])
            if "target" in m:
                path = path[:-1]
            self.previous_paths[m["id"]] = list(map(tuple, path))
