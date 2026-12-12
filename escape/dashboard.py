"""Read-only local dashboard. No network access to the game or team credentials."""

import argparse
import json
import re
import time
from collections import defaultdict, deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Lock
from urllib.parse import urlsplit


class Tracker:
    def __init__(self, directory=None):
        self.directory = directory
        self.prefix = None
        self.cache = {}
        self.last = -1
        self.round = 0

    def reset(self):
        self.floor, self.walls, self.exits, self.traps = set(), set(), set(), set()
        self.trails = defaultdict(lambda: deque(maxlen=32))
        self.numbers = {}
        self.round += 1
        self.last = -1
        self.cache = {}

    def read(self):
        folder = self.directory
        if folder is None:
            marker = Path("local/active.txt")
            if not marker.exists():
                return {}
            label = marker.read_text().strip()
            if not re.fullmatch(r"[a-zA-Z0-9_-]+", label):
                return {}
            folder = marker.parent / label
        files = list(folder.glob("entity-*-*.json"))
        if not files:
            return {}
        # The recorder assigns increasing numeric aliases to successive rounds.
        newest = max(files, key=lambda p: (int(p.stem.split("-")[1]), p.name))
        prefix = newest.stem.rsplit("-", 1)[0]
        if self.prefix != (folder, prefix):
            self.prefix = folder, prefix
            self.reset()
        for file in sorted(p for p in files if p.stem.rsplit("-", 1)[0] == prefix):
            if int(file.stem.rsplit("-", 1)[1]) <= self.last:
                continue
            try:
                a = json.loads(file.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                break
            self.floor.update(map(tuple, a.get("cells") or []))
            self.walls.update(map(tuple, a.get("walls") or []))
            self.exits.update(map(tuple, a.get("evacuationCells") or []))
            for move in a["moves"]:
                if move.get("reason") == "trap":
                    self.traps.add(tuple(move["position"]))
            for mouse in a["mice"]:
                key = mouse["id"]
                mouse["num"] = self.numbers.setdefault(key, len(self.numbers) + 1)
                self.trails[key].append(mouse["position"])
                mouse["trail"] = list(self.trails[key])
            self.last = a["turnNo"]
            self.cache = dict(frame=a, round=self.round, stamp=file.stat().st_mtime)
        if not self.cache:
            return {}
        stats = {}
        log = folder.with_suffix(".log")
        if log.exists():
            with log.open("rb") as stream:
                stream.seek(max(0, log.stat().st_size - 10000))
                lines = stream.read().decode("utf-8", errors="replace").splitlines()
            for line in reversed(lines):
                if line.startswith(f"turn={self.last} "):
                    stats = dict(re.findall(r"(\w+)=(\d+)", line))
                    stats["result"] = line.split()[1]
                    stats["strategy"] = "patrol" if "strategy=patrol" in line else "collect"
                    break
        return dict(**self.cache, stats=stats, cells=list(self.floor), walls=list(self.walls),
                    exits=list(self.exits), hazards=list(self.traps))


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.headers.get("Host") not in {f"127.0.0.1:{self.server.server_port}",
                                           f"localhost:{self.server.server_port}"}:
            self.send_error(403)
            return
        path = urlsplit(self.path).path
        if path == "/":
            data = Path(__file__).with_name("dashboard.html").read_bytes()
            kind = "text/html"
        elif path == "/state":
            with self.server.lock:
                data = json.dumps(self.server.tracker.read(), separators=(",", ":")).encode()
            kind = "application/json"
        else:
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Type", kind + "; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "default-src 'self'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; frame-ancestors 'none'")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        try:
            self.wfile.write(data)
        except ConnectionError:
            pass

    def log_message(self, *args):
        pass


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--record", type=Path)
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--seconds", type=int, default=0)
    args = parser.parse_args()
    with ThreadingHTTPServer(("127.0.0.1", args.port), Handler) as server:
        server.tracker = Tracker(args.record)
        server.lock = Lock()
        server.timeout = 1
        end = time.time() + args.seconds
        print(f"http://127.0.0.1:{server.server_port}/", flush=True)
        while not args.seconds or time.time() < end:
            server.handle_request()


if __name__ == "__main__":
    main()
