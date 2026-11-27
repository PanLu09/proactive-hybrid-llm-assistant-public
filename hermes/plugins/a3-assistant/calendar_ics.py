"""Read-only calendar from the private Google Calendar ICS feed (CALENDAR_ICS_URL).

The parser handles what the HW3 test calendar uses: line folding, VTIMEZONE-backed TZID times,
UTC times (Google writes one-off events in UTC), floating times, all-day events, and weekly
RRULEs with BYDAY and UNTIL or COUNT. Everything is returned in America/Los_Angeles time.
The parsing approach comes from scripts/check_calendar.py, extended with end times,
locations and COUNT. Standard library only.
"""
import time
import urllib.request
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from .common import LOCAL_TZ, env

DAYS = {"MO": 0, "TU": 1, "WE": 2, "TH": 3, "FR": 4, "SA": 5, "SU": 6}
_cache = {"at": 0.0, "text": None}
CACHE_SECONDS = 300


def fetch_ics(url=None):
    """Download the feed, cached for 5 minutes. The URL is a secret and is never logged."""
    url = url or env("CALENDAR_ICS_URL")
    if not url:
        raise RuntimeError("CALENDAR_ICS_URL is not set")
    if _cache["text"] is None or time.time() - _cache["at"] > CACHE_SECONDS:
        with urllib.request.urlopen(url, timeout=30) as r:
            _cache["text"] = r.read().decode("utf-8")
            _cache["at"] = time.time()
    return _cache["text"]


def _unescape(value):
    return value.replace("\\n", "\n").replace("\\,", ",").replace("\\;", ";").replace("\\\\", "\\")


def _parse_dt(key, value):
    """Return (aware datetime or date, is_all_day)."""
    if "VALUE=DATE" in key or len(value) == 8:
        return datetime.strptime(value[:8], "%Y%m%d").date(), True
    if value.endswith("Z"):
        tz = timezone.utc
    elif "TZID=" in key:
        tz = ZoneInfo(key.split("TZID=", 1)[1].split(";")[0].split(":")[0])
    else:
        tz = LOCAL_TZ  # floating time
    return datetime.strptime(value.rstrip("Z"), "%Y%m%dT%H%M%S").replace(tzinfo=tz), False


def parse_events(text):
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
        elif line == "END:VEVENT" and cur is not None:
            events.append(cur)
            cur = None
        elif cur is not None and ":" in line:
            key, value = line.split(":", 1)
            cur.setdefault(key.split(";")[0], (key, value))
    return events


def occurrences(events, start_day, end_day):
    """Expand events into occurrences whose start falls in [start_day, end_day] (local dates)."""
    out = []
    for e in events:
        if "DTSTART" not in e:
            continue
        start, all_day = _parse_dt(*e["DTSTART"])
        if "DTEND" in e:
            end, _ = _parse_dt(*e["DTEND"])
        else:
            end = start + (timedelta(days=1) if all_day else timedelta(hours=1))
        duration = end - start
        summary = _unescape(e.get("SUMMARY", ("", ""))[1])
        location = _unescape(e.get("LOCATION", ("", ""))[1])
        starts = [start]
        if "RRULE" in e:
            rule = dict(p.split("=", 1) for p in e["RRULE"][1].split(";") if "=" in p)
            if rule.get("FREQ") == "WEEKLY":
                weekdays = {DAYS[d] for d in rule.get("BYDAY", "").split(",") if d in DAYS} or \
                    {(start if all_day else start.date()).weekday()}
                until = datetime.strptime(rule["UNTIL"][:8], "%Y%m%d").date() if "UNTIL" in rule else end_day
                count = int(rule["COUNT"]) if "COUNT" in rule else None
                first = start if all_day else start.date()
                starts, d = [], first
                while d <= min(until, end_day) and (count is None or len(starts) < count):
                    if d.weekday() in weekdays:
                        # repeats keep the wall-clock time of their own time zone
                        starts.append(d if all_day else datetime.combine(d, start.timetz()))
                    d += timedelta(days=1)
        for s in starts:
            local_day = s if all_day else s.astimezone(LOCAL_TZ).date()
            if start_day <= local_day <= end_day:
                if all_day:
                    out.append({"summary": summary, "all_day": True, "date": s.isoformat(),
                                "location": location or None})
                else:
                    ls, le = s.astimezone(LOCAL_TZ), (s + duration).astimezone(LOCAL_TZ)
                    out.append({"summary": summary, "all_day": False, "date": ls.date().isoformat(),
                                "start": ls.strftime("%H:%M"), "end": le.strftime("%H:%M"),
                                "weekday": ls.strftime("%a"), "location": location or None})
    out.sort(key=lambda o: (o["date"], not o["all_day"], o.get("start", "")))
    return out


def events_between(start_day, end_day, text=None):
    if isinstance(start_day, str):
        start_day = date.fromisoformat(start_day)
    if isinstance(end_day, str):
        end_day = date.fromisoformat(end_day)
    if end_day < start_day:
        raise ValueError("end_date is before start_date")
    if (end_day - start_day).days > 31:
        raise ValueError("ask for at most 31 days at a time")
    return occurrences(parse_events(text if text is not None else fetch_ics()), start_day, end_day)
