---
name: a3-calendar
description: Morgan's dedicated test calendar (read-only). Today's events, free gaps between them, upcoming interviews and deadlines.
version: 0.1.0
author: CSCI 599 HW3
license: MIT
platforms: [linux, macos]
metadata:
  hermes:
    tags: [Calendar, ICS, Schedule]
---

# Calendar (read-only)

Tool from the `a3-assistant` plugin: `calendar_events(start_date, end_date)`. Dates are
`YYYY-MM-DD` in America/Los_Angeles; results are already converted to that time zone.

- Timed events have `start` and `end` (24-hour, local). All-day events are deadlines.
- "Today" means the current date in America/Los_Angeles (see the conversation date in the system prompt).
- For a day's schedule: list events in time order, interviews first if Morgan asks what matters,
  then the free gaps between consecutive events.
- For "next N days" questions, ask for the whole range in one call (at most 31 days).
- The calendar is read-only: you cannot create, move or delete events. Say so if asked.
