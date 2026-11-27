"""a3-assistant: email, calendar and weather tools for the CSCI 599 HW3 assistant.

Toolsets (enable them per platform in config.yaml `platform_toolsets`):
  a3_mail       list_unread, read_email, draft_reply
  a3_mail_send  request_send            (never enabled for the cron platform; refused on the web chat,
                                         which has no approval buttons)
  a3_calendar   calendar_events
  a3_weather    weather_forecast
Handled by code without the model:
  [Send] [Discard] buttons on the approval message (Telegram callback handler)
  /send_draft <draft_id> <code>   /discard_draft <draft_id>   (fallback slash commands)
  /run_job briefing|recap|reminder   run a scheduled job now (Hermes' own run-now)
Tool names must match router/rules.py PRIVATE_TOOLS (read_email, draft_reply).
"""
import asyncio
import contextlib

from . import approval, calendar_ics, mailbox, weather
from .common import fail, ok


def _schema(name, description, properties=None, required=None):
    return {"name": name, "description": description,
            "parameters": {"type": "object", "properties": properties or {}, "required": required or []}}


# Hermes calls tool handlers with task_id and session_id, not with the agent (tools/registry.py
# dispatch), so a handler cannot see which platform a request came from. The pre_llm_call hook runs
# before every model call with session_id and platform; it is remembered here and looked up by
# session_id (the approach of Assignment3_local_Gemma.pdf Part 1, Step 8). Found on 2026-11-15: before
# this, a send requested from the web chat went to Telegram for approval instead of being refused.
_SESSION_PLATFORM = {}
_SESSION_LIMIT = 2000


def _remember_platform(session_id=None, platform=None, **kwargs):
    if session_id and platform:
        if session_id not in _SESSION_PLATFORM and len(_SESSION_PLATFORM) >= _SESSION_LIMIT:
            _SESSION_PLATFORM.pop(next(iter(_SESSION_PLATFORM)))
        _SESSION_PLATFORM[session_id] = platform
    return None


def _platform(kwargs):
    agent = kwargs.get("parent_agent")
    return (getattr(agent, "platform", None) or kwargs.get("platform")
            or _SESSION_PLATFORM.get(kwargs.get("session_id") or ""))


def _guard(fn):
    """Tool handlers return JSON strings and never raise (Hermes plugin contract)."""
    def handler(args, **kwargs):
        try:
            return fn(args or {}, **kwargs)
        except Exception as e:  # network, IMAP, bad arguments
            return fail(f"{type(e).__name__}: {e}"[:300])
    return handler


@_guard
def _list_unread(args, **kwargs):
    emails = mailbox.list_unread(limit=args.get("limit", 10))
    return ok(count=len(emails), emails=emails,
              note="Headers only. Use read_email(email_id) to read a body.")


@_guard
def _read_email(args, **kwargs):
    return ok(email=mailbox.read_email(str(args["email_id"])))


@_guard
def _draft_reply(args, **kwargs):
    body = (args.get("body") or "").strip()
    if not body:
        return fail("body is empty")
    if "\n" not in body and "\\n" in body:
        # Gemma sometimes double-escapes newlines (2 of 3 drafts on 2026-11-13); the email would
        # then show a literal "\n".
        body = body.replace("\\r\\n", "\n").replace("\\n", "\n")
    headers = mailbox.reply_headers(str(args["email_id"]))
    draft_id = approval.create_draft(args["email_id"], body, headers)
    # The models did not load SKILL.md in the 2026-11-13 Telegram test (no skill_view call), so the
    # two rules that matter right after drafting are repeated here, where the model always sees them.
    if _platform(kwargs) == "api_server":
        # The grader web chat has no approval buttons (request_send refuses it), so say so right away.
        note = ("Saved as a draft only; nothing was sent. Sending is blocked in this web chat: every send needs "
                "a human to press Send on an approval message, which only Telegram can show. Show the draft "
                "text and this draft_id, and say the send was blocked here and can be done from Telegram.")
    else:
        note = ("Saved as a draft only; nothing was sent. Show Morgan the draft text and this draft_id. "
                "If Morgan asked you to send it, call request_send(draft_id) now. Otherwise nothing is "
                "waiting for approval: say it is saved and ask whether to send it.")
    return ok(draft_id=draft_id, to=headers["to_address"], subject=headers["subject"], body=body, sent=False,
              note=note)


@_guard
def _request_send(args, **kwargs):
    accepted, message = approval.request_send(str(args["draft_id"]), platform=_platform(kwargs))
    return ok(requested=True, message=message, sent=False) if accepted else fail(message, sent=False)


@_guard
def _calendar_events(args, **kwargs):
    start = args["start_date"]
    end = args.get("end_date") or start
    events = calendar_ics.events_between(start, end)
    return ok(timezone="America/Los_Angeles", start_date=start, end_date=end, count=len(events), events=events)


@_guard
def _weather(args, **kwargs):
    return ok(forecast=weather.forecast(args.get("city") or "Los Angeles", args.get("days", 2)))


def _cmd_send(raw_args):
    parts = (raw_args or "").split()
    if len(parts) != 2:
        return "Usage: /send_draft <draft_id> <code>"
    return approval.approve(parts[0], parts[1])


# /run_job: run a scheduled job now. Cloud Run gives no shell in the container, so `hermes cron run` is
# out of reach; this calls the same function (cron.jobs.trigger_job), which makes the gateway's own
# scheduler run the job at its next tick (every 60 s) and deliver it exactly as on schedule
# (Assignment3_local_Gemma.pdf Part 4: "your scheduler's run-now option").
RUN_JOBS = {"briefing": "a3-morning-briefing", "morning": "a3-morning-briefing",
            "recap": "a3-evening-recap", "evening": "a3-evening-recap",
            "reminder": "a3-meeting-reminder", "alert": "a3-meeting-reminder"}


def _cmd_run_job(raw_args):
    name = RUN_JOBS.get((raw_args or "").strip().lower())
    if not name:
        return "Usage: /run_job briefing | recap | reminder"
    try:
        from cron.jobs import trigger_job
        job = trigger_job(name)
    except Exception as e:  # noqa: BLE001 - report it; a command must never break the gateway
        return f"Could not start {name}: {e}"
    if not job:
        return f"There is no scheduled job named {name}."
    return f"{name} runs within about a minute and is delivered the same way as on schedule."


def _cmd_discard(raw_args):
    parts = (raw_args or "").split()
    if len(parts) != 1:
        return "Usage: /discard_draft <draft_id>"
    return approval.discard(parts[0])


async def _on_button(update, context, adapter=None):
    """Telegram callback for the approval buttons. Runs in the gateway, never in the model."""
    query = update.callback_query
    accept = getattr(adapter, "_accept_update", None)
    if callable(accept):
        accept()  # mark the update handled, as Hermes' own button callbacks do (no replay after restart)
    user_id = getattr(query.from_user, "id", None)
    if not approval.button_allowed(user_id):
        await query.answer(text="Not allowed.")
        return
    await query.answer(text="Working...")
    reply, finished = await asyncio.to_thread(approval.handle_button, query.data, user_id)
    if finished:
        with contextlib.suppress(Exception):  # the message may be too old to edit
            await query.edit_message_reply_markup(reply_markup=None)
    await query.message.reply_text(reply)


def _telegram_handlers(app, adapter):
    """Factory for ctx.register_telegram_handler: called by the Telegram adapter at connect."""
    from telegram.ext import CallbackQueryHandler

    async def callback(update, context):
        await _on_button(update, context, adapter)

    # Scoped by pattern: Hermes registers a catch-all callback handler for its own buttons.
    app.add_handler(CallbackQueryHandler(callback, pattern=approval.BUTTON_PATTERN))


TOOLS = [
    ("a3_mail", _schema(
        "list_unread", "List Morgan's newest unread emails in the dedicated test inbox: email_id, sender, subject "
        "and date only (no bodies).",
        {"limit": {"type": "integer", "description": "How many, newest first (1-25, default 10)."}}), _list_unread),
    ("a3_mail", _schema(
        "read_email", "Read one email's full text by its email_id from list_unread.",
        {"email_id": {"type": "string", "description": "email_id from list_unread."}}, ["email_id"]), _read_email),
    ("a3_mail", _schema(
        "draft_reply", "Save a draft reply to an email. This never sends anything.",
        {"email_id": {"type": "string", "description": "email_id (from list_unread) of the email being answered."},
         "body": {"type": "string", "description": "Plain-text reply body, signed as Morgan."}},
        ["email_id", "body"]), _draft_reply),
    ("a3_mail_send", _schema(
        "request_send", "Ask Morgan to approve sending a saved draft. Morgan gets the draft in Telegram with Send "
        "and Discard buttons; the email is sent only if Morgan presses Send. Use only when Morgan asked to send.",
        {"draft_id": {"type": "string", "description": "Id returned by draft_reply."}}, ["draft_id"]), _request_send),
    ("a3_calendar", _schema(
        "calendar_events", "List Morgan's calendar events (read-only) between two dates, in America/Los_Angeles "
        "time. All-day events are deadlines.",
        {"start_date": {"type": "string", "description": "First day, YYYY-MM-DD."},
         "end_date": {"type": "string", "description": "Last day, YYYY-MM-DD (default: same as start_date)."}},
        ["start_date"]), _calendar_events),
    ("a3_weather", _schema(
        "weather_forecast", "Current weather and daily forecast (high, low, chance of rain) from Open-Meteo.",
        {"city": {"type": "string", "description": "City name (default: Los Angeles)."},
         "days": {"type": "integer", "description": "Days of forecast, 1-7 (default 2)."}}), _weather),
]


def register(ctx):
    for toolset, schema, handler in TOOLS:
        ctx.register_tool(name=schema["name"], toolset=toolset, schema=schema, handler=handler)
    ctx.register_command("send-draft", handler=_cmd_send, description="Approve and send a drafted email",
                         args_hint="<draft_id> <code>")
    ctx.register_command("discard-draft", handler=_cmd_discard, description="Discard a drafted email",
                         args_hint="<draft_id>")
    ctx.register_command("run-job", handler=_cmd_run_job, description="Run a scheduled job now",
                         args_hint="briefing|recap|reminder")
    ctx.register_hook("pre_llm_call", _remember_platform)
    ctx.register_telegram_handler(_telegram_handlers)
