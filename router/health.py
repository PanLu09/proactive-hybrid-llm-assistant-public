"""Local-model availability, cloud cooldown and the rate-limit simulation flag (HW3 router)."""
import json
import os
import threading
import time


class LocalHealth:
    """Is Ollama reachable and serving the configured model? Cached so each request stays cheap.

    Design: GET /api/tags with a 3-second timeout, cached for 30 seconds, and the configured
    model must be in the list. A failed inference request marks the model down at once.
    """

    def __init__(self, endpoint, model, timeout=3.0, ttl=30.0, clock=time.monotonic):
        self.endpoint, self.model, self.timeout, self.ttl, self.clock = endpoint, model, timeout, ttl, clock
        self.lock = threading.Lock()
        self.checked_at = None
        self.ok = False
        self.detail = "not checked yet"

    def available(self):
        with self.lock:
            if self.checked_at is None or self.clock() - self.checked_at >= self.ttl:
                self.ok, self.detail = self._probe()
                self.checked_at = self.clock()
            return self.ok

    def mark_down(self, detail):
        with self.lock:
            self.ok, self.detail, self.checked_at = False, detail, self.clock()

    def _probe(self):
        conn = None
        try:
            conn = self.endpoint.connect(timeout=self.timeout)
            conn.request("GET", self.endpoint.prefix + "/api/tags")
            resp = conn.getresponse()
            data = resp.read()
            if resp.status != 200:
                return False, f"/api/tags returned HTTP {resp.status}"
            models = json.loads(data).get("models", [])
            names = {m.get("name") for m in models} | {m.get("model") for m in models}
            wanted = {self.model, self.model + ":latest"} if ":" not in self.model else {self.model}
            if names & wanted:
                return True, "model listed"
            return False, f"model {self.model} not in /api/tags"
        except Exception as e:  # unreachable, timeout, SOCKS failure, bad JSON
            return False, f"{type(e).__name__}: {e}"[:200]
        finally:
            if conn:
                conn.close()


class CloudCooldown:
    """After a real 429 or 5xx from NIM, prefer local for a while instead of retrying at once
    (Setup Rec §2.2: do not retry a failing model without a cooldown or fallback)."""

    def __init__(self, seconds=60.0, max_seconds=600.0, clock=time.monotonic):
        self.seconds, self.max_seconds, self.clock = seconds, max_seconds, clock
        self.until = 0.0
        self.lock = threading.Lock()

    def active(self):
        return self.clock() < self.until

    def remaining(self):
        return max(0.0, self.until - self.clock())

    def trip(self, retry_after=None):
        wait = self.seconds
        if retry_after:
            try:
                wait = min(max(float(retry_after), 1.0), self.max_seconds)
            except ValueError:
                pass
        with self.lock:
            self.until = max(self.until, self.clock() + wait)
        return wait


def simulated_limit(flag_path):
    """The rate-limit simulation is on while the flag file exists (scripts/simulate_ratelimit.sh)."""
    return bool(flag_path) and os.path.exists(flag_path)
