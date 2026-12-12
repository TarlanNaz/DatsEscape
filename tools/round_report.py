"""Summarize saved DatsEscape rounds without contacting the game server."""

import argparse
import json
import re
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

DIRECTIONS = {"right": (1, 0), "left": (-1, 0), "up": (0, -1), "down": (0, 1)}


def recalled(move):
    return move.get("reason") == "recalled" or (
        move["action"] == "recall" and not move.get("reason") and move["alive"] is False
    )


@dataclass
class Actions:
    deaths: Counter[str] = field(default_factory=Counter)
    dash_cuts: Counter[str] = field(default_factory=Counter)
    recalled: int = 0
    routes: int = 0
    cut: int = 0
    dashes: int = 0
    steps: int = 0

    def record_move(self, move):
        action = move["action"]
        reason = move.get("reason") or "other"
        alive, completed = move["alive"], move["completed"]
        if not isinstance(alive, bool) or not isinstance(completed, bool):
            raise TypeError("alive and completed must be booleans")
        if recalled(move):
            self.recalled += 1
        elif not alive:
            self.deaths[reason] += 1
        if action in ("move", "dash"):
            if type(move["steps"]) is not int or move["steps"] < 0:
                raise TypeError("invalid step count")
            self.routes += 1
            self.steps += move["steps"]
            if not completed:
                self.cut += 1
            if action == "dash":
                self.dashes += 1
                if not completed:
                    self.dash_cuts[reason] += 1

    @property
    def finished(self):
        return self.dashes - self.dash_cuts.total()


@dataclass
class Observations:
    """Checks that need the same mouse aliases on consecutive snapshots."""

    vanished: int = 0
    recalled_coins: int = 0
    recalls: int = 0
    windows: int = 0
    returns: int = 0
    dashes: int = 0
    carrying: int = 0
    ready: int = 0
    finished: int = 0
    matching_targets: int = 0

    def compare(self, before, enemies, after, moves):
        explained = {m["mouseId"] for m in moves}
        self.vanished += len(before.keys() - after.keys() - explained)
        for move in moves:
            mid = move["mouseId"]
            if mid not in before:
                continue
            mouse = before[mid]
            coins = (mouse.get("pocket") or {}).get("coins", 0)
            if recalled(move):
                self.recalled_coins += coins
            if move["action"] != "dash":
                continue
            self.dashes += 1
            self.carrying += coins > 0
            self.ready += mouse.get("dashCooldown") == 0
            if move["completed"]:
                self.finished += 1
                # The submitted target is absent from the recordings. Check
                # for a compatible visible enemy, not a confirmed hit.
                dx, dy = DIRECTIONS[mouse["facing"]]
                x, y = move["position"]
                self.matching_targets += any(
                    enemy["position"] == [x + dx, y + dy]
                    and mid in (enemy.get("seenBy") or [])
                    for enemy in enemies
                )

    def check_recall(self, turn, mice):
        self.recalls += 1
        if all(t in mice for t in range(turn + 1, turn + 7)):
            self.windows += 1
            if all(not mice[t] for t in range(turn + 1, turn + 6)) and len(mice[turn + 6]) == 7:
                self.returns += 1


@dataclass
class RoundReport:
    turns: set[int] = field(default_factory=set)
    outcomes: Counter[str] = field(default_factory=Counter)
    actions: Actions = field(default_factory=Actions)
    observed: Observations = field(default_factory=Observations)
    by_strategy: dict[str, Actions] = field(default_factory=dict)
    no_snapshot: list[int] = field(default_factory=list)
    empty_moves: list[int] = field(default_factory=list)

    @property
    def missing(self):
        return max(self.turns) - min(self.turns) + 1 - len(self.turns)


def read_log(folder: Path):
    log = folder.with_suffix(".log")
    commands = {}
    if log.is_file():
        # Ignore cumulative counters, which can survive a restart.
        with log.open(encoding="utf-8-sig", errors="replace") as stream:
            for line in stream:
                match = re.match(r"turn=(\d+) (\w+)\b", line)
                if match:
                    mode = re.search(r"\bstrategy=([\w-]+)", line)
                    recall = bool(re.search(r"\bactions=0/[12]\b", line))
                    commands.setdefault(int(match[1]), (match[2], mode[1] if mode else None, recall))
    return commands


def read_recording(folder, report, results):
    """Keep aliases local to the process which recorded the frames."""
    round_id = None
    mice, enemies = {}, {}
    for path in folder.glob("entity-*-*.json"):
        try:
            arena = json.loads(path.read_text(encoding="utf-8-sig"))
            turn = arena["turnNo"]
            if type(turn) is not int or turn < 0 or not isinstance(arena["roundId"], str):
                raise TypeError("invalid turn or round")
            if round_id is not None and arena["roundId"] != round_id:
                raise ValueError(f"{folder.name}: несколько раундов в одной записи")
            round_id = arena["roundId"]
            if turn in report.turns:
                raise ValueError(f"{folder.name}: повтор хода {turn}")
            report.turns.add(turn)
            mice[turn] = {m["id"]: m for m in arena.get("mice") or []}
            enemies[turn] = arena.get("enemy") or []
            moves = arena.get("moves", [])
            if not isinstance(moves, list):
                raise TypeError("invalid move list")
            for move in moves:
                report.actions.record_move(move)
            results[turn] = moves
        except (KeyError, TypeError, json.JSONDecodeError) as error:
            raise ValueError(f"{path.name}: повреждённый снимок") from error
    if not mice:
        raise ValueError(f"{folder.name}: нет снимков")
    for n in mice:
        if n + 1 in mice:
            try:
                report.observed.compare(mice[n], enemies[n], mice[n + 1], results[n + 1])
            except (AttributeError, KeyError, TypeError, ValueError) as error:
                raise ValueError(f"{folder.name}: повреждена пара ходов {n}–{n+1}") from error
    return mice


def summarize(folders: list[Path]) -> RoundReport:
    """Combine explicitly grouped, disjoint recordings of a single round."""
    report = RoundReport()
    accepted, results = {}, {}
    for folder in folders:
        mice = read_recording(folder, report, results)
        commands = read_log(folder)
        for n in mice:
            if n not in commands:
                continue
            outcome, mode, recall = commands[n]
            report.outcomes[outcome] += 1
            if outcome == "accepted":
                accepted[n] = mode
                if recall:
                    report.observed.check_recall(n, mice)
    # A mode switch on turn N+1 cannot change who planned turn N.
    for turn, mode in sorted(accepted.items()):
        if turn + 1 not in results:
            report.no_snapshot.append(turn)
        elif not results[turn + 1]:
            report.empty_moves.append(turn)
        elif mode:
            actions = report.by_strategy.setdefault(mode, Actions())
            for move in results[turn + 1]:
                actions.record_move(move)
    return report


def ratio(part, total):
    if not total:
        return "–"
    return f"{part}/{total} ({part / total:.1%})".replace(".", ",")


def reasons(counts):
    return ", ".join(f"{key} {counts[key]}" for key in sorted(counts)) or "–"


def main(argv=None):
    parser = argparse.ArgumentParser(description="Сравнить локальные записи DatsEscape")
    parser.add_argument("--round", dest="rounds", action="append", type=Path,
                        nargs="+", required=True, metavar="DIR",
                        help="каталоги одной игры, включая перезапуски. "
                             "Повторите --round для следующей игры")
    args = parser.parse_args(argv)
    for folders in args.rounds:
        try:
            r = summarize(folders)
        except (ValueError, OSError) as error:
            parser.error(str(error))
        total = r.outcomes.total()
        active = total - r.outcomes["wait"] - r.outcomes["preview"]
        a = r.actions
        print(" + ".join(p.name for p in folders))
        print(f"  Снимки {min(r.turns)}–{max(r.turns)}, всего {len(r.turns)}, "
              f"пропусков внутри {r.missing}, строк журнала {total}")
        print(f"  Принято на ходах с планом {ratio(r.outcomes['accepted'], active)}")
        if r.no_snapshot or r.empty_moves:
            print(f"  Принятые ходы без следующего снимка {r.no_snapshot}, "
                  f"с пустым moves {r.empty_moves}")
        print(f"  Шагов {a.steps}, прервано маршрутов {ratio(a.cut, a.routes)}")
        print(f"  Завершено рывков {ratio(a.finished, a.dashes)}, "
              f"причины остановки {reasons(a.dash_cuts)}")
        print(f"  Погибло по moves {a.deaths.total()} ({reasons(a.deaths)}), "
              f"отозвано мышей {a.recalled}")
        for mode, actions in sorted(r.by_strategy.items()):
            print(f"  {mode} – рывки {ratio(actions.finished, actions.dashes)}, "
                  f"погибло {actions.deaths.total()}, отозвано {actions.recalled}")
        obs = r.observed
        print(f"  Исчезли без результата на соседних снимках {obs.vanished}")
        if total:
            print(f"  Принято запросов отзыва {obs.recalls}, полный отряд на N + 6 "
                  f"{ratio(obs.returns, obs.windows)}")
        print(f"  Монет у отозванных {obs.recalled_coins}, рывков с грузом {obs.carrying}")
        print(f"  Рывки без перезарядки {ratio(obs.ready, obs.dashes)}, "
              f"цель в личном обзоре по направлению головы {ratio(obs.matching_targets, obs.finished)}")


if __name__ == "__main__":
    main()
