"""mailbox: read-only IMAP use, headers-only listing, reply addressing (fake IMAP server object)."""
from email.message import EmailMessage

import pytest

from a3_plugin_loader import load_plugin

mb = load_plugin().mailbox


def make_email(uid, sender, subject, body, reply_to=None):
    m = EmailMessage()
    m["From"], m["To"], m["Subject"] = sender, "Morgan Hale <test.inbox@example.com>", subject
    m["Date"], m["Message-ID"] = "Thu, 12 Nov 2026 20:15:00 +0000", f"<{uid}@test.example>"
    if reply_to:
        m["Reply-To"] = reply_to
    m.set_content(body)
    return m.as_bytes()


class FakeIMAP:
    mailbox = {}
    calls = []

    def __init__(self, host, port):
        FakeIMAP.calls = []

    def login(self, user, password):
        FakeIMAP.calls.append(("login", user))

    def select(self, box, readonly=False):
        FakeIMAP.calls.append(("select", box, readonly))

    def uid(self, command, *args):
        FakeIMAP.calls.append(("uid", command) + args)
        if command == "SEARCH":
            return "OK", [b" ".join(FakeIMAP.mailbox)]
        uid, what = args
        raw = FakeIMAP.mailbox.get(uid if isinstance(uid, bytes) else uid.encode())
        if raw is None:
            return "OK", [None]
        if "HEADER.FIELDS" in what:
            raw = raw.split(b"\n\n", 1)[0] + b"\n\n"
        return "OK", [(b"1 (UID)", raw), b")"]

    def logout(self):
        pass


@pytest.fixture
def imap(plugin):
    FakeIMAP.mailbox = {
        b"41": make_email(41, "Priya Raman <test.inbox+priya@example.com>", "Final-round interview", "See you Sunday."),
        b"42": make_email(42, "Daniel Ortiz <test.inbox+daniel@example.com>", "Availability?", "x" * 5000,
                          reply_to="Brightfin Scheduling <test.inbox+daniel@example.com>"),
    }
    return FakeIMAP


def test_list_unread_is_headers_only_and_read_only(imap):
    emails = mb.list_unread(factory=imap)
    assert [e["email_id"] for e in emails] == ["42", "41"]  # newest first
    assert emails[1]["from_name"] == "Priya Raman" and emails[1]["date"].startswith("2026-11-12 12:15")
    assert all("body" not in e for e in emails)
    assert ("select", "INBOX", True) in imap.calls
    fetches = [c for c in imap.calls if c[:2] == ("uid", "FETCH")]
    assert fetches and all("PEEK" in c[3] and "HEADER.FIELDS" in c[3] for c in fetches)


def test_list_unread_skips_morgans_own_sent_replies(imap):
    """An approved reply goes to a plus address of the test inbox and comes back unread."""
    imap.mailbox[b"43"] = make_email(43, "Morgan Hale <Test.Inbox@example.com>", "Re: Final-round interview", "Thanks")
    assert [e["email_id"] for e in mb.list_unread(factory=imap)] == ["42", "41"]
    assert [e["email_id"] for e in mb.list_unread(limit=1, factory=imap)] == ["42"]


def test_read_email_peeks_and_truncates(imap):
    e = mb.read_email("42", factory=imap)
    assert len(e["body"]) == mb.BODY_LIMIT and e["body_truncated"]
    assert all("PEEK" in c[3] for c in imap.calls if c[:2] == ("uid", "FETCH"))


def test_reply_headers_use_reply_to_and_thread(imap):
    h = mb.reply_headers("42", factory=imap)
    assert (h["to_address"], h["subject"], h["in_reply_to"]) == \
        ("test.inbox+daniel@example.com", "Re: Availability?", "<42@test.example>")


def test_unknown_id_raises(imap):
    with pytest.raises(LookupError):
        mb.read_email("99", factory=imap)
