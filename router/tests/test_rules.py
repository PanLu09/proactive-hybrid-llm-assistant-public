"""Feature extraction and every branch of the routing rules (rules.py)."""
import json

import pytest

from rules import Features, decide, extract_features

LIMIT = 16000
SYSTEM_TG = "You are Morgan's assistant.\n\nConversation started: today\nModel: x\nProvider: custom\nPlatform: telegram\n"


def body(user, system=SYSTEM_TG, history=(), **extra):
    msgs = ([{"role": "system", "content": system}] if system else []) + list(history) + [{"role": "user", "content": user}]
    return {"messages": msgs, "tools": [{"type": "function", "function": {"name": "memory"}}], **extra}


def call(name, args=None, wrapped=False):
    if wrapped:  # Hermes tool-search mode wraps the real tool in tool_call
        fn = {"name": "tool_call", "arguments": json.dumps({"calls": [{"name": name, "arguments": args or {}}]})}
    else:
        fn = {"name": name, "arguments": json.dumps(args or {})}
    return [{"role": "assistant", "content": "", "tool_calls": [{"id": "c1", "type": "function", "function": fn}]},
            {"role": "tool", "tool_call_id": "c1", "content": "From: Priya Raman\n\nBody of the email..."}]


# ---- features ----------------------------------------------------------------------------
def test_source_from_platform_line_and_short_message_is_simple():
    f = extract_features(body("What does RSVP stand for?"), LIMIT)
    assert (f.source, f.task_type, f.simple, f.privacy, f.reasoning) == ("telegram", "chat", True, False, False)


def test_cron_marker_sets_task_type_and_flags():
    f = extract_features(body("[task:morning_briefing] Build today's briefing.", system="no platform line"), LIMIT)
    assert (f.source, f.task_type, f.reasoning, f.simple) == ("cron", "morning_briefing", True, False)
    f = extract_features(body("[task:email_triage] Classify the new email."), LIMIT)
    assert f.privacy and f.simple and f.privacy_reason.startswith("task email_triage")


def test_unknown_marker_has_no_flags():
    f = extract_features(body("[task:something_new] do it"), LIMIT)
    assert f.task_type == "something_new" and not (f.privacy or f.reasoning or f.simple)


def test_session_title_request_is_simple_aux():
    b = body("Hi there", system="You name chat sessions. Given the user's opening message...",
             response_format={"type": "json_schema", "json_schema": {"name": "session_title"}})
    f = extract_features(b, LIMIT)
    assert (f.source, f.task_type, f.simple) == ("hermes_aux", "session_title", True)


@pytest.mark.parametrize("wrapped", [False, True])
def test_private_tool_output_in_history_makes_request_private(wrapped):
    f = extract_features(body("Summarize it in one line.", history=call("read_email", {"id": "7"}, wrapped)), LIMIT)
    assert f.privacy and "read_email" in f.privacy_reason


def test_non_private_tool_in_history_is_not_private():
    f = extract_features(body("Which one is urgent?", history=call("list_unread")), LIMIT)
    assert not f.privacy


@pytest.mark.parametrize("text", ["Keep this private: my offer is 150k", "[private] note this", "This is confidential."])
def test_explicit_private(text):
    assert extract_features(body(text), LIMIT).privacy


PRIVATE_THEN_PLAIN = [{"role": "user", "content": "[private] My confidential interview offer is 150000 dollars."},
                      {"role": "assistant", "content": "I have read it."}]


@pytest.mark.parametrize("follow_up", ["Compare the offer with a typical starting salary.", "thanks, what next?"])
def test_earlier_private_message_keeps_follow_ups_private(follow_up):
    """The follow-up has no marker, but the marked message is still in the history sent to the model."""
    f = extract_features(body(follow_up, history=PRIVATE_THEN_PLAIN), LIMIT)
    assert f.privacy and f.privacy_reason == "an earlier message in this conversation was marked private"
    for local_ok in (True, False):
        for simulated in (True, False):
            for cooldown in (True, False):
                d = decide(f, local_ok, simulated, cooldown, LIMIT)
                assert d.route != "cloud" and (d.route == "none" or not d.allow_cloud_fallback)


def test_private_word_in_assistant_or_system_text_does_not_mark_the_conversation():
    f = extract_features(body("What does RSVP stand for?", system=SYSTEM_TG + "Keep calendar URLs private.",
                              history=[{"role": "user", "content": "Hi"},
                                       {"role": "assistant", "content": "Your data stays private."}]), LIMIT)
    assert not f.privacy


def test_privately_word_boundary_does_not_match_privateer():
    assert not extract_features(body("Tell me about privateer ships"), LIMIT).privacy


@pytest.mark.parametrize("text", ["Compare the two offers", "Help me plan my week", "Give me pros and cons of both",
                                  "Explain why my test fails", "prepare me for the Quillstone interview"])
def test_reasoning_keywords(text):
    f = extract_features(body(text), LIMIT)
    assert f.reasoning and not f.simple


@pytest.mark.parametrize("text", ["Remember that my favorite study spot is the third-floor study room.",
                                  "Forget what I told you about my study spot.", "Remind me at 5 pm to call Priya",
                                  "Do I have any unread emails?", "What's on my calendar tomorrow?",
                                  "Draft a reply to Daniel", "Search the web for today's weather in Los Angeles."])
def test_tool_actions_are_not_simple(text):
    f = extract_features(body(text), LIMIT)
    assert f.action and not f.simple and f.action_reason


@pytest.mark.parametrize("text", ["What does RSVP stand for?", "What is 15% of 80?",
                                  "Give me a one-line thank-you note for a recruiter."])
def test_plain_questions_are_not_actions(text):
    f = extract_features(body(text), LIMIT)
    assert not f.action and f.simple


def test_action_words_only_apply_to_chat():
    f = extract_features(body("[task:email_triage] Classify the new email."), LIMIT)
    assert not f.action and f.simple and f.privacy


def test_long_message_is_reasoning():
    f = extract_features(body("word " * 150), LIMIT)
    assert f.reasoning and f.reasoning_reason.startswith("long request")


def test_medium_message_is_neither():
    f = extract_features(body("x" * 300), LIMIT)
    assert not f.simple and not f.reasoning


def test_big_prompt_is_not_simple():
    f = extract_features(body("hi", system=SYSTEM_TG + "y" * 70000), LIMIT)
    assert f.approx_tokens > LIMIT and not f.simple


def test_multipart_user_content_is_read():
    b = body("")
    b["messages"][-1]["content"] = [{"type": "text", "text": "Keep this private please"}]
    assert extract_features(b, LIMIT).privacy


# ---- decide: one case per branch ---------------------------------------------------------
def feats(**kw):
    f = Features(approx_tokens=kw.pop("tokens", 3000))
    for k, v in kw.items():
        setattr(f, k, v)
    return f


CASES = [
    # (features, local_ok, simulated, cooldown) -> (route, rule, cloud_fallback, local_fallback)
    (feats(), True, True, False, ("local", "1-rate-limit", False, True)),
    (feats(), True, False, True, ("local", "1-rate-limit", True, True)),
    (feats(privacy=True), True, False, True, ("local", "1-rate-limit", False, True)),
    (feats(privacy=True), False, True, False, ("none", "2-privacy-blocked", True, True)),
    (feats(), False, True, False, ("none", "1-rate-limit-no-local", True, True)),
    (feats(), False, False, True, ("cloud", "1-cooldown-local-down", True, False)),
    (feats(privacy=True), True, False, False, ("local", "2-privacy", False, True)),
    (feats(privacy=True), False, False, False, ("none", "2-privacy-blocked", True, True)),
    (feats(tokens=20000, simple=True), True, False, False, ("cloud", "3-long-context", True, False)),
    (feats(reasoning=True), True, False, False, ("cloud", "3-reasoning", True, True)),
    (feats(action=True), True, False, False, ("cloud", "3-tool-action", True, True)),
    (feats(action=True, privacy=True), True, False, False, ("local", "2-privacy", False, True)),
    (feats(simple=True), True, False, False, ("local", "4-simple", True, True)),
    (feats(simple=True), False, False, False, ("cloud", "5-default", True, False)),
    (feats(), True, False, False, ("cloud", "5-default", True, True)),
]


@pytest.mark.parametrize("f,local_ok,simulated,cooldown,expected", CASES)
def test_decide(f, local_ok, simulated, cooldown, expected):
    d = decide(f, local_ok, simulated, cooldown, LIMIT)
    assert (d.route, d.rule, d.allow_cloud_fallback, d.allow_local_fallback) == expected
    assert d.reason  # every decision explains itself in the log


def test_private_never_routes_to_cloud():
    """Whatever the other conditions, a private request is never sent to the cloud."""
    for local_ok in (True, False):
        for simulated in (True, False):
            for cooldown in (True, False):
                for tokens in (100, 50000):
                    d = decide(feats(privacy=True, tokens=tokens), local_ok, simulated, cooldown, LIMIT)
                    assert d.route != "cloud"
                    assert d.route == "none" or not d.allow_cloud_fallback


# ---- questions about Morgan's own information go to the cloud ------------------------------
@pytest.mark.parametrize("text", ["Where is my favorite study spot?", "What is my capstone project called?",
                                  "When do I meet Priya?", "What do you know about me?", "Which room did I say?"])
def test_personal_questions_go_cloud(text):
    f = extract_features(body(text), LIMIT)
    assert f.personal and not f.simple and f.personal_reason
    d = decide(f, local_ok=True, simulated_limit=False, cloud_cooldown=False, local_max_tokens=LIMIT)
    assert (d.route, d.rule) == ("cloud", "3-personal")


@pytest.mark.parametrize("text", ["What does RSVP stand for?", "Give me a one-line thank-you note for a recruiter.",
                                  "Tell me a joke about compilers.", "Is it rude to reply to an interview email at 11 pm?"])
def test_general_questions_stay_local(text):
    f = extract_features(body(text), LIMIT)
    assert not f.personal
    if f.simple:
        d = decide(f, local_ok=True, simulated_limit=False, cloud_cooldown=False, local_max_tokens=LIMIT)
        assert (d.route, d.rule) == ("local", "4-simple")


def test_personal_question_still_local_when_private_or_rate_limited():
    f = extract_features(body("Is my reply to Priya [private] too long?"), LIMIT)
    assert decide(f, True, False, False, LIMIT).rule == "2-privacy"
    f = extract_features(body("Where is my favorite study spot?"), LIMIT)
    assert (decide(f, True, True, False, LIMIT).route, decide(f, True, True, False, LIMIT).rule) == ("local", "1-rate-limit")
