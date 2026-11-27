"""Dedicated test Gmail over IMAP (read) and SMTP (send, only called from the approval path).

Reading never changes the mailbox: INBOX is opened read-only and bodies are fetched with
BODY.PEEK, so nothing is marked as read. Standard library only.
"""
import imaplib
import re
import smtplib
from email import message_from_bytes, policy
from email.headerregistry import Address
from email.message import EmailMessage
from email.utils import getaddresses, make_msgid, parsedate_to_datetime

from .common import LOCAL_TZ, env

IMAP_HOST, IMAP_PORT = "imap.gmail.com", 993
SMTP_HOST, SMTP_PORT = "smtp.gmail.com", 465
BODY_LIMIT = 4000  # characters of body text handed to the model


def _credentials():
    user, password = env("GMAIL_ADDRESS"), (env("GMAIL_APP_PASSWORD") or "").replace(" ", "")
    if not user or not password:
        raise RuntimeError("GMAIL_ADDRESS or GMAIL_APP_PASSWORD is not set")
    return user, password


def open_inbox(factory=None):
    user, password = _credentials()
    conn = (factory or imaplib.IMAP4_SSL)(IMAP_HOST, IMAP_PORT)
    conn.login(user, password)
    conn.select("INBOX", readonly=True)
    return conn


def _local_date(value):
    try:
        return parsedate_to_datetime(value).astimezone(LOCAL_TZ).strftime("%Y-%m-%d %H:%M %Z")
    except (TypeError, ValueError):
        return value


def _sender(msg):
    name, addr = (getaddresses([str(msg.get("From", ""))]) or [("", "")])[0]
    return name, addr


def list_unread(limit=10, factory=None):
    """Sender, subject and date of the newest unread emails. No bodies (see router/rules.py)."""
    conn = open_inbox(factory)
    try:
        typ, data = conn.uid("SEARCH", None, "UNSEEN")
        n = max(1, min(int(limit), 25))
        own = (env("GMAIL_ADDRESS") or "").strip().lower()
        out = []
        # A few spare UIDs: Morgan's own messages are skipped. An approved reply goes to a
        # plus address of this inbox and comes back unread, so a briefing would list it as new mail.
        for uid in reversed((data[0] or b"").split()[-(n + 10):]):
            typ, parts = conn.uid("FETCH", uid, "(BODY.PEEK[HEADER.FIELDS (FROM SUBJECT DATE)])")
            raw = next((p[1] for p in parts if isinstance(p, tuple)), b"")
            msg = message_from_bytes(raw, policy=policy.default)
            name, addr = _sender(msg)
            if own and addr.lower() == own:
                continue
            out.append({"email_id": uid.decode(), "from_name": name, "from_address": addr,
                        "subject": str(msg.get("Subject", "")), "date": _local_date(msg.get("Date"))})
            if len(out) == n:
                break
        return out
    finally:
        conn.logout()


def _text_body(msg):
    part = msg.get_body(preferencelist=("plain", "html"))
    if part is None:
        return ""
    text = part.get_content()
    if part.get_content_type() == "text/html":
        text = re.sub(r"<[^>]+>", " ", text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def fetch_message(uid, factory=None):
    conn = open_inbox(factory)
    try:
        typ, parts = conn.uid("FETCH", str(uid).encode(), "(BODY.PEEK[])")
        raw = next((p[1] for p in parts if isinstance(p, tuple)), None)
        if not raw:
            raise LookupError(f"no email with id {uid}")
        return message_from_bytes(raw, policy=policy.default)
    finally:
        conn.logout()


def read_email(uid, factory=None):
    msg = fetch_message(uid, factory)
    name, addr = _sender(msg)
    body = _text_body(msg)
    return {"email_id": str(uid), "from_name": name, "from_address": addr, "to": str(msg.get("To", "")),
            "subject": str(msg.get("Subject", "")), "date": _local_date(msg.get("Date")),
            "body": body[:BODY_LIMIT], "body_truncated": len(body) > BODY_LIMIT}


def reply_headers(uid, factory=None):
    """Who a reply goes to and how it threads, taken from the original email."""
    msg = fetch_message(uid, factory)
    reply_to = getaddresses([str(msg.get("Reply-To", ""))]) if msg.get("Reply-To") else []
    name, addr = (reply_to[0] if reply_to else _sender(msg))
    subject = str(msg.get("Subject", ""))
    if not subject.lower().startswith("re:"):
        subject = "Re: " + subject
    message_id = str(msg.get("Message-ID", "")).strip()
    references = (str(msg.get("References", "")).strip() + " " + message_id).strip()
    return {"to_name": name, "to_address": addr, "subject": subject,
            "in_reply_to": message_id or None, "references": references or None}


def smtp_send(to_address, to_name, subject, body, in_reply_to=None, references=None, factory=None):
    """Send one email. Only approval.approve() calls this."""
    user, password = _credentials()
    msg = EmailMessage()
    msg["From"] = Address("Morgan Hale", addr_spec=user)
    msg["To"] = Address(to_name or "", addr_spec=to_address)
    msg["Subject"] = subject
    msg["Message-ID"] = make_msgid(domain=user.split("@")[-1])
    if in_reply_to:
        msg["In-Reply-To"] = in_reply_to
    if references:
        msg["References"] = references
    msg.set_content(body)
    with (factory or smtplib.SMTP_SSL)(SMTP_HOST, SMTP_PORT, timeout=30) as s:
        s.login(user, password)
        s.send_message(msg)
    return msg["Message-ID"]
