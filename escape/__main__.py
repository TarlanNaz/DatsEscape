import argparse
import getpass
import json
import os
import re
import sys
import time
from datetime import datetime
from pathlib import Path

from .api import AccessDenied, Client, RateLimit
from .game import Bot, STRATEGIES
from .strategy import plan
from .patrol import patrol
from .world import World


def main():
    parser = argparse.ArgumentParser(description="DatsEscape")
    parser.add_argument("--final", action="store_true", help="use the official scoring server")
    parser.add_argument("--dry-run", action="store_true", help="read arena but do not submit")
    parser.add_argument("--turns", type=int, default=0, help="cap number of snapshots (0: unlimited)")
    parser.add_argument("--last-turn", type=int, help="last playable turn for evacuation and recall decisions")
    parser.add_argument("--stop-file", help="exit between turns if this file appears")
    parser.add_argument("--start-at", type=datetime.fromisoformat, help="first read at ISO date/time")
    parser.add_argument("--until", type=datetime.fromisoformat, help="stop at ISO date/time with timezone")
    parser.add_argument("--record", help="directory for anonymized arena snapshots")
    parser.add_argument("--resume", type=Path, help="restore a recent recording from this round")
    parser.add_argument("--strategy", choices=STRATEGIES, default="collect")
    parser.add_argument("--mode-file", type=Path, help="optional local file containing a strategy name")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--replay", type=Path, help="offline snapshot or directory of snapshots")
    mode.add_argument("--rounds", action="store_true")
    mode.add_argument("--logs", action="store_true")
    args = parser.parse_args()
    if args.replay:
        world = World()
        files = sorted(args.replay.glob("*.json")) if args.replay.is_dir() else [args.replay]
        for file in files:
            frame = json.loads(file.read_text(encoding="utf-8-sig"))
            if world.observe(frame):
                body = (patrol(world, frame, last_turn=args.last_turn, style=args.strategy)
                        if args.strategy in STRATEGIES[1:]
                        else plan(world, frame, last_turn=args.last_turn))
                print(json.dumps(body))
        return 0
    token = os.environ.get("DATS_TOKEN", "").strip()
    if not token and sys.stdin.isatty():
        token = getpass.getpass("DATS_TOKEN: ").strip()
    if not token or not token.isascii() or not token.isprintable():
        parser.error("Set DATS_TOKEN in the environment")
    client = Client(token, final=args.final)
    print("FINAL" if args.final else "TEST", flush=True)
    try:
        if args.rounds or args.logs:
            r = client.request("rounds" if args.rounds else "logs")
            if r.status != 200:
                print("HTTP", r.status)
                return 1
            if args.rounds and isinstance(r.data, dict):
                print("UTC", r.data.get("now"))
                for item in (r.data.get("rounds") or []):
                    if item.get("status") != "finished":
                        print(item.get("status"), item.get("startAt"), item.get("endAt"))
            elif args.logs and isinstance(r.data, list):
                for event in r.data[-60:]:
                    msg = str(event.get("message", "")).replace(token, "[redacted]")
                    print(event.get("time"), re.sub(r"[a-fA-F0-9-]{24,}", "[id]", msg))
        else:
            end = args.until.timestamp() if args.until else None
            if args.start_at:
                print("Waiting until", args.start_at.isoformat(), flush=True)
                while (delay := args.start_at.timestamp() - time.time()) > 0:
                    if args.stop_file and Path(args.stop_file).exists():
                        return 0
                    time.sleep(min(delay, 1))
            Bot(client, dry_run=args.dry_run, record=args.record,
                resume=args.resume, strategy=args.strategy, mode_file=args.mode_file,
                last_turn=args.last_turn).run(
                    args.turns, args.stop_file, end)
    except AccessDenied:
        print("Access denied. Check the token and team status.")
        return 1
    except RateLimit:
        print("Request limit reached.")
        return 1
    except KeyboardInterrupt:
        print("Stopped")
    finally:
        client.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
