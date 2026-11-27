"""Check that the test calendar covers every possible 48-hour run window.

For each candidate start time, the window [start, start + 48 h] must contain:
  1. on every day with a 07:30 morning briefing inside the window, at least one timed event;
  2. for every 21:00 evening recap inside the window, a deadline (all-day "Due:" event)
     within the next two days;
  3. at least one timed event that starts at least 30 minutes after the window opens,
     so the meeting reminder can fire.
Times are America/Los_Angeles wall-clock times, matching personalization/persona.md.
Events in UTC or another TZID are converted to that zone first (Google's feed writes
one-off events in UTC).

Usage:
  /opt/homebrew/bin/python3.13 -I scripts/check_calendar.py test_data/calendar.ics
  /opt/homebrew/bin/python3.13 -I scripts/check_calendar.py --from-env .env
The second form downloads the calendar from CALENDAR_ICS_URL in the env file (the URL is
a secret and is never printed). Standard library only.
"""
import argparse
import sys
import urllib.request
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

LOCAL = ZoneInfo("America/Los_Angeles")

BRIEFING = time(7, 30)
RECAP = time(21, 0)
REMINDER_LEAD = timedelta(minutes=30)
DEADLINE_LOOKAHEAD_DAYS = 2
WINDOW = timedelta(hours=48)
DAYS = {"MO": 0, "TU": 1, "WE": 2, "TH": 3, "FR": 4, "SA": 5, "SU": 6}


def load_text(args):
    if args.from_env:
        url = None
        for line in open(args.from_env, encoding="utf-8"):
            if line.startswith("CALENDAR_ICS_URL="):
                url = line.split("=", 1)[1].strip()
        if not url:
            sys.exit("CALENDAR_ICS_URL is empty in the env file")
        with urllib.request.urlopen(url, timeout=30) as r:
            return r.read().decode("utf-8")
    return open(args.path, "rb").read().decode("utf-8")


def parse(text):
    """Return (timed occurrences, deadlines) as naive Los Angeles wall-clock values."""
    lines = []
    for raw in text.replace("\r\n", "\n").split("\n"):
        if raw.startswith((" ", "\t")) and lines:
            lines[-1] += raw[1:]
        elif raw:
            lines.append(raw)
    events, cur = [], None
    for line in lines:
        if line == "BEGIN:VEVENT":
            cur = {}
        elif line == "END:VEVENT":
            events.append(cur)
            cur = None
        elif cur is not None and ":" in line:
            key, value = line.split(":", 1)
            cur[key.split(";")[0]] = (key, value)
    timed, deadlines = [], []
    horizon = date(2026, 11, 30)
    for e in events:
        key, value = e["DTSTART"]
        summary = e.get("SUMMARY", ("", ""))[1].replace("\\", "")
        if "VALUE=DATE" in key or len(value) == 8:
            deadlines.append((datetime.strptime(value[:8], "%Y%m%d").date(), summary))
            continue
        # Google's feed writes one-off events in UTC ("...Z") and keeps TZID on recurring
        # ones, so both forms must be converted to Los Angeles wall-clock time.
        if value.endswith("Z"):
            src = timezone.utc
        elif "TZID=" in key:
            src = ZoneInfo(key.split("TZID=", 1)[1].split(";")[0])
        else:
            src = LOCAL  # floating time: treat as local
        start = datetime.strptime(value.rstrip("Z"), "%Y%m%dT%H%M%S").replace(tzinfo=src)
        if "RRULE" in e:
            rule = dict(p.split("=", 1) for p in e["RRULE"][1].split(";"))
            if rule.get("FREQ") != "WEEKLY" or "BYDAY" not in rule:
                sys.exit(f"unsupported RRULE in {summary!r}")
            weekdays = {DAYS[d] for d in rule["BYDAY"].split(",")}
            until = datetime.strptime(rule["UNTIL"][:8], "%Y%m%d").date() if "UNTIL" in rule else horizon
            d = start.date()
            while d <= min(until, horizon):
                if d.weekday() in weekdays:
                    occ = datetime.combine(d, start.time(), tzinfo=src)  # repeats keep the source wall-clock time
                    timed.append((occ.astimezone(LOCAL).replace(tzinfo=None), summary))
                d += timedelta(days=1)
        else:
            timed.append((start.astimezone(LOCAL).replace(tzinfo=None), summary))
    return sorted(timed), sorted(deadlines)


def gaps(start, timed, deadlines):
    end = start + WINDOW
    problems = []
    if not any(start + REMINDER_LEAD <= t <= end for t, _ in timed):
        problems.append("no meeting for the 30-minute reminder")
    for i in range(4):
        day = start.date() + timedelta(days=i)
        brief = datetime.combine(day, BRIEFING)
        if start <= brief <= end and not any(t.date() == day for t, _ in timed):
            problems.append(f"{day:%m-%d} briefing has no events")
        recap = datetime.combine(day, RECAP)
        if start <= recap <= end and not any(
                day < d <= day + timedelta(days=DEADLINE_LOOKAHEAD_DAYS) for d, _ in deadlines):
            problems.append(f"{day:%m-%d} recap has no deadline in the next {DEADLINE_LOOKAHEAD_DAYS} days")
    return problems


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("path", nargs="?", help="local .ics file")
    ap.add_argument("--from-env", metavar="ENV_FILE", help="download CALENDAR_ICS_URL from this env file")
    ap.add_argument("--first", default="2026-11-12T00:00", help="earliest window start (local time)")
    ap.add_argument("--last", default="2026-11-15T23:30", help="latest window start (local time)")
    ap.add_argument("--step-minutes", type=int, default=30)
    args = ap.parse_args()
    if not args.path and not args.from_env:
        ap.error("give a .ics path or --from-env")

    timed, deadlines = parse(load_text(args))
    print(f"source: {'CALENDAR_ICS_URL (downloaded)' if args.from_env else args.path}")
    print(f"timed occurrences: {len(timed)}, deadlines: {len(deadlines)}")
    first = datetime.fromisoformat(args.first)
    last = datetime.fromisoformat(args.last)
    for i in range((last.date() - first.date()).days + 4):
        d = first.date() + timedelta(days=i)
        items = [f"{t:%H:%M} {s}" for t, s in timed if t.date() == d] + [s for dd, s in deadlines if dd == d]
        print(f"  {d:%m-%d %a}: " + ("; ".join(items) if items else "(nothing)"))

    start, checked, failed = first, 0, []
    while start <= last:
        problems = gaps(start, timed, deadlines)
        if problems:
            failed.append((start, problems))
        checked += 1
        start += timedelta(minutes=args.step_minutes)
    print(f"windows checked: {checked} (starts {first:%m-%d %H:%M} .. {last:%m-%d %H:%M}, every {args.step_minutes} min)")
    print(f"windows with a gap: {len(failed)}")
    for s, problems in failed[:20]:
        print(f"  start {s:%m-%d %H:%M}: " + "; ".join(problems))
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
