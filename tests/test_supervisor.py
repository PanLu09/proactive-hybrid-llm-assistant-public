"""container/supervisor.py: snapshots and restore, health classification, self-repair, planned restarts."""
import io
import json
import os
import sqlite3
import sys
import tarfile
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

HW3 = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
os.environ.setdefault("A3_APP_DIR", HW3)  # supervisor imports the router's providers.py from here
sys.path.insert(0, os.path.join(HW3, "container"))
import supervisor as sv  # noqa: E402

LA = ZoneInfo("America/Los_Angeles")


def write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)


@pytest.fixture
def agent_home(tmp_path):
    home, router = tmp_path / "home", tmp_path / "router"
    db = sqlite3.connect(home.mkdir() or home / "state.db")
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("CREATE TABLE messages (content TEXT)")
    db.execute("INSERT INTO messages VALUES ('remember Project Cardinal')")
    db.commit()  # left open, like Hermes: the backup must still be consistent
    write(home / "memories" / "MEMORY.md", "Capstone project is called Project Cardinal.")
    write(home / "memories" / "MEMORY.md.lock", "")
    write(home / "cron" / "jobs.json", json.dumps({"jobs": [{"name": "a3-morning-briefing"}]}))
    write(home / "cron" / "output" / "job1" / "2026-11-13_07-30-23.md", "briefing")
    write(home / "a3" / "email_audit.jsonl", '{"event": "sent"}\n')
    write(home / "logs" / "agent.log", "delivered to telegram\n")
    write(home / "telegram_update_receipts_42.json", "{}")
    write(home / "config.yaml", "from the image")
    write(home / "SOUL.md", "from the image")
    write(router / "routing.jsonl", '{"route": "local"}\n')
    yield home, router, db
    db.close()


def test_snapshot_round_trip_keeps_state_and_leaves_out_image_files(agent_home, tmp_path):
    home, router, _ = agent_home
    bucket = tmp_path / "bucket"
    name, size = sv.take_snapshot(str(home), str(router), str(bucket), now=datetime(2026, 11, 13, 20, 0, tzinfo=timezone.utc))
    assert name == "hermes-state-20261113T200000Z.tar.gz" and size > 0
    new_home, new_router = tmp_path / "new_home", tmp_path / "new_router"
    restored, count = sv.restore_latest(str(bucket), str(new_home), str(new_router))
    assert restored == name and count >= 7
    db = sqlite3.connect(new_home / "state.db")
    assert db.execute("SELECT content FROM messages").fetchall() == [("remember Project Cardinal",)]
    db.close()
    assert (new_home / "memories" / "MEMORY.md").read_text() == "Capstone project is called Project Cardinal."
    assert (new_home / "cron" / "output" / "job1" / "2026-11-13_07-30-23.md").exists()
    assert (new_home / "telegram_update_receipts_42.json").exists()       # no replay of old Telegram updates
    assert (new_router / "routing.jsonl").read_text() == '{"route": "local"}\n'
    assert not (new_home / "memories" / "MEMORY.md.lock").exists()        # lock files are not state
    assert not (new_home / "config.yaml").exists() and not (new_home / "SOUL.md").exists()
    assert oct((new_home / "a3" / "email_audit.jsonl").stat().st_mode & 0o777) == "0o600"


def test_only_the_newest_ten_snapshots_are_kept_and_partials_are_ignored(agent_home, tmp_path):
    home, router, _ = agent_home
    bucket = tmp_path / "bucket"
    start = datetime(2026, 11, 13, 20, 0, tzinfo=timezone.utc)
    for i in range(12):
        sv.take_snapshot(str(home), str(router), str(bucket), now=start + timedelta(minutes=15 * i))
    snaps = sorted(os.listdir(bucket / "snapshots"))
    assert len(snaps) == 10 and snaps[0] == "hermes-state-20261113T203000Z.tar.gz"
    (bucket / "snapshots" / "hermes-state-20261114T000000Z.tar.gz.partial").write_bytes(b"cut off")
    assert sv.restore_latest(str(bucket), str(tmp_path / "h"), str(tmp_path / "r"))[0] == snaps[-1]


def test_restore_refuses_paths_outside_the_two_roots(tmp_path):
    snapdir = tmp_path / "bucket" / "snapshots"
    snapdir.mkdir(parents=True)
    with tarfile.open(snapdir / "hermes-state-20261113T200000Z.tar.gz", "w:gz") as tar:
        for name in ("hermes/../escape.txt", "/etc/evil", "other/file", "hermes/memories/MEMORY.md"):
            data = b"x"
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
        link = tarfile.TarInfo("hermes/link")
        link.type, link.linkname = tarfile.SYMTYPE, "/etc/passwd"
        tar.addfile(link)
    home = tmp_path / "home"
    _, count = sv.restore_latest(str(tmp_path / "bucket"), str(home), str(tmp_path / "router"))
    assert count == 1 and (home / "memories" / "MEMORY.md").exists()
    assert not (tmp_path / "escape.txt").exists() and not (home / "link").exists()


def test_no_snapshot_yet_is_a_fresh_start(tmp_path):
    assert sv.restore_latest(str(tmp_path / "empty"), str(tmp_path / "h"), str(tmp_path / "r")) == (None, 0)


# ---- health and self-repair ---------------------------------------------------------------------
TAGS = json.dumps({"models": [{"name": "gemma4-a3:e2b", "model": "gemma4-a3:e2b"}]}).encode()


def test_tags_classification():
    assert sv.classify_tags(200, TAGS, "gemma4-a3:e2b") == ("ok", None)
    assert sv.classify_tags(200, TAGS, "gemma4:e4b")[0] == "model_missing"
    assert sv.classify_tags(502, b"bad gateway", "gemma4-a3:e2b") == ("http_error", "HTTP 502")
    assert sv.classify_tags(200, b"<html>", "gemma4-a3:e2b")[0] == "http_error"


def test_laptop_online_from_tailscale_status():
    status = {"Peer": {"k1": {"HostName": "phone", "DNSName": "phone.tail0000.ts.net.", "Online": True},
                       "k2": {"HostName": "MacBook", "DNSName": "a3-laptop.tail0000.ts.net.", "Online": False}}}
    assert sv.laptop_online(status, "a3-laptop.tail0000.ts.net") is False
    status["Peer"]["k2"]["Online"] = True
    assert sv.laptop_online(status, "a3-laptop.tail0000.ts.net") is True
    assert sv.laptop_online(status, "other.tail0000.ts.net") is None
    assert sv.laptop_online({}, "a3-laptop") is None


def test_repair_needs_three_transport_failures_then_tailscale_then_container():
    now = 1_794_600_000                                       # a real time; 0 = never restarted
    h = sv.Healer(min_hours=3, needed=3, last_container_restart=0)
    assert [h.observe("transport", True, now) for _ in range(3)] == ["wait", "wait", "restart_tailscale"]
    h.tailscale_repair_result(False)
    assert h.observe("transport", True, now + 300) == "restart_container"


def test_tailscale_repair_that_works_starts_over():
    h = sv.Healer(needed=3)
    for _ in range(3):
        h.observe("transport", None, 100)
    h.tailscale_repair_result(True)
    assert h.observe("transport", None, 200) == "wait"


def test_container_restart_respects_the_cooldown():
    now = 10 * 3600
    h = sv.Healer(min_hours=3, needed=1, last_container_restart=now - 3600)   # restarted an hour ago
    assert h.observe("transport", True, now) == "restart_tailscale"
    h.tailscale_repair_result(False)
    assert h.observe("transport", True, now) == "cooldown"


@pytest.mark.parametrize("kind", ["http_error", "model_missing", "ok"])
def test_application_errors_never_touch_networking(kind):
    h = sv.Healer(needed=1)
    assert h.observe(kind, True, 100) == "none" and h.fails == 0


def test_laptop_known_offline_never_touches_networking():
    h = sv.Healer(needed=1)
    assert h.observe("transport", False, 100) == "laptop_offline"
    assert h.observe("transport", False, 200) == "laptop_offline" and h.fails == 0


def test_a_huge_cooldown_switches_off_container_restarts_but_keeps_the_tailscale_restart():
    """While graders test, A3_SELF_HEAL_MIN_HOURS=10000000 keeps self-repair from restarting the container.
    The cooldown counts from the last container restart, which is 0 (1970) when there has been none,
    so 100000 hours (about 11 years) would not be enough."""
    now = 1_794_816_356  # 2026-11-16
    for hours, last_step in ((100_000, "restart_container"), (10_000_000, "cooldown")):
        h = sv.Healer(min_hours=hours, last_container_restart=0.0)
        steps = [h.observe("transport", True, now) for _ in range(3)]
        h.tailscale_repair_result(False)
        assert steps + [h.observe("transport", True, now)] == ["wait", "wait", "restart_tailscale", last_step]


# ---- planned restarts -----------------------------------------------------------------------
def at(day, hh, mm):
    return datetime(2026, 11, day, hh, mm, tzinfo=LA)


@pytest.mark.parametrize("now, started, expected", [
    (at(13, 7, 30), at(13, 6, 0), at(13, 7, 45)),      # next slot, away from the 07:30 briefing
    (at(13, 7, 20), at(13, 7, 20), at(13, 10, 45)),    # 07:45 would be only 25 minutes after start
    (at(13, 23, 0), at(13, 22, 50), at(14, 1, 45)),    # past the last slot of the day
    (at(13, 21, 0), at(13, 19, 50), at(13, 22, 45)),   # the 21:00 recap is never cut off
])
def test_next_planned_restart(now, started, expected):
    assert sv.next_planned_restart(now, started) == expected


def test_slots_are_three_hours_apart_and_clear_of_the_scheduled_jobs():
    minutes = [h * 60 + m for h, m in sv.RESTART_SLOTS]
    assert all(b - a == 180 for a, b in zip(minutes, minutes[1:]))
    for job in (7 * 60 + 30, 21 * 60):                 # briefing 07:30, recap 21:00
        assert all(abs(job - m) >= 15 for m in minutes)


@pytest.mark.parametrize("value,enabled", [(None, True), ("on", True), ("off", False), ("OFF ", False),
                                           ("0", False), ("false", False), ("no", False), ("yes", True)])
def test_planned_restarts_can_be_switched_off(value, enabled):
    env = {} if value is None else {"A3_PLANNED_RESTARTS": value}
    assert sv.planned_restarts_enabled(env) is enabled


# ---- web chat child process ------------------------------------------------------------------
class FakeProc:
    def __init__(self, code=None):
        self.code, self.returncode, self.terminated = code, code, False

    def poll(self):
        return self.code

    def terminate(self):
        self.terminated = True


def test_a_dead_web_chat_is_restarted_like_the_other_children(monkeypatch):
    sup = sv.Supervisor.__new__(sv.Supervisor)
    sup.child_restarts, sup.stopping = [], False
    sup.router, sup.gateway, sup.web_ui = FakeProc(), FakeProc(), FakeProc(code=1)
    started = []
    monkeypatch.setattr(sup, "start_web_ui", lambda: started.append("web_ui"), raising=False)
    monkeypatch.setattr(sv, "log", lambda *a, **k: None)
    sup.check_children()
    assert started == ["web_ui"]


def test_web_chat_listens_on_port_and_points_at_the_internal_api_server(monkeypatch):
    seen = {}
    monkeypatch.setattr(sv.subprocess, "Popen", lambda cmd, env=None: seen.update(cmd=cmd, env=env) or FakeProc())
    monkeypatch.setenv("API_SERVER_PORT", "8081")
    monkeypatch.delenv("PORT", raising=False)
    sup = sv.Supervisor.__new__(sv.Supervisor)
    sup.start_web_ui()
    assert seen["cmd"][-1].endswith(os.path.join("container", "web_ui.py"))
    assert seen["env"]["PORT"] == "8080" and seen["env"]["HERMES_PORT"] == "8081"


# ---- isolation report ---------------------------------------------------------------------------
def test_isolation_report_reads_user_and_capabilities(tmp_path):
    status = tmp_path / "status"
    status.write_text("Name:\tpython3\nUid:\t1000\t1000\t1000\t1000\nGid:\t1000\t1000\t1000\t1000\n"
                      "CapPrm:\t0000000000000000\nCapEff:\t0000000000000000\nCapBnd:\t00000000a80425fb\n"
                      "NoNewPrivs:\t1\nSeccomp:\t2\n")
    mounts = tmp_path / "mounts"
    mounts.write_text(f"gcsfuse {sv.BUCKET} fuse.gcsfuse rw,nosuid,nodev,user_id=1000 0 0\n")
    report = sv.isolation_report(str(status), str(mounts))
    assert report["cap_eff"] == "0000000000000000" and report["no_new_privs"] == "1"
    assert report["bucket_mount"] == {"fstype": "fuse.gcsfuse", "options": "rw,nosuid,nodev,user_id=1000"}
    assert "NVIDIA_API_KEY" not in json.dumps({k: v for k, v in report.items() if k != "secrets_present"})
