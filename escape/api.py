"""Networking and request budget. Only the two official HTTPS hosts are allowed."""

import time
from collections import deque
from dataclasses import dataclass

import httpx

TEST = "https://games-test.datsteam.dev"
FINAL = "https://games.datsteam.dev"


class AccessDenied(Exception):
    pass


class RateLimit(Exception):
    pass


@dataclass
class Reply:
    status: int
    data: object
    network_error: str | None = None

    def outcome(self):
        if self.status == 200 and isinstance(self.data, dict):
            errors = self.data.get("errors")
            if errors == []:
                return "accepted"
            if isinstance(errors, list):
                if any("already submitted" in str(e).lower() for e in errors):
                    return "duplicate"
                return "rejected"
        if self.status == 400:
            return "rejected"
        return "unknown"


class Client:
    def __init__(self, token, *, final=False, transport=None,
                 clock=time.monotonic, sleep=time.sleep):
        self.clock, self.sleep = clock, sleep
        self.completed = deque(maxlen=3)
        self.http = httpx.Client(
            base_url=FINAL if final else TEST,
            headers={"X-Auth-Token": token},
            timeout=httpx.Timeout(2.5, connect=4.0),
            follow_redirects=False, trust_env=False, transport=transport,
        )

    def request(self, path, body=None, deadline=None):
        if path not in ("arena", "move", "logs", "rounds"):
            raise ValueError("Invalid game endpoint")
        # A rolling window covers GET, POST, diagnostics and failed attempts.
        while True:
            now = self.clock()
            ready = self.completed[0] + 1.04 if len(self.completed) == 3 else now
            if deadline is not None and max(now, ready) >= deadline:
                return Reply(0, None)
            if ready <= now:
                break
            self.sleep(ready - now)
        try:
            if body is None:
                response = self.http.get("/api/" + path)
            else:
                response = self.http.post("/api/" + path, json=body)
        except httpx.HTTPError as error:
            # The exception text can carry private request details.
            return Reply(-1, None, type(error).__name__)
        finally:
            # Requests are synchronous. Counting from completion keeps a
            # margin when a slow request is followed by faster ones.
            self.completed.append(self.clock())
        if response.status_code in (401, 403):
            raise AccessDenied()
        if response.status_code == 429:
            raise RateLimit()
        try:
            data = response.json()
        except ValueError:
            data = None
        return Reply(response.status_code, data)

    def close(self):
        self.http.close()
