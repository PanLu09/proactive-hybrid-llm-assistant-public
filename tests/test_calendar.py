"""calendar_ics: time-zone conversion, recurrence and the synthetic test calendar."""
import os
from datetime import date

import pytest

from a3_plugin_loader import HW3, load_plugin

cal = load_plugin().calendar_ics
TEST_ICS = open(os.path.join(HW3, "test_data", "calendar.ics"), encoding="utf-8").read()


def ics(*events):
    body = "".join("BEGIN:VEVENT\r\n" + "".join(f"{l}\r\n" for l in e) + "END:VEVENT\r\n" for e in events)
    return "BEGIN:VCALENDAR\r\n" + body + "END:VCALENDAR\r\n"


def test_test_calendar_monday_has_class_and_milestone():
    events = cal.events_between("2026-11-16", "2026-11-16", text=TEST_ICS)
    names = [(e["summary"], e.get("start")) for e in events]
    assert any(s.startswith("CS 610") and t == "10:00" for s, t in names)
    assert any(e["all_day"] for e in events)  # project milestone deadline
    assert events[0]["all_day"]  # deadlines listed first for the day


def test_utc_event_is_converted_to_los_angeles():
    text = ics(["SUMMARY:Interview", "DTSTART:20261115T220000Z", "DTEND:20261115T233000Z"])
    (e,) = cal.events_between("2026-11-15", "2026-11-15", text=text)
    assert (e["start"], e["end"], e["weekday"]) == ("14:00", "15:30", "Sun")


def test_utc_late_evening_lands_on_previous_local_day():
    text = ics(["SUMMARY:Late call", "DTSTART:20261116T040000Z", "DTEND:20261116T043000Z"])
    assert cal.events_between("2026-11-16", "2026-11-16", text=text) == []
    (e,) = cal.events_between("2026-11-15", "2026-11-15", text=text)
    assert e["start"] == "20:00"


def test_weekly_rrule_with_tzid_keeps_wall_clock_across_dst():
    text = ics(["SUMMARY:Class", "DTSTART;TZID=America/Los_Angeles:20261026T100000",
                "DTEND;TZID=America/Los_Angeles:20261026T112000", "RRULE:FREQ=WEEKLY;BYDAY=MO;UNTIL=20261210T000000Z"])
    events = cal.events_between("2026-10-26", "2026-11-09", text=text)  # DST ends 2026-11-01
    assert [(e["date"], e["start"]) for e in events] == [("2026-10-26", "10:00"), ("2026-11-02", "10:00"),
                                                       ("2026-11-09", "10:00")]


def test_rrule_count_and_folded_lines_and_escapes():
    text = ics(["SUMMARY:Office hours\\, CS 610", "LOCATION:Room 2\r\n 14", "DTSTART;TZID=America/Los_Angeles:20261117T160000",
                "DTEND;TZID=America/Los_Angeles:20261117T170000", "RRULE:FREQ=WEEKLY;BYDAY=TU,TH;COUNT=3"])
    events = cal.events_between("2026-11-01", "2026-11-30", text=text)
    assert [e["date"] for e in events] == ["2026-11-17", "2026-11-19", "2026-11-24"]
    assert events[0]["summary"] == "Office hours, CS 610" and events[0]["location"] == "Room 214"


def test_range_limits():
    with pytest.raises(ValueError):
        cal.events_between("2026-11-10", "2026-11-01", text=TEST_ICS)
    with pytest.raises(ValueError):
        cal.events_between(date(2026, 11, 1), date(2026, 12, 15), text=TEST_ICS)
