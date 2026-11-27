"""Put synthetic test emails into the dedicated test inbox (IMAP APPEND).

No second account is needed and nothing is sent: the messages are written straight into INBOX
as unread. Senders are the persona's contacts (personalization/persona.md). Their addresses are
"plus addresses" of the test inbox itself (test.inbox+priya@gmail.com style), so a reply that
Morgan approves is delivered back into the same test inbox, never to a real person.

Usage:
  /opt/homebrew/bin/python3.13 -I scripts/seed_test_data.py --env .env           # seed (skips existing)
  /opt/homebrew/bin/python3.13 -I scripts/seed_test_data.py --env .env --allowlist
      prints the A3_EMAIL_ALLOWLIST line for the env file (the address is not echoed otherwise)
  ... --only urgent-new    adds one new urgent email now (for the step-5 watcher test)
Standard library only.
"""
import argparse
import imaplib
import sys
import time
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from email.utils import format_datetime

CONTACTS = {  # tag -> display name (persona.md "Job search"; two non-urgent senders for contrast)
    "priya": "Priya Raman (Quillstone Cloud)",
    "daniel": "Daniel Ortiz (Brightfin Pay)",
    "careers": "Pacific Ridge Career Center",
    "cs610": "CS 610 Course Staff",
}
EMAILS = [  # (key, tag, hours ago, subject, body) - urgent: recruiter / hiring manager about an interview
    ("quillstone-final", "priya", 20, "Final-round interview confirmed: Sunday Nov 15, 2:00-3:30 PM",
     "Hi Morgan,\n\nYour final-round interview with Quillstone Cloud is confirmed for Sunday, November 15, "
     "2:00-3:30 PM Pacific, on video. You will meet two engineers from the platform team: a 45-minute system "
     "design round and a 45-minute coding round.\n\nPlease reply to confirm, and let me know if you need any "
     "accommodations.\n\nBest,\nPriya Raman\nRecruiter, Quillstone Cloud"),
    ("brightfin-times", "daniel", 6, "Interview times for next week?",
     "Hi Morgan,\n\nThanks for applying to the new-grad backend role at Brightfin Pay. I'd like to set up a "
     "60-minute technical interview next week. Could you send me two or three times that work for you, "
     "Monday to Thursday between 9 AM and 5 PM Pacific?\n\nThanks,\nDaniel Ortiz\nEngineering Manager, "
     "Brightfin Pay"),
    ("career-fair", "careers", 30, "Reminder: winter tech career fair registration",
     "Hello students,\n\nRegistration for the winter tech career fair is open until December 1. More than "
     "40 employers will attend.\n\nPacific Ridge Career Center"),
    ("cs610-ps4", "cs610", 12, "PS4 clarification: question 3",
     "Hi all,\n\nFor problem set 4, question 3, you may assume the network never reorders messages. The "
     "deadline is unchanged.\n\nCS 610 course staff"),
]
URGENT_NEW = ("quillstone-reschedule", "priya", 0, "Change: final round moved to 3:00 PM Sunday",
              "Hi Morgan,\n\nOne of the interviewers has a conflict, so we need to move your final round to "
              "Sunday, November 15, 3:00-4:30 PM Pacific. Could you confirm today that the new time works?\n\n"
              "Thanks,\nPriya Raman\nRecruiter, Quillstone Cloud")


def load_env(path):
    vals = {}
    for line in open(path, encoding="utf-8"):
        if "=" in line and not line.startswith("#"):
            k, v = line.rstrip("\n").split("=", 1)
            vals[k.strip()] = v.strip().strip('"').strip("'")
    return vals


def plus(address, tag):
    local, domain = address.split("@", 1)
    return f"{local.split('+', 1)[0]}+{tag}@{domain}"


def build(address, key, tag, hours_ago, subject, body):
    m = EmailMessage()
    m["From"] = f"{CONTACTS[tag]} <{plus(address, tag)}>"
    m["To"] = f"Morgan Hale <{address}>"
    m["Subject"] = subject
    m["Date"] = format_datetime(datetime.now(timezone.utc) - timedelta(hours=hours_ago))
    m["Message-ID"] = f"<hw3-{key}@hw3.invalid>"
    m["X-HW3-Synthetic"] = "yes"
    m.set_content(body)
    return m


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--env", required=True)
    ap.add_argument("--allowlist", action="store_true")
    ap.add_argument("--only", choices=["urgent-new"])
    a = ap.parse_args()
    env = load_env(a.env)
    address, password = env["GMAIL_ADDRESS"], env["GMAIL_APP_PASSWORD"].replace(" ", "")
    if a.allowlist:
        print("A3_EMAIL_ALLOWLIST=" + ",".join([address] + [plus(address, t) for t in ("priya", "daniel")]))
        return
    batch = [URGENT_NEW] if a.only else EMAILS
    imap = imaplib.IMAP4_SSL("imap.gmail.com", 993)
    imap.login(address, password)
    imap.select("INBOX")
    added = skipped = 0
    for key, tag, hours, subject, body in batch:
        if a.only:  # a fresh Message-ID each time so the watcher sees a new email
            key = f"{key}-{int(time.time())}"
        typ, data = imap.search(None, "HEADER", "Message-ID", f"hw3-{key}@hw3.invalid")
        if data and data[0]:
            skipped += 1
            continue
        msg = build(address, key, tag, hours, subject, body)
        when = imaplib.Time2Internaldate(time.time() - hours * 3600)
        typ, _ = imap.append("INBOX", "", when, msg.as_bytes())  # no \Seen flag: arrives unread
        if typ != "OK":
            sys.exit(f"APPEND failed for {key}")
        added += 1
        print(f"added: {subject}")
    imap.logout()
    print(f"done: {added} added, {skipped} already there")


if __name__ == "__main__":
    main()
