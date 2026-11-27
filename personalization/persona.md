# Persona: synthetic test identity

Everything here is invented for CSCI 599 HW3: the person, school, companies, and contacts. None of it describes a real person or a real job search. Company names were made up; any match with a real organization is unintended.

This file is the source for the Hermes personalization files (SOUL.md, USER.md, memory), the calendar events, and the test emails. It contains only what the required features use; the last section says which requirement each part serves.

## Who
- **Name:** Morgan Hale
- **Location:** Los Angeles, CA (time zone America/Los_Angeles)
- **Status:** final-semester M.S. in Computer Science at Pacific Ridge University, looking for a full-time new-grad software engineer job in the US

## Job search
| Company | Contact | Situation |
|---|---|---|
| Quillstone Cloud | Priya Raman, recruiter | Final-round interview scheduled |
| Brightfin Pay | Daniel Ortiz, hiring manager | Asked Morgan for available interview times; waiting for a reply |

## Calendar
- CS 610 Distributed Systems: Monday and Wednesday 10:00–11:20
- CS 610 office hours: Tuesday and Thursday 16:00–17:00
- Project Cardinal (capstone) team meeting: Friday 15:00–16:00
- One-off events, dated so that whenever the 48-hour run starts (between 11-12 and 11-15), every day from 11-12 to 11-18 has at least one meeting and every evening recap sees a deadline within two days:
  - Project Cardinal work session: Saturday 11-14, 13:00–15:00
  - Quillstone Cloud final-round interview: Sunday 11-15, 14:00–15:30
  - Deadlines: CS 610 problem set 4 (11-14), CS 610 project milestone (11-16), Project Cardinal demo slides (11-18)

## How the assistant should help
- **Style:** concise bullet points, English. Lead with what needs action today.
- **Morning briefing (07:30):** in this order: (1) today's interviews; (2) other events today and the free gaps between them; (3) urgent and unread emails, one line each; (4) weather in Los Angeles; (5) deadlines in the next three days.
- **End-of-day recap (21:00):** what the assistant did today; drafts and other items waiting for Morgan's decision; tomorrow's first event and any deadline in the next two days.
- **Urgent:** an email from a recruiter or hiring manager about an interview (an invitation, a scheduling request, or a change). Everything else is not urgent.
- **Reminder:** about 30 minutes before any meeting, send its time, title and place, and offer to pull related emails.
- **Replies:** draft only. Never send an email without Morgan's explicit approval.

## Fact for the memory test
- "My capstone project is called Project Cardinal."

## Which requirement each part serves
| Part | Requirement (Assignment_3_Description.pdf) |
|---|---|
| Invented name, school, companies, contacts | §2.3 Test-data restriction: fictitious identities only |
| Location | §2.4 Morning Briefing: "Weather forecast for your location" |
| Calendar events and gaps | §2.4 Morning Briefing: "Today's calendar events and schedule gaps"; §2.4 Proactive Alerts: "meeting in 30 minutes" |
| Course and project deadlines | §2.4 End-of-Day Recap: "deadlines approaching" |
| Companies and contacts | §2.4 Email Integration: summarize, draft replies, flag urgent messages; Setup Rec §2.12: a new time-sensitive email from an allowed sender |
| Urgent rule | §2.4 Email Integration: "flag urgent messages" |
| 30-minute reminder | §2.4 Proactive Alerts |
| Draft-only replies | §2.3: every email send requires explicit human approval |
| Style and briefing order | §7.2: "Personalization Profile shows genuine customization" |
| Memory fact | §7.2: persistent memory across agent restarts; Setup Rec §2.11: teach a harmless synthetic fact, restart, recall |
