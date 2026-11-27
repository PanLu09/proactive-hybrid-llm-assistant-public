"""Pre-run script of the meeting-reminder cron job (`hermes cron create --script`), every 10 minutes.

Prints the timed events of the test calendar that start within the next 30 minutes and have not
been announced yet, one per line. Announced meetings are remembered in
<HERMES_HOME>/a3/announced_meetings.json, so each meeting is announced once.

When there is nothing new, or the calendar cannot be read, the only output is the line
{"wakeAgent": false}: Hermes then skips the run entirely, with no model call and no message
(cron/scheduler_prompt.py `_parse_wake_gate`). The model is never asked to decide whether to stay
silent: on 2026-11-13 local Gemma, given an empty list and told to reply [SILENT], sent
"Meeting at N/A: N/A" instead.
"""
import json
import os
import sys
from datetime import date, datetime, timedelta

from _a3_plugin import load_plugin

WINDOW = timedelta(minutes=30)
KEEP = timedelta(days=7)  # forget announced meetings after a week so the file stays small
SKIP = json.dumps({"wakeAgent": False})


def display(e):
    """What Morgan reads, written here rather than by the model: "15:00-16:00 Team meeting (Zoom)".
    On 2026-11-13 Gemma, asked to leave out an empty place, wrote "test1 ()"."""
    where = f" ({e['location']})" if e.get("location") else ""
    return f"{e['start']}-{e['end']} {e['summary']}{where}"


def entering(events, now, window=WINDOW):
    """{key: start ISO} for timed events that start within `window` from `now` and have not started.
    The key is the date plus the display text, so the same meeting on another day is new."""
    found = {}
    for e in events:
        if e.get("all_day"):
            continue
        start = datetime.combine(date.fromisoformat(e["date"]),
                                 datetime.strptime(e["start"], "%H:%M").time(), tzinfo=now.tzinfo)
        if now <= start <= now + window:
            found[f"{e['date']} {display(e)}"] = start.isoformat()
    return found


def new_meetings(announced, events, now):
    """(lines to announce now, updated announced state); entries older than KEEP are dropped."""
    fresh = {key: s for key, s in entering(events, now).items() if key not in announced}
    state = {key: s for key, s in {**announced, **fresh}.items() if datetime.fromisoformat(s) >= now - KEEP}
    return [key.split(" ", 1)[1] for key in sorted(fresh, key=lambda k: (fresh[k], k))], state


def main(now=None, plugin=None, state_path=None):
    plugin = plugin or load_plugin()
    now = now or datetime.now(plugin.common.LOCAL_TZ)
    path = state_path or os.path.join(plugin.common.state_dir(), "announced_meetings.json")
    try:
        with open(path, encoding="utf-8") as f:
            announced = json.load(f)
    except FileNotFoundError:
        announced = {}
    try:
        events = plugin.calendar_ics.events_between(now.date(), (now + WINDOW).date())
    except Exception as e:  # network or feed error: skip this run quietly, the next one retries
        print(f"upcoming_meetings: calendar not read: {type(e).__name__}: {e}"[:300], file=sys.stderr)
        return SKIP
    lines, state = new_meetings(announced, events, now)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)
    if not lines:
        return SKIP
    return "Meetings starting within 30 minutes:\n" + "\n".join(lines)


if __name__ == "__main__":
    print(main())
