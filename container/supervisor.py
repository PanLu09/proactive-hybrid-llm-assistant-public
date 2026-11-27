"""Container entrypoint of the CSCI 599 HW3 assistant (runs under tini as the non-root agent user).

Start order (Deploy Ref 4.2):
  1. tailscaled in userspace mode: SOCKS5 on 127.0.0.1:1055, state in memory, private socket
  2. wait until the daemon answers, then `tailscale up` with the ephemeral, reusable auth key
  3. isolation report (one JSON log line: user, capabilities, writable paths, mounts)
  4. restore the newest state snapshot from the bucket mount, then install the image's Hermes files
  5. create the cron jobs only if one is missing (recreating them would forget announced meetings)
  6. routing proxy, then the grader web chat (web_ui.py on $PORT, 8080), then the Hermes gateway
     (Telegram, and the API server on 127.0.0.1:8081 behind the web chat)
Then a loop: state snapshot every 15 minutes; health check of the laptop's Ollama through the
SOCKS path every 5 minutes, a real inference every hour; bounded self-repair; a planned clean
restart every three hours (A3_PLANNED_RESTARTS=off turns it off, e.g. while graders test).
SIGTERM: stop the gateway, take a final snapshot, stop the rest.

State stays on the container's local disk: SQLite and Hermes' locked memory files are unsafe on a
Cloud Storage FUSE mount (Deploy Ref 7.3), so the bucket only receives new snapshot files.
Every event is one JSON line on stdout (Cloud Logging). Secrets are never logged.
"""
import glob
import json
import os
import pwd
import shutil
import signal
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import PurePosixPath
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

APP = os.environ.get("A3_APP_DIR", "/app")
sys.path.insert(0, os.path.join(APP, "router"))
from providers import Endpoint  # noqa: E402  (the router's stdlib HTTP client with SOCKS5 support)

HOME = os.environ.get("HERMES_HOME", os.path.expanduser("~/.hermes"))
BUCKET = os.environ.get("A3_BUCKET_DIR", "/mnt/agent-state")
ROUTER_LOG_DIR = os.environ.get("ROUTER_LOG_DIR", os.path.expanduser("~/router"))
TS_DIR = os.path.expanduser("~/.tailscale")
TS_SOCKET = os.path.join(TS_DIR, "tailscaled.sock")
SOCKS = "127.0.0.1:1055"
TZ = ZoneInfo(os.environ.get("A3_TIMEZONE", "America/Los_Angeles"))

SNAPSHOT_EVERY = 15 * 60
HEALTH_EVERY = 5 * 60
INFERENCE_EVERY = 60 * 60
KEEP_SNAPSHOTS = 10
FAILS_BEFORE_REPAIR = 3
SELF_HEAL_MIN_HOURS = float(os.environ.get("A3_SELF_HEAL_MIN_HOURS", "3"))
# Planned restarts every three hours at :45, away from the 07:30 briefing and the 21:00 recap.
RESTART_SLOTS = [(h, 45) for h in (1, 4, 7, 10, 13, 16, 19, 22)]
MIN_UPTIME = timedelta(minutes=30)
PLANNED_EXIT_CODE = int(os.environ.get("A3_PLANNED_RESTART_EXIT_CODE", "0"))


def planned_restarts_enabled(env=os.environ):
    """The three-hourly restart keeps the laptop path fresh during the 48-hour run. While graders test
    (Assignment3_local_Gemma.pdf Part 5: "No restarts or redeploys during the grading window") it is
    switched off with A3_PLANNED_RESTARTS=off; self-repair stays on."""
    return env.get("A3_PLANNED_RESTARTS", "on").strip().lower() not in ("off", "0", "false", "no")
CRON_JOBS = {"a3-morning-briefing", "a3-evening-recap", "a3-meeting-reminder"}
SECRET_NAMES = ["NVIDIA_API_KEY", "TELEGRAM_BOT_TOKEN", "TAVILY_API_KEY", "GMAIL_APP_PASSWORD",
                "CALENDAR_ICS_URL", "TAILSCALE_AUTHKEY", "API_SERVER_KEY"]

# What a snapshot holds, relative to HERMES_HOME. Configuration, SOUL, plugins, skills and scripts
# come from the image and are installed at every start.
SQLITE_FILES = ["state.db", "shared-state.db", "cron/executions.db"]
COPY_PATTERNS = ["memories", "cron/jobs.json", "cron/output", "a3", "logs", "sessions", "pending_messages",
                 "channel_directory.json", "telegram_update_receipts_*.json"]
SKIP_SUFFIXES = (".lock", "-wal", "-shm", ".tmp", ".partial")


def log(event, severity="INFO", **fields):
    record = {"ts": datetime.now(timezone.utc).isoformat(timespec="seconds"), "severity": severity,
              "component": "hw3-supervisor", "event": event, **fields}
    print(json.dumps(record, ensure_ascii=False), flush=True)


# ---- snapshots ------------------------------------------------------------------------------
def _skip(info):
    return None if info.name.endswith(SKIP_SUFFIXES) else info


def make_snapshot(home, router_log_dir, out_path):
    """Write a tar.gz of the agent's state. SQLite files are copied with the online backup API,
    which gives a consistent copy while Hermes keeps writing."""
    with tempfile.TemporaryDirectory() as tmp, tarfile.open(out_path, "w:gz") as tar:
        for rel in SQLITE_FILES:
            src = os.path.join(home, rel)
            if not os.path.exists(src):
                continue
            copy = os.path.join(tmp, rel.replace("/", "__"))
            source, dest = sqlite3.connect(src), sqlite3.connect(copy)
            try:
                source.backup(dest)
            finally:
                source.close()
                dest.close()
            tar.add(copy, arcname=f"hermes/{rel}")
        for pattern in COPY_PATTERNS:
            for src in sorted(glob.glob(os.path.join(home, pattern))):
                tar.add(src, arcname="hermes/" + os.path.relpath(src, home), filter=_skip)
        routing = os.path.join(router_log_dir, "routing.jsonl")
        if os.path.exists(routing):
            tar.add(routing, arcname="router/routing.jsonl")


def take_snapshot(home, router_log_dir, bucket, now=None, keep=KEEP_SNAPSHOTS):
    """Write a new, timestamped snapshot object into the bucket mount and keep the newest `keep`.
    Each snapshot is a new file: nothing is appended or rewritten in place on the FUSE mount."""
    now = now or datetime.now(timezone.utc)
    snapdir = os.path.join(bucket, "snapshots")
    os.makedirs(snapdir, exist_ok=True)
    name = f"hermes-state-{now:%Y%m%dT%H%M%SZ}.tar.gz"
    fd, local = tempfile.mkstemp(suffix=".tar.gz")
    os.close(fd)
    try:
        make_snapshot(home, router_log_dir, local)
        partial = os.path.join(snapdir, name + ".partial")
        shutil.copyfile(local, partial)
        os.replace(partial, os.path.join(snapdir, name))
        size = os.path.getsize(local)
    finally:
        os.remove(local)
    snaps = sorted(glob.glob(os.path.join(snapdir, "hermes-state-*.tar.gz")))
    for old in snaps[:-keep]:
        os.remove(old)
    return name, size


def restore_latest(bucket, home, router_log_dir):
    """Unpack the newest complete snapshot. Only plain files and directories under the two known
    roots are extracted; absolute paths and `..` are refused."""
    snaps = sorted(glob.glob(os.path.join(bucket, "snapshots", "hermes-state-*.tar.gz")))
    if not snaps:
        return None, 0
    roots = {"hermes": home, "router": router_log_dir}
    count = 0
    with tarfile.open(snaps[-1]) as tar:
        for member in tar.getmembers():
            root, _, rel = member.name.partition("/")
            path = PurePosixPath(rel)
            if root not in roots or not rel or path.is_absolute() or ".." in path.parts:
                continue
            target = os.path.join(roots[root], *path.parts)
            if member.isdir():
                os.makedirs(target, mode=0o700, exist_ok=True)
            elif member.isfile():
                os.makedirs(os.path.dirname(target), mode=0o700, exist_ok=True)
                with tar.extractfile(member) as src, open(target, "wb") as dst:
                    shutil.copyfileobj(src, dst)
                os.chmod(target, 0o600)
                count += 1
    return os.path.basename(snaps[-1]), count


# ---- health of the laptop path --------------------------------------------------------------
def classify_tags(status, body, model):
    """Kind of answer from /api/tags: ok, http_error, or model_missing. Transport errors never get here."""
    if status != 200:
        return "http_error", f"HTTP {status}"
    try:
        models = json.loads(body).get("models", [])
    except (ValueError, AttributeError):
        return "http_error", "response is not the Ollama model list"
    names = {m.get("name") for m in models} | {m.get("model") for m in models}
    return ("ok", None) if model in names else ("model_missing", f"{model} not in /api/tags")


def probe_tags(base, socks, model, timeout=10):
    ep = Endpoint(base, socks=socks, timeout=timeout)
    t0 = time.time()
    try:
        conn = ep.connect()
        try:
            conn.request("GET", ep.prefix + "/api/tags")
            resp = conn.getresponse()
            status, body = resp.status, resp.read()
        finally:
            conn.close()
    except Exception as e:  # SOCKS refusal, timeout, connection reset: the path itself failed
        return "transport", f"{type(e).__name__}: {e}"[:200], int((time.time() - t0) * 1000)
    kind, detail = classify_tags(status, body, model)
    return kind, detail, int((time.time() - t0) * 1000)


def probe_inference(base, socks, model, timeout=120):
    """One short completion on the laptop, the check that matters most (Setup Rec 2.6)."""
    ep = Endpoint(base, socks=socks, timeout=timeout)
    payload = json.dumps({"model": model, "stream": False, "max_tokens": 8, "reasoning_effort": "none",
                          "messages": [{"role": "user", "content": "Reply with the single word OK."}]})
    t0 = time.time()
    try:
        conn = ep.connect()
        try:
            conn.request("POST", ep.prefix + "/v1/chat/completions", body=payload,
                         headers={"Content-Type": "application/json"})
            resp = conn.getresponse()
            status, body = resp.status, resp.read()
        finally:
            conn.close()
    except Exception as e:
        return "transport", f"{type(e).__name__}: {e}"[:200], int((time.time() - t0) * 1000)
    ms = int((time.time() - t0) * 1000)
    if status != 200:
        return "http_error", f"HTTP {status}", ms
    try:
        text = json.loads(body)["choices"][0]["message"].get("content") or ""
    except (ValueError, KeyError, IndexError):
        return "http_error", "unexpected completion format", ms
    return ("ok", None, ms) if text.strip() else ("http_error", "empty completion", ms)


def laptop_online(status_json, laptop_host):
    """True/False from `tailscale status --json` for the laptop peer, None if it is not listed."""
    short = (laptop_host or "").split(".")[0].lower()
    for peer in (status_json.get("Peer") or {}).values():
        names = {(peer.get("HostName") or "").lower(), (peer.get("DNSName") or "").split(".")[0].lower()}
        if short and short in names:
            return bool(peer.get("Online"))
    return None


class Healer:
    """Bounded self-repair (Setup Rec 2.7). Only repeated transport failures count; an HTTP error, a
    missing model or a laptop that Tailscale reports offline never touches networking. First repair:
    restart tailscaled only. If the path still fails: restart the container, at most once per
    `min_hours` (the last restart time is kept on the bucket so it survives the restart)."""

    def __init__(self, min_hours=SELF_HEAL_MIN_HOURS, needed=FAILS_BEFORE_REPAIR, last_container_restart=0.0):
        self.min_seconds, self.needed = min_hours * 3600, needed
        self.last_container_restart = last_container_restart
        self.fails = 0
        self.tailscale_restarted = False

    def observe(self, kind, online, now):
        if kind != "transport":
            self.fails, self.tailscale_restarted = 0, False
            return "none"
        if online is False:
            self.fails = 0
            return "laptop_offline"
        self.fails += 1
        if self.fails < self.needed:
            return "wait"
        if not self.tailscale_restarted:
            return "restart_tailscale"
        if now - self.last_container_restart >= self.min_seconds:
            return "restart_container"
        return "cooldown"

    def tailscale_repair_result(self, ok):
        if ok:
            self.fails, self.tailscale_restarted = 0, False
        else:
            self.tailscale_restarted = True


def next_planned_restart(now, started, slots=RESTART_SLOTS, min_uptime=MIN_UPTIME):
    """The first restart slot after `now` that also leaves `min_uptime` after the container start.
    `now` and `started` are aware datetimes in the scheduler time zone."""
    day = now.date()
    for offset in range(3):
        for hour, minute in slots:
            at = datetime.combine(day + timedelta(days=offset), datetime.min.time(), tzinfo=now.tzinfo).replace(
                hour=hour, minute=minute)
            if at > now and at - started >= min_uptime:
                return at
    raise ValueError("no restart slot found")


# ---- isolation report (R7) ------------------------------------------------------------------
def isolation_report(proc_status="/proc/self/status", mounts="/proc/self/mounts"):
    fields = {}
    try:
        for line in open(proc_status, encoding="utf-8"):
            key, _, value = line.partition(":")
            if key in ("Uid", "Gid", "CapEff", "CapPrm", "CapBnd", "CapAmb", "NoNewPrivs", "Seccomp"):
                fields[key] = value.split()[0] if value.split() else ""
    except OSError as e:
        fields["error"] = str(e)
    bucket_mount = None
    try:
        for line in open(mounts, encoding="utf-8"):
            parts = line.split()
            if len(parts) >= 4 and parts[1] == BUCKET:
                bucket_mount = {"fstype": parts[2], "options": parts[3]}
    except OSError:
        pass
    uid = os.getuid()
    return {"user": pwd.getpwuid(uid).pw_name, "uid": uid, "gid": os.getgid(),
            "cap_eff": fields.get("CapEff"), "cap_prm": fields.get("CapPrm"), "cap_bnd": fields.get("CapBnd"),
            "no_new_privs": fields.get("NoNewPrivs"), "seccomp": fields.get("Seccomp"),
            "root_fs_writable": os.access("/", os.W_OK), "app_writable": os.access(APP, os.W_OK),
            "tun_device": os.path.exists("/dev/net/tun"), "bucket_mount": bucket_mount,
            "secrets_present": [n for n in SECRET_NAMES if os.environ.get(n)],
            "listening": {"router": "127.0.0.1:8088", "socks5": SOCKS,
                          "api_server": f"{os.environ.get('API_SERVER_HOST', '127.0.0.1')}:"
                                        f"{os.environ.get('API_SERVER_PORT', '8642')}"}}


# ---- processes ------------------------------------------------------------------------------
class Supervisor:
    def __init__(self):
        self.started = datetime.now(TZ)
        self.stopping = False
        self.tailscaled = self.router = self.gateway = self.web_ui = None
        self.child_restarts = []
        local = os.environ.get("ROUTER_LOCAL_BASE", "http://127.0.0.1:11434")
        self.local_base, self.local_host = local, urlsplit(local).hostname
        self.model = os.environ.get("ROUTER_LOCAL_MODEL", "gemma4-a3:e2b")
        self.socks = os.environ.get("ROUTER_SOCKS_PROXY") or None
        self.heal_file = os.path.join(BUCKET, "self_heal.json")
        try:
            last = json.load(open(self.heal_file, encoding="utf-8")).get("last_container_restart", 0)
        except (OSError, ValueError):
            last = 0
        self.healer = Healer(last_container_restart=last)

    # tailscale
    def ts(self, *args, timeout=30):
        return subprocess.run(["tailscale", f"--socket={TS_SOCKET}", *args], capture_output=True, text=True,
                              timeout=timeout)

    def start_tailscale(self):
        os.makedirs(TS_DIR, mode=0o700, exist_ok=True)
        logfile = open(os.path.join(TS_DIR, "tailscaled.log"), "w")  # chatty; kept off Cloud Logging
        self.tailscaled = subprocess.Popen(
            ["tailscaled", "--tun=userspace-networking", f"--socks5-server={SOCKS}", "--state=mem:",
             f"--socket={TS_SOCKET}"],
            stdout=logfile, stderr=subprocess.STDOUT)
        for _ in range(30):  # `status --json` answers before login; plain `status` does not
            if self.tailscaled.poll() is not None:
                log("tailscaled_exited", "ERROR", code=self.tailscaled.returncode)
                return False
            try:
                if self.ts("status", "--json", timeout=5).returncode == 0:
                    break
            except subprocess.TimeoutExpired:
                pass
            time.sleep(1)
        key = os.environ.get("TAILSCALE_AUTHKEY")
        if not key:
            log("tailscale_up", "ERROR", ok=False, error="TAILSCALE_AUTHKEY is not set; the local model is unreachable")
            return False
        up = self.ts("up", f"--authkey={key}", f"--hostname={os.environ.get('TAILSCALE_HOSTNAME', 'a3-agent')}",
                     timeout=60)
        ok = up.returncode == 0
        log("tailscale_up", "INFO" if ok else "ERROR", ok=ok,
            error=None if ok else (up.stderr or up.stdout).replace(key, "<key>")[:300])
        return ok

    def stop_tailscale(self):
        if self.tailscaled and self.tailscaled.poll() is None:
            self.tailscaled.terminate()
            try:
                self.tailscaled.wait(10)
            except subprocess.TimeoutExpired:
                self.tailscaled.kill()

    def laptop_status(self):
        try:
            out = self.ts("status", "--json", timeout=10)
            return laptop_online(json.loads(out.stdout), self.local_host) if out.returncode == 0 else None
        except (subprocess.TimeoutExpired, ValueError):
            return None

    # agent processes
    def start_router(self):
        self.router = subprocess.Popen([sys.executable, os.path.join(APP, "router", "app.py")])
        for _ in range(30):
            try:
                conn = Endpoint("http://127.0.0.1:8088", timeout=2).connect()
                conn.request("GET", "/v1/models")
                if conn.getresponse().status == 200:
                    return True
            except OSError:
                time.sleep(1)
        return False

    def start_web_ui(self):
        """The grader chat page (Assignment3_local_Gemma.pdf Part 1) on $PORT, in front of Hermes' API
        server, which listens on 127.0.0.1:$API_SERVER_PORT only (set in the Dockerfile)."""
        env = dict(os.environ, PORT=os.environ.get("PORT", "8080"),
                   HERMES_PORT=os.environ.get("API_SERVER_PORT", "8081"))
        self.web_ui = subprocess.Popen([sys.executable, os.path.join(APP, "container", "web_ui.py")], env=env)

    def start_gateway(self):
        self.gateway = subprocess.Popen(["hermes", "gateway", "run"])

    def ensure_cron_jobs(self):
        try:
            jobs = json.load(open(os.path.join(HOME, "cron", "jobs.json"), encoding="utf-8")).get("jobs", [])
        except (OSError, ValueError):
            jobs = []
        present = {j.get("name") for j in jobs}
        if CRON_JOBS <= present:
            log("cron_jobs", present=sorted(CRON_JOBS), created=False)
            return
        result = subprocess.run(["sh", os.path.join(APP, "scripts", "setup_cron_jobs.sh")], capture_output=True,
                                text=True, timeout=180)
        log("cron_jobs", "INFO" if result.returncode == 0 else "ERROR", created=True, missing=sorted(CRON_JOBS - present),
            ok=result.returncode == 0, error=None if result.returncode == 0 else result.stderr[-300:])

    def check_children(self):
        for name in ("router", "gateway", "web_ui"):
            proc = getattr(self, name)
            if proc is None or proc.poll() is None:
                continue
            now = time.time()
            self.child_restarts = [t for t in self.child_restarts if now - t < 3600] + [now]
            log("child_exited", "ERROR", child=name, code=proc.returncode, restarts_last_hour=len(self.child_restarts))
            if len(self.child_restarts) > 3:
                self.shutdown("too many child restarts", code=1)
            getattr(self, f"start_{name}")()

    # loop
    def snapshot(self, reason):
        try:
            name, size = take_snapshot(HOME, ROUTER_LOG_DIR, BUCKET)
            log("snapshot", reason=reason, object=name, bytes=size)
        except Exception as e:
            log("snapshot", "ERROR", reason=reason, error=f"{type(e).__name__}: {e}"[:300])

    def health(self, with_inference):
        if not self.socks:
            return  # local development without Tailscale: nothing to check
        kind, detail, ms = probe_tags(self.local_base, self.socks, self.model)
        online = self.laptop_status() if kind == "transport" else True
        record = {"check": "api_tags", "result": kind, "ms": ms, "laptop_online": online, "detail": detail}
        if kind == "ok" and with_inference:
            ikind, idetail, ims = probe_inference(self.local_base, self.socks, self.model)
            record.update(inference=ikind, inference_ms=ims, inference_detail=idetail)
        log("heartbeat", "INFO" if kind == "ok" else "WARNING", **record)
        action = self.healer.observe(kind, online, time.time())
        if action == "restart_tailscale":
            log("self_heal", "WARNING", action=action, consecutive_failures=self.healer.fails)
            self.stop_tailscale()
            self.start_tailscale()
            again, detail2, _ = probe_tags(self.local_base, self.socks, self.model)
            self.healer.tailscale_repair_result(again == "ok")
            log("self_heal", "INFO" if again == "ok" else "ERROR", action="verify_after_tailscale_restart",
                result=again, detail=detail2)
        elif action == "restart_container":
            with open(self.heal_file, "w", encoding="utf-8") as f:
                json.dump({"last_container_restart": time.time()}, f)
            log("self_heal", "ERROR", action=action, consecutive_failures=self.healer.fails)
            self.shutdown("self-heal: tailnet path still failing after a tailscaled restart", code=1)
        elif action in ("cooldown", "laptop_offline"):
            log("self_heal", "WARNING", action=action, min_hours=SELF_HEAL_MIN_HOURS)

    def shutdown(self, reason, code=0):
        if self.stopping:
            return
        self.stopping = True
        log("shutdown", reason=reason, exit_code=code)
        if self.gateway and self.gateway.poll() is None:
            self.gateway.terminate()  # Hermes drains and writes its state on SIGTERM
            try:
                self.gateway.wait(20)
            except subprocess.TimeoutExpired:
                self.gateway.kill()
        self.snapshot("shutdown")
        for proc in (self.router, self.web_ui):
            if proc and proc.poll() is None:
                proc.terminate()
        self.stop_tailscale()
        sys.exit(code)

    def run(self):
        signal.signal(signal.SIGTERM, lambda *_: self.shutdown("SIGTERM"))
        signal.signal(signal.SIGINT, lambda *_: self.shutdown("SIGINT"))
        log("start", image_tag=os.environ.get("A3_IMAGE_TAG"), hermes_home=HOME, bucket=BUCKET)
        ts_ok = self.start_tailscale() if self.socks else False
        log("isolation_report", **isolation_report())
        name, files = restore_latest(BUCKET, HOME, ROUTER_LOG_DIR)
        log("restore", snapshot=name, files=files)
        install = subprocess.run(["sh", os.path.join(APP, "scripts", "install_hermes_files.sh")],
                                 capture_output=True, text=True)
        log("install_hermes_files", ok=install.returncode == 0, output=(install.stdout + install.stderr)[-300:])
        self.ensure_cron_jobs()
        router_ok = self.start_router()
        self.start_web_ui()
        self.start_gateway()
        log("ready", tailscale=ts_ok, router=router_ok)
        next_snapshot = time.time() + SNAPSHOT_EVERY
        next_health, next_inference = time.time() + 30, time.time() + 60
        planned = next_planned_restart(datetime.now(TZ), self.started) if planned_restarts_enabled() else None
        if planned:
            log("planned_restart_scheduled", at=planned.isoformat())
        else:
            log("planned_restarts_off")
        while not self.stopping:
            time.sleep(1)
            self.check_children()
            now = time.time()
            if now >= next_health:
                due = now >= next_inference
                self.health(with_inference=due)
                next_health = now + HEALTH_EVERY
                if due:
                    next_inference = now + INFERENCE_EVERY
            if now >= next_snapshot:
                self.snapshot("periodic")
                next_snapshot = now + SNAPSHOT_EVERY
            if planned and datetime.now(TZ) >= planned:
                log("planned_restart", at=planned.isoformat(),
                    uptime_minutes=int((datetime.now(TZ) - self.started).total_seconds() // 60))
                self.shutdown("planned restart (every three hours)", code=PLANNED_EXIT_CODE)


if __name__ == "__main__":
    Supervisor().run()
