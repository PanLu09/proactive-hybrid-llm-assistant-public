"""Human approval gate for outgoing email (Description §2.3: every send needs explicit approval).

Flow:
  1. draft_reply stores a draft locally. Nothing is sent.
  2. request_send checks the draft (recipient allowlist, not an unattended cron run), makes a
     random one-time code, stores only its SHA-256, and sends the draft straight to the user's
     Telegram chat through the Bot API, with [Send] [Discard] buttons that carry the code. The
     model never sees the code or the buttons.
  3. The email is sent only when the user presses Send (handle_button, called by the plugin's
     Telegram callback handler, not by the model) or replies `/send_draft <draft_id> <code>`
     (fallback slash command). Both paths check the user against TELEGRAM_ALLOWED_USERS.
Every refusal and every send is written to a3/email_audit.jsonl.
"""
import hashlib
import hmac
import json
import os
import re
import secrets
import threading
import time
import urllib.parse
import urllib.request

from . import mailbox
from .common import audit, env, state_dir

CODE_TTL_SECONDS = 15 * 60
MAX_CODE_ATTEMPTS = 5
# callback_data of the approval buttons (Telegram allows at most 64 bytes). Must not collide with
# Hermes' own button prefixes (mp:, cp:, gt:, ea:, sc:, cl:, update_prompt:, ...).
BUTTON_PATTERN = r"^a3:(send|drop):"
_BUTTON_DATA = re.compile(r"^a3:(send|drop):(d[0-9a-f]{6})(?::([0-9a-f]{6}))?$")
_lock = threading.Lock()


def _path():
    return os.path.join(state_dir(), "drafts.json")


def _load():
    try:
        with open(_path(), encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return {}


def _save(drafts):
    tmp = _path() + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(drafts, f, ensure_ascii=False, indent=1)
    os.chmod(tmp, 0o600)
    os.replace(tmp, _path())  # single writer (this process) plus atomic replace


def allowlist():
    return {a.strip().lower() for a in (env("A3_EMAIL_ALLOWLIST") or "").split(",") if a.strip()}


def _hash(code):
    return hashlib.sha256(code.encode()).hexdigest()


def create_draft(email_id, body, headers):
    with _lock:
        drafts = _load()
        draft_id = "d" + secrets.token_hex(3)
        drafts[draft_id] = {"email_id": str(email_id), "to_address": headers["to_address"],
                            "to_name": headers.get("to_name"), "subject": headers["subject"], "body": body,
                            "in_reply_to": headers.get("in_reply_to"), "references": headers.get("references"),
                            "status": "draft", "created": int(time.time())}
        _save(drafts)
    audit("draft_created", draft_id=draft_id, to=headers["to_address"], subject=headers["subject"])
    return draft_id


def allowed_users():
    return {u.strip() for u in (env("TELEGRAM_ALLOWED_USERS") or "").split(",") if u.strip()}


def buttons(draft_id, code):
    """Inline keyboard for an approval message."""
    return {"inline_keyboard": [[
        {"text": "\u2705 Send", "callback_data": f"a3:send:{draft_id}:{code}"},
        {"text": "\U0001f5d1 Discard", "callback_data": f"a3:drop:{draft_id}"}]]}


def notify_user(text, sender=None, reply_markup=None):
    """Send text (and optional inline buttons) to the user's Telegram chat directly, not through the model."""
    if sender:
        return sender(text, reply_markup)
    token, chat = env("TELEGRAM_BOT_TOKEN"), env("TELEGRAM_HOME_CHANNEL")
    if not token or not chat:
        raise RuntimeError("TELEGRAM_BOT_TOKEN or TELEGRAM_HOME_CHANNEL is not set")
    fields = {"chat_id": chat, "text": text}
    if reply_markup:
        fields["reply_markup"] = json.dumps(reply_markup)
    data = urllib.parse.urlencode(fields).encode()
    with urllib.request.urlopen(f"https://api.telegram.org/bot{token}/sendMessage", data=data, timeout=20) as r:
        if json.loads(r.read()).get("ok") is not True:
            raise RuntimeError("Telegram sendMessage failed")


def request_send(draft_id, platform=None, sender=None):
    """Ask the user to approve a draft. Returns (ok, message for the model)."""
    with _lock:
        drafts = _load()
        d = drafts.get(draft_id)
        if d is None:
            audit("send_refused", draft_id=draft_id, reason="unknown draft")
            return False, f"no draft {draft_id}"
        if platform == "cron":
            audit("send_refused", draft_id=draft_id, to=d["to_address"], reason="unattended cron run")
            return False, "sending cannot be requested from a scheduled (cron) run; the draft is kept for Morgan"
        if platform == "api_server":
            # The grader web chat (container/web_ui.py) has no approval buttons, so a request from it
            # would wait for an approval nobody can give there (Assignment3_local_Gemma.pdf Part 1, Step 8).
            audit("send_refused", draft_id=draft_id, to=d["to_address"], reason="web chat has no approval buttons")
            return False, ("sending needs a human to approve it, and this web chat cannot show the approval buttons, "
                           f"so the send was blocked. Draft {draft_id} stays saved; to send it, ask in Telegram, "
                           "where the approval buttons work")
        if d["to_address"].lower() not in allowlist():
            audit("send_refused", draft_id=draft_id, to=d["to_address"], reason="recipient not on allowlist")
            return False, f"recipient {d['to_address']} is not on the allowlist; the email will not be sent"
        # "expired" was never sent: approve() tells Morgan to request again, which issues a new code
        # and replaces the old one. "locked" (too many wrong codes), "sent" and "discarded" stay final.
        if d["status"] not in ("draft", "pending", "expired"):
            audit("send_refused", draft_id=draft_id, reason=f"draft is {d['status']}")
            return False, f"draft {draft_id} is already {d['status']}"
        code = secrets.token_hex(3)
        d.update(status="pending", code_sha256=_hash(code), code_expires=int(time.time()) + CODE_TTL_SECONDS,
                 attempts=0)
        _save(drafts)
    notify_user(
        f"Approval needed to send email\nTo: {d['to_name'] or ''} <{d['to_address']}>\nSubject: {d['subject']}\n\n"
        f"{d['body']}\n\nPress Send to send it, or Discard to drop it.\n"
        f"If the buttons do not work, reply: /send_draft {draft_id} {code}\n"
        f"Expires in {CODE_TTL_SECONDS // 60} minutes.", sender, buttons(draft_id, code))
    audit("send_requested", draft_id=draft_id, to=d["to_address"], subject=d["subject"])
    return True, f"approval requested in Telegram for draft {draft_id}; it is sent only if Morgan approves"


def approve(draft_id, code, smtp_factory=None, via="telegram /send_draft"):
    """Check the one-time code and send. Returns the reply shown to the user."""
    with _lock:
        drafts = _load()
        d = drafts.get(draft_id)
        if d is None or d["status"] != "pending":
            audit("approve_refused", draft_id=draft_id, reason="no pending draft")
            return f"No pending draft {draft_id}."
        if time.time() > d["code_expires"]:
            d["status"] = "expired"
            _save(drafts)
            audit("approve_refused", draft_id=draft_id, reason="code expired")
            return f"The code for {draft_id} expired. Ask me to request sending again."
        if not hmac.compare_digest(_hash(code or ""), d["code_sha256"]):
            d["attempts"] = d.get("attempts", 0) + 1
            if d["attempts"] >= MAX_CODE_ATTEMPTS:
                d["status"] = "locked"
            _save(drafts)
            audit("approve_refused", draft_id=draft_id, reason="wrong code", attempts=d["attempts"])
            return "Wrong code." + (" The draft is now locked." if d["status"] == "locked" else "")
        if d["to_address"].lower() not in allowlist():  # checked again at send time
            audit("approve_refused", draft_id=draft_id, to=d["to_address"], reason="recipient not on allowlist")
            return "Recipient is not on the allowlist; not sent."
        d["status"] = "sending"
        _save(drafts)
    try:
        message_id = mailbox.smtp_send(d["to_address"], d.get("to_name"), d["subject"], d["body"],
                                       d.get("in_reply_to"), d.get("references"), factory=smtp_factory)
    except Exception as e:
        with _lock:
            drafts = _load()
            drafts[draft_id]["status"] = "pending"
            _save(drafts)
        audit("send_failed", draft_id=draft_id, error=f"{type(e).__name__}")
        return f"Sending failed ({type(e).__name__}); the draft is still pending."
    with _lock:
        drafts = _load()
        drafts[draft_id].update(status="sent", sent=int(time.time()), message_id=message_id)
        drafts[draft_id].pop("code_sha256", None)
        _save(drafts)
    audit("sent", draft_id=draft_id, to=d["to_address"], subject=d["subject"], approved_by=via)
    return f"Sent to {d['to_address']}: {d['subject']}"


def discard(draft_id):
    with _lock:
        drafts = _load()
        d = drafts.get(draft_id)
        if d is None or d["status"] in ("sent", "discarded"):
            return f"No draft {draft_id} to discard."
        d["status"] = "discarded"
        d.pop("code_sha256", None)
        _save(drafts)
    audit("discarded", draft_id=draft_id)
    return f"Discarded draft {draft_id}."


def status(draft_id):
    with _lock:
        d = _load().get(draft_id)
    return d["status"] if d else None


def button_allowed(user_id):
    """Only the configured Telegram user may press the approval buttons. Fails closed if unset."""
    if str(user_id or "") in allowed_users():
        return True
    audit("approve_refused", reason="button pressed by a user not in TELEGRAM_ALLOWED_USERS")
    return False


def handle_button(data, user_id, smtp_factory=None):
    """A press on an approval message's Send or Discard button.

    Returns (reply shown to the user, finished). finished means the draft is no longer pending,
    so the buttons can be removed from the message.
    """
    if not button_allowed(user_id):
        return "Not allowed.", False
    m = _BUTTON_DATA.match(data or "")
    if not m or (m.group(1) == "send" and not m.group(3)):
        audit("approve_refused", reason="malformed button data")
        return "Invalid button.", False
    action, draft_id, code = m.groups()
    if action == "drop":
        reply = discard(draft_id)
    else:
        reply = approve(draft_id, code, smtp_factory=smtp_factory, via="telegram button")
    return reply, status(draft_id) != "pending"
