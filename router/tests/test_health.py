"""Local availability cache, cloud cooldown and the simulation flag (health.py)."""
from conftest import FakeUpstream, LOCAL_MODEL
from health import CloudCooldown, LocalHealth, simulated_limit
from providers import Endpoint


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def test_available_when_model_listed_and_cached_for_ttl():
    up = FakeUpstream(models=[LOCAL_MODEL])
    clock = Clock()
    h = LocalHealth(Endpoint(up.url), LOCAL_MODEL, ttl=30, clock=clock)
    assert h.available()
    up.models = []                  # model disappears...
    clock.t += 29
    assert h.available()            # ...but the cached answer holds for 30 s
    clock.t += 1
    assert not h.available() and "not in /api/tags" in h.detail
    assert sum(1 for r in up.requests if r[0] == "/api/tags") == 2
    up.close()


def test_unreachable_is_unavailable():
    h = LocalHealth(Endpoint("http://127.0.0.1:9"), LOCAL_MODEL, timeout=1)
    assert not h.available() and h.detail


def test_mark_down_takes_effect_immediately():
    up = FakeUpstream(models=[LOCAL_MODEL])
    h = LocalHealth(Endpoint(up.url), LOCAL_MODEL, clock=Clock())
    assert h.available()
    h.mark_down("connection reset")
    assert not h.available() and h.detail == "connection reset"
    up.close()


def test_cooldown_default_retry_after_and_cap():
    clock = Clock()
    c = CloudCooldown(seconds=60, max_seconds=600, clock=clock)
    assert not c.active()
    assert c.trip() == 60 and c.active()
    clock.t += 61
    assert not c.active()
    assert c.trip("5") == 5.0
    assert c.trip("99999") == 600
    assert c.trip("soon") == 60  # unparseable Retry-After falls back to the default


def test_simulation_flag(tmp_path):
    flag = tmp_path / "simulate_ratelimit"
    assert not simulated_limit(str(flag))
    flag.write_text("on")
    assert simulated_limit(str(flag))
    assert not simulated_limit("")
