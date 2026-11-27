#!/bin/sh
# (Re)create the assistant's Hermes cron jobs. Safe to run again: jobs whose names start
# with "a3-" are removed first, so there is never a second copy. Times are America/Los_Angeles
# (config.yaml `timezone`); output goes to TELEGRAM_HOME_CHANNEL.
#
#   a3-morning-briefing   07:30 daily   cloud (router task morning_briefing)
#   a3-evening-recap      21:00 daily   cloud (task evening_recap); scripts/today_activity.py feeds it
#   a3-meeting-reminder   every 10 min  local (task meeting_reminder); scripts/upcoming_meetings.py
#                                       lists meetings newly within 30 minutes, or prints
#                                       {"wakeAgent": false} so Hermes skips the run (no model call)
#
# The cron toolset has no request_send (config.yaml), so none of these jobs can ask to send email.
# Run scripts/install_hermes_files.sh first (it copies hermes/scripts/ into $HERMES_HOME/scripts/).
# Usage: HERMES_HOME=~/.a3-hermes/home [HERMES_BIN=/path/to/hermes] scripts/setup_cron_jobs.sh
set -eu

: "${HERMES_HOME:?set HERMES_HOME}"
export HERMES_HOME
hermes=${HERMES_BIN:-hermes}

# The prompts are printed by functions: a here-document inside $( ) breaks on apostrophes in
# some shells ("tomorrow's" made /bin/sh report a syntax error on 2026-11-13).
morning_prompt() {
  cat <<'EOF'
[task:morning_briefing] Write Morgan's morning briefing for today.
Use calendar_events for today and for the next 3 days, weather_forecast for Los Angeles, and list_unread.
Do not call read_email: describe each email from its sender and subject only.
Sections, in Morgan's preferred order:
1. Interviews today, with time and company; say "No interviews today" if there are none.
2. Other events today with time and place, in time order, then the free gaps between 08:00 and 20:00.
3. Email: urgent emails first (recruiters or hiring managers about interviews), one line each, then how many others.
4. Weather in Los Angeles: today's high and low and the chance of rain. If weather_forecast fails, use web_search as the weather-brief skill says.
5. Deadlines: all-day events in the next 3 days.
About 15 lines of plain text, no tables.
EOF
}

evening_prompt() {
  cat <<'EOF'
[task:evening_recap] Write Morgan's end-of-day recap. The Script Output block lists what the assistant did today, from its own logs.
1. Today: what the assistant did (messages handled, scheduled runs, emails drafted, sent and refused), from the Script Output.
2. Waiting for Morgan: the unsent drafts from the Script Output, and urgent unread emails (call list_unread; do not call read_email).
3. Tomorrow: call calendar_events for tomorrow and the day after. Name tomorrow's first event, and any deadline (all-day event) in the next two days.
About 15 lines of plain text, no tables.
EOF
}

meeting_prompt() {
  cat <<'EOF'
[task:meeting_reminder] The Script Output lists meetings that start within 30 minutes, one per line.
For each line write one line to Morgan: "Meeting at <the line, copied exactly>. Want me to pull related emails?"
Write nothing else.
EOF
}

old_job_ids() {
  python3 -c 'import json, sys
try:
    jobs = json.load(open(sys.argv[1], encoding="utf-8")).get("jobs", [])
except FileNotFoundError:
    jobs = []
print(" ".join(j["id"] for j in jobs if str(j.get("name", "")).startswith("a3-")))' "$HERMES_HOME/cron/jobs.json"
}

# Remove the previous a3- jobs (ids read from Hermes' own job store).
for id in $(old_job_ids); do
  "$hermes" cron remove "$id"
done
# A new meeting job starts with no announced meetings; meetings already within 30 minutes are
# announced on its first run (Setup Rec 2.12: a first start must not just take a silent baseline).
rm -f "$HERMES_HOME/a3/announced_meetings.json" "$HERMES_HOME/a3/meeting_window.json"

"$hermes" cron create "30 7 * * *" "$(morning_prompt)" --name a3-morning-briefing --deliver telegram \
  --skill a3-email --skill a3-calendar --skill weather-brief
"$hermes" cron create "0 21 * * *" "$(evening_prompt)" --name a3-evening-recap --deliver telegram \
  --script today_activity.py --skill a3-email --skill a3-calendar
"$hermes" cron create "*/10 * * * *" "$(meeting_prompt)" --name a3-meeting-reminder --deliver telegram \
  --script upcoming_meetings.py

"$hermes" cron list
