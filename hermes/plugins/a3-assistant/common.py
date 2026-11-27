"""Shared helpers for the a3-assistant plugin: settings, state directory, audit log."""
import json
import os
import threading
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

LOCAL_TZ = ZoneInfo(os.environ.get("A3_TIMEZONE", "America/Los_Angeles"))
_lock = threading.Lock()


def env(name, default=None):
    value = os.environ.get(name, default)
    return value.strip() if isinstance(value, str) else value


def state_dir():
    """Where drafts and the email audit log live. Defaults to <HERMES_HOME>/a3."""
    base = env("A3_STATE_DIR") or os.path.join(env("HERMES_HOME") or os.path.expanduser("~/.hermes"), "a3")
    Path(base).mkdir(parents=True, exist_ok=True, mode=0o700)
    return base


def audit(event, **fields):
    """Append one JSON line to a3/email_audit.jsonl and print it (container stdout -> Cloud Logging).

    Never pass secrets or message bodies here; recipients and subjects are synthetic test data.
    """
    record = {"ts": datetime.now(timezone.utc).isoformat(timespec="seconds"), "component": "a3-email",
              "event": event, **fields}
    line = json.dumps(record, ensure_ascii=False)
    with _lock:
        with open(os.path.join(state_dir(), "email_audit.jsonl"), "a", encoding="utf-8") as f:
            f.write(line + "\n")
    print(line, flush=True)
    return record


def ok(**data):
    return json.dumps({"success": True, **data}, ensure_ascii=False)


def fail(message, **data):
    return json.dumps({"success": False, "error": message, **data}, ensure_ascii=False)
