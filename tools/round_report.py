"""Summarize saved DatsEscape rounds without contacting the game server."""

import argparse
import json
import re
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path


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
        if reason == "recalled" or (action == "recall" and reason == "other" and not alive):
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
class RoundReport:
    turns: set[int] = field(default_factory=set)
    outcomes: Counter[str] = field(default_factory=Counter)
    actions: Actions = field(default_factory=Actions)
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
                    commands.setdefault(int(match[1]), (match[2], mode[1] if mode else None))
    return commands


def summarize(folders: list[Path]) -> RoundReport:
    """Combine explicitly grouped, disjoint recordings of a single round."""
    report = RoundReport()
    accepted = {}
    results = {}
    for folder in folders:
        # The bot starts a new alias table on every launch. The same alias
        # across processes is neither necessary nor sufficient to join them.
        round_id = None
        commands = read_log(folder)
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
                if turn in commands:
                    outcome, mode = commands[turn]
                    report.outcomes[outcome] += 1
                    if outcome == "accepted":
                        accepted[turn] = mode
                moves = arena.get("moves", [])
                if not isinstance(moves, list):
                    raise TypeError("invalid move list")
                for move in moves:
                    report.actions.record_move(move)
                results[turn] = moves
            except (KeyError, TypeError, json.JSONDecodeError) as error:
                raise ValueError(f"{path.name}: повреждённый снимок") from error
        if round_id is None:
            raise ValueError(f"{folder.name}: нет снимков")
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


if __name__ == "__main__":
    main()
