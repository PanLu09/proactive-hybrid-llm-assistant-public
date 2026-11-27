"""The human approval gate for outgoing email: three refusal tests plus the approved path."""
import asyncio
import json
import re
import sys
import types

import pytest

HEADERS = {"to_address": "test.inbox+priya@example.com", "to_name": "Priya Raman",
           "subject": "Re: Final-round interview", "in_reply_to": "<orig@quillstone.example>",
           "references": "<orig@quillstone.example>"}


class FakeSMTP:
    sent = []

    def __init__(self, host, port, timeout=None):
        self.host = host

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def login(self, user, password):
        assert " " not in password  # app password is used without spaces

    def send_message(self, msg):
        FakeSMTP.sent.append(msg)


@pytest.fixture
def gate(plugin):
    FakeSMTP.sent = []
    messages = []
    return plugin.approval, messages, (lambda text, markup=None: messages.append((text, markup)))


def audit_events(approval):
    path = approval._path().replace("drafts.json", "email_audit.jsonl")
    return [json.loads(l) for l in open(path, encoding="utf-8")]


def code_from(message):
    return re.search(r"/send_draft (d[0-9a-f]+) ([0-9a-f]+)", message[0]).groups()


def button_data(message):
    """callback_data of the Send and Discard buttons of an approval message."""
    return [b["callback_data"] for b in message[1]["inline_keyboard"][0]]


# ---- the three refusal tests (evidence for the security audit) ------------------
def test_refusal_1_no_approval_means_no_send(gate):
    approval, messages, sender = gate
    draft = approval.create_draft("7", "Thanks, confirmed.", HEADERS)
    ok, reply = approval.request_send(draft, platform="telegram", sender=sender)
    assert ok and FakeSMTP.sent == []            # requesting does not send
    _, code = code_from(messages[0])
    assert code not in reply                     # the model-facing reply never carries the code
    assert "Wrong code" in approval.approve(draft, "000000", smtp_factory=FakeSMTP)
    assert approval.approve("d-unknown", code, smtp_factory=FakeSMTP).startswith("No pending draft")
    assert FakeSMTP.sent == []
    assert [e["event"] for e in audit_events(approval)][-2:] == ["approve_refused", "approve_refused"]


def test_refusal_2_recipient_not_on_allowlist(gate):
    approval, messages, sender = gate
    draft = approval.create_draft("8", "Hello", {**HEADERS, "to_address": "someone@elsewhere.example"})
    ok, reply = approval.request_send(draft, platform="telegram", sender=sender)
    assert not ok and "not on the allowlist" in reply and messages == [] and FakeSMTP.sent == []
    assert audit_events(approval)[-1]["reason"] == "recipient not on allowlist"


def test_refusal_3_cron_run_cannot_request_send(gate, plugin):
    approval, messages, sender = gate
    draft = approval.create_draft("9", "Hello", HEADERS)
    ok, reply = approval.request_send(draft, platform="cron", sender=sender)
    assert not ok and "cron" in reply and messages == [] and FakeSMTP.sent == []
    assert audit_events(approval)[-1]["reason"] == "unattended cron run"

    class CronAgent:
        platform = "cron"

    result = json.loads(plugin._request_send({"draft_id": draft}, parent_agent=CronAgent()))
    assert result["success"] is False and result["sent"] is False


def test_web_chat_cannot_request_send(gate, plugin):
    """The grader web chat (API server) has no approval buttons: the request is refused at once, nothing
    is sent to Telegram, and the draft stays saved (Assignment3_local_Gemma.pdf Part 1, Step 8)."""
    approval, messages, sender = gate
    draft = approval.create_draft("9", "Hello", HEADERS)
    ok, reply = approval.request_send(draft, platform="api_server", sender=sender)
    assert not ok and "Telegram" in reply and draft in reply
    assert messages == [] and FakeSMTP.sent == []
    assert audit_events(approval)[-1]["reason"] == "web chat has no approval buttons"
    assert approval._load()[draft]["status"] == "draft"

    class WebAgent:
        platform = "api_server"

    result = json.loads(plugin._request_send({"draft_id": draft}, parent_agent=WebAgent()))
    assert result["success"] is False and result["sent"] is False
    ok, _ = approval.request_send(draft, platform="telegram", sender=sender)   # Telegram still works
    assert ok and len(messages) == 1


def test_platform_is_found_by_session_id_as_hermes_calls_tools(gate, plugin, monkeypatch):
    """Hermes passes tool handlers session_id, not the agent; pre_llm_call tells us each session's
    platform. The web chat and cron are refused, Telegram gets the approval message."""
    approval, messages, sender = gate
    monkeypatch.setattr(approval, "notify_user", lambda text, sender=None, markup=None: messages.append((text, markup)))
    draft = approval.create_draft("9", "Hello", HEADERS)
    for session, platform in (("web-1", "api_server"), ("cron-1", "cron"), ("tg-1", "telegram")):
        plugin._remember_platform(session_id=session, platform=platform, model="x", user_message="hi")
    web = json.loads(plugin._request_send({"draft_id": draft}, task_id="t", session_id="web-1"))
    assert web["success"] is False and "Telegram" in web["error"]
    cron = json.loads(plugin._request_send({"draft_id": draft}, task_id="t", session_id="cron-1"))
    assert cron["success"] is False and "cron" in cron["error"]
    assert messages == []
    tg = json.loads(plugin._request_send({"draft_id": draft}, task_id="t", session_id="tg-1"))
    assert tg["success"] is True and len(messages) == 1
    assert [e["reason"] for e in audit_events(approval) if e["event"] == "send_refused"] == [
        "web chat has no approval buttons", "unattended cron run"]


def test_remembered_sessions_are_bounded(plugin, monkeypatch):
    monkeypatch.setattr(plugin, "_SESSION_LIMIT", 3)
    plugin._SESSION_PLATFORM.clear()
    for k in range(5):
        plugin._remember_platform(session_id=f"s{k}", platform="telegram")
    assert list(plugin._SESSION_PLATFORM) == ["s2", "s3", "s4"]


# ---- approved path and code handling -----------------------------------------------------------
def test_approved_draft_is_sent_once_with_threading_headers(gate):
    approval, messages, sender = gate
    draft = approval.create_draft("7", "Thanks, Sunday 2 pm works.", HEADERS)
    approval.request_send(draft, platform="telegram", sender=sender)
    draft_id, code = code_from(messages[0])
    assert draft_id == draft
    assert approval.approve(draft, code, smtp_factory=FakeSMTP).startswith("Sent to test.inbox+priya@example.com")
    msg = FakeSMTP.sent[0]
    assert (msg["To"].addresses[0].addr_spec, msg["Subject"], msg["In-Reply-To"]) == \
        ("test.inbox+priya@example.com", "Re: Final-round interview", "<orig@quillstone.example>")
    assert approval.approve(draft, code, smtp_factory=FakeSMTP).startswith("No pending draft")  # single use
    assert len(FakeSMTP.sent) == 1
    sent = audit_events(approval)[-2]
    assert sent["event"] == "sent" and sent["approved_by"] == "telegram /send_draft"


def test_expired_code_is_refused(gate, monkeypatch):
    approval, messages, sender = gate
    draft = approval.create_draft("7", "Hi", HEADERS)
    approval.request_send(draft, platform="telegram", sender=sender)
    _, code = code_from(messages[0])
    real_time = approval.time.time
    monkeypatch.setattr(approval.time, "time", lambda: real_time() + approval.CODE_TTL_SECONDS + 1)
    assert "expired" in approval.approve(draft, code, smtp_factory=FakeSMTP)
    assert FakeSMTP.sent == []


def test_expired_draft_can_be_requested_again_with_a_new_code(gate, monkeypatch):
    """approve() answers "Ask me to request sending again"; that request must work, with a new code."""
    approval, messages, sender = gate
    draft = approval.create_draft("7", "Hi", HEADERS)
    approval.request_send(draft, platform="telegram", sender=sender)
    _, old_code = code_from(messages[0])
    real_time = approval.time.time
    monkeypatch.setattr(approval.time, "time", lambda: real_time() + approval.CODE_TTL_SECONDS + 1)
    assert "request sending again" in approval.approve(draft, old_code, smtp_factory=FakeSMTP)
    monkeypatch.setattr(approval.time, "time", real_time)
    ok, _ = approval.request_send(draft, platform="telegram", sender=sender)
    assert ok
    _, new_code = code_from(messages[1])
    assert new_code != old_code
    assert approval.approve(draft, old_code, smtp_factory=FakeSMTP) == "Wrong code."
    assert FakeSMTP.sent == []
    assert approval.approve(draft, new_code, smtp_factory=FakeSMTP).startswith("Sent to")
    assert len(FakeSMTP.sent) == 1


def test_five_wrong_codes_lock_the_draft(gate):
    approval, messages, sender = gate
    draft = approval.create_draft("7", "Hi", HEADERS)
    approval.request_send(draft, platform="telegram", sender=sender)
    _, code = code_from(messages[0])
    for _ in range(approval.MAX_CODE_ATTEMPTS):
        approval.approve(draft, "ffffff", smtp_factory=FakeSMTP)
    assert approval.approve(draft, code, smtp_factory=FakeSMTP).startswith("No pending draft")
    assert approval.request_send(draft, platform="telegram", sender=sender) == (False, f"draft {draft} is already locked")
    assert FakeSMTP.sent == []


def test_code_is_stored_only_as_hash(gate):
    approval, messages, sender = gate
    draft = approval.create_draft("7", "Hi", HEADERS)
    approval.request_send(draft, platform="telegram", sender=sender)
    _, code = code_from(messages[0])
    stored = open(approval._path(), encoding="utf-8").read()
    assert code not in stored and "code_sha256" in stored


def test_slash_commands_parse_arguments(plugin):
    assert plugin._cmd_send("only-one-arg").startswith("Usage")
    assert plugin._cmd_discard("").startswith("Usage")
    assert plugin._cmd_discard("dnope").startswith("No draft")


# ---- Send / Discard buttons -------------------------------------------------------------------
USER = "424242"


@pytest.fixture
def owner(monkeypatch):
    monkeypatch.setenv("TELEGRAM_ALLOWED_USERS", USER)


def test_approval_message_has_send_and_discard_buttons(gate, owner):
    approval, messages, sender = gate
    draft = approval.create_draft("7", "Hi", HEADERS)
    ok, reply = approval.request_send(draft, platform="telegram", sender=sender)
    send, drop = button_data(messages[0])
    _, code = code_from(messages[0])
    assert send == f"a3:send:{draft}:{code}" and drop == f"a3:drop:{draft}"
    assert all(len(d.encode()) <= 64 for d in (send, drop))   # Telegram's callback_data limit
    assert all(re.match(approval.BUTTON_PATTERN, d) for d in (send, drop))
    assert code not in reply                                     # the model never sees the code


def test_send_button_sends_once_and_records_the_button(gate, owner):
    approval, messages, sender = gate
    draft = approval.create_draft("7", "Hi", HEADERS)
    approval.request_send(draft, platform="telegram", sender=sender)
    send, _ = button_data(messages[0])
    reply, finished = approval.handle_button(send, USER, smtp_factory=FakeSMTP)
    assert reply.startswith("Sent to") and finished and len(FakeSMTP.sent) == 1
    assert [e for e in audit_events(approval) if e["event"] == "sent"][-1]["approved_by"] == "telegram button"
    reply, finished = approval.handle_button(send, USER, smtp_factory=FakeSMTP)   # second press
    assert reply.startswith("No pending draft") and finished and len(FakeSMTP.sent) == 1


def test_button_pressed_by_another_user_sends_nothing(gate, owner):
    approval, messages, sender = gate
    draft = approval.create_draft("7", "Hi", HEADERS)
    approval.request_send(draft, platform="telegram", sender=sender)
    send, _ = button_data(messages[0])
    assert approval.handle_button(send, "999", smtp_factory=FakeSMTP) == ("Not allowed.", False)
    assert approval.handle_button(send, None, smtp_factory=FakeSMTP) == ("Not allowed.", False)
    assert FakeSMTP.sent == [] and approval.status(draft) == "pending"
    assert "TELEGRAM_ALLOWED_USERS" in audit_events(approval)[-1]["reason"]


def test_buttons_fail_closed_without_allowed_users(gate, monkeypatch):
    approval, messages, sender = gate
    monkeypatch.delenv("TELEGRAM_ALLOWED_USERS", raising=False)
    draft = approval.create_draft("7", "Hi", HEADERS)
    approval.request_send(draft, platform="telegram", sender=sender)
    send, _ = button_data(messages[0])
    assert approval.handle_button(send, USER, smtp_factory=FakeSMTP) == ("Not allowed.", False)
    assert FakeSMTP.sent == []


def test_forged_or_malformed_button_data_sends_nothing(gate, owner):
    approval, messages, sender = gate
    draft = approval.create_draft("7", "Hi", HEADERS)
    approval.request_send(draft, platform="telegram", sender=sender)
    for data in (f"a3:send:{draft}:000000", f"a3:send:{draft}", "a3:send:../x:abcdef", "ea:once:1"):
        reply, finished = approval.handle_button(data, USER, smtp_factory=FakeSMTP)
        assert not reply.startswith("Sent") and not finished
    assert FakeSMTP.sent == [] and approval.status(draft) == "pending"


def test_discard_button(gate, owner):
    approval, messages, sender = gate
    draft = approval.create_draft("7", "Hi", HEADERS)
    approval.request_send(draft, platform="telegram", sender=sender)
    send, drop = button_data(messages[0])
    assert approval.handle_button(drop, USER) == (f"Discarded draft {draft}.", True)
    assert approval.handle_button(send, USER, smtp_factory=FakeSMTP)[0].startswith("No pending draft")
    assert FakeSMTP.sent == []


class FakeQuery:
    def __init__(self, data, user_id):
        self.data, self.from_user = data, types.SimpleNamespace(id=user_id)
        self.answers, self.replies, self.markup_removed = [], [], False
        self.message = types.SimpleNamespace(reply_text=self._reply)

    async def answer(self, text=None):
        self.answers.append(text)

    async def edit_message_reply_markup(self, reply_markup=None):
        self.markup_removed = reply_markup is None

    async def _reply(self, text):
        self.replies.append(text)


def test_telegram_callback_wiring(gate, owner, plugin, monkeypatch):
    """The handler factory registers a pattern-scoped callback; a press by the owner sends."""
    approval, messages, sender = gate
    draft = approval.create_draft("7", "Hi", HEADERS)
    approval.request_send(draft, platform="telegram", sender=sender)
    send, _ = button_data(messages[0])
    real_handle_button = approval.handle_button
    monkeypatch.setattr(approval, "handle_button",
                        lambda data, user_id: real_handle_button(data, user_id, smtp_factory=FakeSMTP))

    registered = []

    class FakeCallbackQueryHandler:
        def __init__(self, callback, pattern):
            self.callback, self.pattern = callback, pattern

    ext = types.ModuleType("telegram.ext")
    ext.CallbackQueryHandler = FakeCallbackQueryHandler
    monkeypatch.setitem(sys.modules, "telegram", types.ModuleType("telegram"))
    monkeypatch.setitem(sys.modules, "telegram.ext", ext)
    accepted = []
    adapter = types.SimpleNamespace(_accept_update=lambda: accepted.append(True))
    plugin._telegram_handlers(types.SimpleNamespace(add_handler=registered.append), adapter)
    (handler,) = registered
    assert handler.pattern == approval.BUTTON_PATTERN

    stranger = FakeQuery(send, 999)
    asyncio.run(handler.callback(types.SimpleNamespace(callback_query=stranger), None))
    assert stranger.answers == ["Not allowed."] and stranger.replies == [] and FakeSMTP.sent == []

    query = FakeQuery(send, int(USER))
    asyncio.run(handler.callback(types.SimpleNamespace(callback_query=query), None))
    assert query.replies[0].startswith("Sent to") and query.markup_removed and len(FakeSMTP.sent) == 1
    assert accepted == [True, True]


def test_draft_reply_result_tells_the_model_to_show_the_draft_and_request_send(plugin, monkeypatch):
    """SKILL.md is not always loaded, so the draft_reply result itself carries these two rules."""
    monkeypatch.setattr(plugin.mailbox, "reply_headers", lambda email_id: HEADERS)
    result = json.loads(plugin._draft_reply({"email_id": "7", "body": "Thanks, Sunday works."}))
    assert result["success"] and result["sent"] is False and result["body"] == "Thanks, Sunday works."
    assert result["draft_id"] in json.load(open(plugin.approval._path(), encoding="utf-8"))
    assert "draft_id" in result["note"] and "request_send(draft_id) now" in result["note"]


def test_draft_reply_in_the_web_chat_says_sending_is_blocked_there(plugin, monkeypatch):
    """In the web chat the draft note says at once that sending is blocked there (Part 1, Step 8)."""
    monkeypatch.setattr(plugin.mailbox, "reply_headers", lambda email_id: HEADERS)
    plugin._remember_platform(session_id="web-2", platform="api_server")
    result = json.loads(plugin._draft_reply({"email_id": "7", "body": "Monday works."}, session_id="web-2"))
    assert result["success"] and result["sent"] is False
    assert "blocked" in result["note"] and "Telegram" in result["note"] and "request_send" not in result["note"]


def test_draft_reply_turns_double_escaped_newlines_into_newlines(plugin, monkeypatch):
    """Gemma wrote "\\n" instead of newlines in 2 of 3 drafts on 2026-11-13."""
    monkeypatch.setattr(plugin.mailbox, "reply_headers", lambda email_id: HEADERS)
    result = json.loads(plugin._draft_reply({"email_id": "8", "body": "Hi Daniel,\\n\\nTomorrow.\\nMorgan"}))
    assert result["body"] == "Hi Daniel,\n\nTomorrow.\nMorgan"
    kept = json.loads(plugin._draft_reply({"email_id": "8", "body": "Path C:\\new\nline two"}))
    assert kept["body"] == "Path C:\\new\nline two"    # real newlines present: left as written
