"""Pre-run script of the evening-recap cron job (`hermes cron create --script`).

Hermes puts this script's output into the job's prompt. It lists what the assistant did today
(America/Los_Angeles): messages handled, scheduled runs, tools used, and the email drafts and
sends from the plugin's audit log. Facts only; the model writes the recap. Recipients and
subjects are listed, never email bodies (the recap is routed to the cloud model).
"""
import json
import os
import sqlite3
from collections import Counter
from datetime import datetime, time, timedelta

from _a3_plugin import load_plugin

MAX_DRAFTS = 5


def day_bounds(day, tz):
    start = datetime.combine(day, time.min, tzinfo=tz)
    end = datetime.combine(day + timedelta(days=1), time.min, tzinfo=tz)
    return start.timestamp(), end.timestamp()


def conversation_stats(db_path, day, tz):
    """(user messages by source, scheduled runs by title, tool calls by name) from Hermes' state.db."""
    lo, hi = day_bounds(day, tz)
    db = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        messages = Counter(dict(db.execute(
            "SELECT s.source, COUNT(*) FROM messages m JOIN sessions s ON s.id = m.session_id "
            "WHERE m.role = 'user' AND s.source != 'cron' AND m.timestamp >= ? AND m.timestamp < ? "
            "GROUP BY s.source", (lo, hi))))
        runs = Counter(dict(db.execute(
            "SELECT COALESCE(NULLIF(title, ''), 'untitled'), COUNT(*) FROM sessions "
            "WHERE source = 'cron' AND started_at >= ? AND started_at < ? GROUP BY 1", (lo, hi))))
        tools = Counter(dict(db.execute(
            "SELECT tool_name, COUNT(*) FROM messages WHERE role = 'tool' AND tool_name IS NOT NULL "
            "AND timestamp >= ? AND timestamp < ? GROUP BY tool_name", (lo, hi))))
    finally:
        db.close()
    return messages, runs, tools


def email_stats(audit_path, drafts, day, tz):
    """Lines about today's email activity, and today's drafts that still wait for a decision."""
    events = []
    if os.path.exists(audit_path):
        with open(audit_path, encoding="utf-8") as f:
            for line in f:
                e = json.loads(line)
                ts = datetime.fromisoformat(e["ts"]).astimezone(tz)
                if ts.date() == day:
                    events.append(e)
    count = Counter(e["event"] for e in events)
    lines = [f"Email drafts created: {count['draft_created']}; approval requests: {count['send_requested']}; "
             f"sent after approval: {count['sent']}; discarded: {count['discarded']}; "
             f"send requests refused: {count['send_refused']}"]
    for e in events:
        d = drafts.get(e.get("draft_id"), {})
        who = d.get("to_name") or e.get("to") or "?"
        subject = e.get("subject") or d.get("subject") or ""  # refusals are audited without a subject
        if e["event"] == "sent":
            lines.append(f"Sent: to {who}, \"{subject}\" (approved by Morgan via {e.get('approved_by')})")
        elif e["event"] == "send_refused":
            lines.append(f"Refused: to {who}, \"{subject}\" ({e.get('reason')})")
    waiting = []
    for draft_id, d in drafts.items():
        created = datetime.fromtimestamp(d.get("created", 0), tz)
        if d.get("status") in ("draft", "pending") and created.date() == day:
            waiting.append((created, f"{d.get('to_name') or d.get('to_address')}: \"{d.get('subject')}\" "
                                     f"(draft {draft_id}, saved {created:%H:%M})"))
    waiting.sort()
    return lines, [w for _, w in waiting]


def summary(day, tz, db_path, audit_path, drafts):
    messages, runs, tools = conversation_stats(db_path, day, tz)
    email_lines, waiting = email_stats(audit_path, drafts, day, tz)
    out = [f"Assistant activity on {day:%A %Y-%m-%d} (America/Los_Angeles):"]
    out.append("- Messages from Morgan: " + (", ".join(f"{n} via {s}" for s, n in sorted(messages.items()))
                                             if messages else "none"))
    out.append("- Scheduled runs: " + (", ".join(f"{t} x{n}" for t, n in sorted(runs.items())) if runs else "none"))
    out.append("- Tools used: " + (", ".join(f"{t} x{n}" for t, n in tools.most_common()) if tools else "none"))
    out += [f"- {line}" for line in email_lines]
    if waiting:
        out.append(f"- Drafts saved today and not sent ({len(waiting)}):")
        out += [f"  - {w}" for w in waiting[:MAX_DRAFTS]]
        if len(waiting) > MAX_DRAFTS:
            out.append(f"  - and {len(waiting) - MAX_DRAFTS} more")
    else:
        out.append("- Drafts saved today and not sent: none")
    return "\n".join(out)


def main(now=None, plugin=None, home=None):
    plugin = plugin or load_plugin()
    tz = plugin.common.LOCAL_TZ
    now = now or datetime.now(tz)
    home = home or os.environ.get("HERMES_HOME") or os.path.expanduser("~/.hermes")
    state = plugin.common.state_dir()
    try:
        with open(os.path.join(state, "drafts.json"), encoding="utf-8") as f:
            drafts = json.load(f)
    except FileNotFoundError:
        drafts = {}
    return summary(now.date(), tz, os.path.join(home, "state.db"), os.path.join(state, "email_audit.jsonl"), drafts)


if __name__ == "__main__":
    print(main())
