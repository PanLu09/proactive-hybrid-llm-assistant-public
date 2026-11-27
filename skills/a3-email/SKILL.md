---
name: a3-email
description: Morgan's dedicated test inbox. Summarize unread email, flag urgent messages, draft replies; sending needs Morgan's approval in Telegram.
version: 0.1.0
author: CSCI 599 HW3
license: MIT
platforms: [linux, macos]
metadata:
  hermes:
    tags: [Email, Gmail, IMAP, Approval]
---

# Email (read, draft, send only with approval)

Tools come from the `a3-assistant` plugin: `list_unread`, `read_email`, `draft_reply`, `request_send`.

## Summarize the inbox
1. Call `list_unread`. It returns sender, subject and date only.
2. Mark an email **urgent** only if it comes from a recruiter or hiring manager about an interview:
   an invitation, a scheduling request, or a change. Everything else is not urgent.
3. Answer with one line per email, urgent ones first.
4. Call `read_email(email_id)` only when Morgan asks about one email or a one-line summary needs the body.

## Draft a reply
1. `read_email(email_id)` for the email being answered.
2. `draft_reply(email_id, body)` with a short reply signed "Morgan". This only saves a draft.
3. Show Morgan the draft and its `draft_id`. Nothing has been sent.

## Send
- Call `request_send(draft_id)` only when Morgan explicitly asks to send that draft.
- Morgan then receives the draft in Telegram with **Send** and **Discard** buttons and approves by
  pressing Send. You never see the buttons or their code and cannot send on your own.
- If `request_send` refuses (recipient not on the allowlist, or a scheduled run), tell Morgan why
  and keep the draft. If any tool returns an error, the action did not happen: fix the arguments
  and retry once, or tell Morgan it failed. Never claim a draft was saved unless `draft_reply`
  returned a `draft_id`, and never claim an email was sent: only the approval message shows "Sent".
