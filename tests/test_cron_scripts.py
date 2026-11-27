"""Cron scripts in hermes/scripts: the meeting-reminder script and the evening-recap activity summary."""
import json
import os
import sqlite3
import sys
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "hermes", "scripts"))
import today_activity  # noqa: E402
import upcoming_meetings as um  # noqa: E402

LA = ZoneInfo("America/Los_Angeles")


def ev(day, start, end, summary, location=None, all_day=False):
    if all_day:
        return {"summary": summary, "all_day": True, "date": day, "location": location}
    return {"summary": summary, "all_day": False, "date": day, "start": start, "end": end, "location": location}


EVENTS = [ev("2026-11-13", None, None, "Due: CS 610 milestone", all_day=True),
          ev("2026-11-13", "15:00", "16:00", "Project Cardinal team meeting", "Zoom"),
          ev("2026-11-13", "17:00", "17:30", "Prep call with Daniel")]


class FakeCalendar:
    def __init__(self, events):
        self.events, self.fail = events, False

    def events_between(self, start, end):
        if self.fail:
            raise OSError("handshake timed out")
        return [e for e in self.events if start.isoformat() <= e["date"] <= end.isoformat()]


@pytest.fixture
def monitor(plugin, tmp_path, monkeypatch):
    cal = FakeCalendar(EVENTS)
    monkeypatch.setattr(plugin, "calendar_ics", cal)
    state = str(tmp_path / "announced_meetings.json")

    def run(hh_mm):
        now = datetime(2026, 11, 13, *map(int, hh_mm.split(":")), tzinfo=LA)
        return um.main(now=now, plugin=plugin, state_path=state)
    return run, cal, state


HEADER = "Meetings starting within 30 minutes:\n"


def skipped(output):
    """Hermes skips the run (no model call, no message) when the last line is {"wakeAgent": false}."""
    return json.loads(output.splitlines()[-1]) == {"wakeAgent": False}


def test_each_meeting_is_announced_once(monitor):
    run, _, _ = monitor
    assert skipped(run("14:00"))                                # 60 min before: not yet
    assert run("14:31") == HEADER + "15:00-16:00 Project Cardinal team meeting (Zoom)"
    assert skipped(run("14:41")) and skipped(run("14:51"))      # already announced: no model call
    assert skipped(run("15:05"))                                # started
    assert run("16:35") == HEADER + "17:00-17:30 Prep call with Daniel"          # no place: no "()"
    assert skipped(run("16:45"))


def test_nothing_upcoming_never_wakes_the_model(monitor):
    """The 2026-11-13 01:50 failure: an empty first run must not reach Gemma at all."""
    run, _, _ = monitor
    assert run("01:50") == '{"wakeAgent": false}'
    assert skipped(run("15:10"))                                # all-day event, and a started meeting


def test_calendar_error_skips_the_run_and_keeps_the_state(monitor):
    run, cal, state = monitor
    run("14:35")
    before = open(state, encoding="utf-8").read()
    cal.fail = True
    assert skipped(run("16:35"))                                # no alert spam, no failure message
    assert open(state, encoding="utf-8").read() == before
    cal.fail = False
    assert "Prep call with Daniel" in run("16:40")              # the next run catches up


def test_announced_meetings_are_forgotten_after_a_week():
    now = datetime(2026, 11, 13, 14, 35, tzinfo=LA)
    lines, state = um.new_meetings({}, EVENTS, now)
    assert len(lines) == 1 and len(state) == 1
    assert um.new_meetings(state, [], now + timedelta(days=7, hours=1)) == ([], {})


# ---- evening recap: today's activity --------------------------------------------------------
def make_state_db(path, rows):
    db = sqlite3.connect(path)
    db.execute("CREATE TABLE sessions (id TEXT, source TEXT, title TEXT, started_at REAL)")
    db.execute("CREATE TABLE messages (id INTEGER PRIMARY KEY, session_id TEXT, role TEXT, tool_name TEXT, "
               "content TEXT, timestamp REAL)")
    for sid, source, title, started, msgs in rows:
        db.execute("INSERT INTO sessions VALUES (?, ?, ?, ?)", (sid, source, title, started))
        for role, tool, ts in msgs:
            db.execute("INSERT INTO messages (session_id, role, tool_name, content, timestamp) VALUES (?,?,?,?,?)",
                       (sid, role, tool, "x", ts))
    db.commit()
    db.close()


def test_activity_summary_counts_today_only_and_never_shows_bodies(tmp_path):
    day = datetime(2026, 11, 13, 12, 0, tzinfo=LA)
    t = day.timestamp()
    yesterday = (day - timedelta(days=1)).timestamp()
    make_state_db(str(tmp_path / "state.db"), [
        ("s1", "telegram", "Urgent emails", t, [("user", None, t), ("tool", "list_unread", t + 1),
                                                 ("user", None, t + 60), ("tool", "draft_reply", t + 61)]),
        ("s0", "telegram", "Old", yesterday, [("user", None, yesterday)]),
        ("c1", "cron", "Morning briefing", t - 3600, [("user", None, t - 3600), ("tool", "calendar_events", t - 3599)]),
    ])
    audit = tmp_path / "email_audit.jsonl"
    audit.write_text("\n".join(json.dumps(e) for e in [
        {"ts": "2026-11-13T20:00:00+00:00", "event": "draft_created", "draft_id": "d1", "subject": "Re: Interview"},
        {"ts": "2026-11-13T20:01:00+00:00", "event": "send_requested", "draft_id": "d1", "subject": "Re: Interview"},
        {"ts": "2026-11-13T20:02:00+00:00", "event": "sent", "draft_id": "d1", "subject": "Re: Interview",
         "approved_by": "telegram button"},
        {"ts": "2026-11-13T21:00:00+00:00", "event": "send_refused", "draft_id": "d2", "reason": "recipient not on allowlist"},
        {"ts": "2026-11-12T20:00:00+00:00", "event": "draft_created", "draft_id": "d0"},
    ]) + "\n")
    drafts = {"d1": {"to_name": "Priya Raman", "subject": "Re: Interview", "status": "sent", "created": t,
                     "body": "SECRET BODY 1"},
              "d2": {"to_name": "Career Center", "subject": "Re: Career fair", "status": "draft", "created": t + 3600,
                     "body": "SECRET BODY 2"},
              "d0": {"to_name": "Old", "subject": "Re: Old", "status": "draft", "created": yesterday, "body": "x"}}
    out = today_activity.summary(day.date(), LA, str(tmp_path / "state.db"), str(audit), drafts)
    assert "Messages from Morgan: 2 via telegram" in out                      # yesterday's and cron's excluded
    assert "Scheduled runs: Morning briefing x1" in out
    assert "calendar_events x1" in out and "draft_reply x1" in out and "list_unread x1" in out
    assert "Email drafts created: 1; approval requests: 1; sent after approval: 1" in out
    assert 'Sent: to Priya Raman, "Re: Interview" (approved by Morgan via telegram button)' in out
    assert 'Refused: to Career Center, "Re: Career fair" (recipient not on allowlist)' in out
    assert "Drafts saved today and not sent (1):" in out and "draft d2, saved 13:00" in out and "Re: Old" not in out
    assert "SECRET BODY" not in out
