"""End-to-end: the router between a fake NIM and a fake Ollama (app.py)."""
import json
import socket
import struct

from conftest import CLOUD_MODEL, LOCAL_MODEL, TOOLS, sse, sse_text, sse_tool_call
from providers import Inspector

TG = {"role": "system", "content": "You are Morgan's assistant.\nPlatform: telegram\n"}


def user(text):
    return [TG, {"role": "user", "content": text}]


def answer(data, stream=True):
    insp = Inspector(stream, ["memory"])
    insp.feed(data)
    insp.close()
    return insp.text


def read_email_history(question):
    return [TG, {"role": "user", "content": "Read Priya's email"},
            {"role": "assistant", "content": "", "tool_calls": [
                {"id": "c1", "type": "function", "function": {"name": "read_email", "arguments": "{\"id\": \"7\"}"}}]},
            {"role": "tool", "tool_call_id": "c1", "content": "Hi Morgan, the final round is confirmed..."},
            {"role": "user", "content": question}]


def test_short_message_goes_local_with_thinking_off(harness):
    harness.local.reply = (200, sse_text("Répondez s'il vous plaît.", LOCAL_MODEL), {})
    status, data = harness.chat(user("What does RSVP stand for?"))
    assert status == 200 and answer(data) == "Répondez s'il vous plaît."
    sent = harness.local.posts()[-1][2]
    assert sent["model"] == LOCAL_MODEL and sent["reasoning_effort"] == "none"
    log = harness.last_log()
    assert (log["route"], log["rule"], log["status"], log["source"]) == ("local", "4-simple", "ok", "telegram")
    assert not harness.cloud.posts()


def test_reasoning_goes_cloud_with_key_and_streams(harness):
    harness.cloud.reply = (200, sse_text("Here is a plan.", CLOUD_MODEL), {})
    status, data = harness.chat(user("Help me plan my week around the two interviews"))
    assert status == 200 and answer(data) == "Here is a plan."
    path, headers, sent = harness.cloud.posts()[-1]
    assert headers["Authorization"] == "Bearer test-key" and sent["model"] == CLOUD_MODEL
    log = harness.last_log()
    assert (log["route"], log["rule"], log["model"], log["status"]) == ("cloud", "3-reasoning", CLOUD_MODEL, "ok")
    assert log["usage"]["completion_tokens"] == 3 and log["attempts"][0]["first_byte_ms"] >= 0


def test_simulated_rate_limit_sends_reasoning_task_local(harness, tmp_path):
    open(harness.cfg.flag, "w").write("on")
    harness.local.reply = (200, sse_text("Local plan.", LOCAL_MODEL), {})
    harness.chat(user("Help me plan my week"))
    log = harness.last_log()
    assert (log["route"], log["rule"], log["simulated"]) == ("local", "1-rate-limit", True)
    assert not harness.cloud.posts()


def test_real_429_falls_back_local_then_cooldown_routes_local(harness):
    harness.cloud.reply = (429, b'{"error": "rate limited"}', {"Retry-After": "30"})
    harness.local.reply = (200, sse_text("Local answer.", LOCAL_MODEL), {})
    status, data = harness.chat(user("Compare the two offers"))
    assert status == 200 and answer(data) == "Local answer."
    log = harness.last_log()
    assert (log["route"], log["fallback_from"], log["attempts"][0]["http_status"]) == ("local", "cloud", 429)
    assert log["attempts"][0]["cooldown_s"] == 30.0
    harness.chat(user("Compare the two offers again"))
    log = harness.last_log()
    assert (log["route"], log["rule"]) == ("local", "1-rate-limit")
    assert len(harness.cloud.posts()) == 1  # the cooldown kept the second request off the cloud


def test_memory_request_goes_cloud_not_local(harness):
    harness.cloud.reply = (200, sse_tool_call("memory", {"action": "add", "content": "study spot: room 3"}, CLOUD_MODEL), {})
    harness.chat(user("Remember that my favorite study spot is room 3."))
    log = harness.last_log()
    assert (log["route"], log["rule"], log["answer"]["tool_calls"]) == ("cloud", "3-tool-action", 1)
    assert not harness.local.posts()


def test_private_with_local_down_is_blocked_not_sent_to_cloud(harness):
    harness.local.models = []  # Ollama up but the model is missing
    status, data = harness.chat(read_email_history("Summarize it in one line"))
    assert status == 200 and "never sent to the cloud" in answer(data)
    log = harness.last_log()
    assert (log["route"], log["rule"], log["status"]) == ("none", "2-privacy-blocked", "blocked")
    assert not harness.cloud.posts() and not harness.local.posts()


def test_private_goes_local(harness):
    harness.local.reply = (200, sse_text("Final round confirmed.", LOCAL_MODEL), {})
    harness.chat(read_email_history("Summarize it in one line"))
    log = harness.last_log()
    assert (log["route"], log["rule"]) == ("local", "2-privacy") and "read_email" in log["features"]["privacy_reason"]
    assert not harness.cloud.posts()


def test_leaked_tool_call_falls_back_to_cloud(harness):
    harness.local.reply = (200, sse_text('memory{operations:[{action:<|"|>add<|"|>}]}', LOCAL_MODEL), {})
    harness.cloud.reply = (200, sse_text("12.", CLOUD_MODEL), {})
    status, data = harness.chat(user("What is 15% of 80?"))
    assert answer(data) == "12."  # Hermes never sees Gemma's broken output
    log = harness.last_log()
    assert (log["route"], log["fallback_from"]) == ("cloud", "local")
    assert "plain text" in log["attempts"][0]["error"]


def test_leaked_tool_call_on_private_task_is_not_retried_on_cloud(harness):
    harness.local.reply = (200, sse_text('memory{operations:[]}', LOCAL_MODEL), {})
    status, data = harness.chat(read_email_history("Save the date to memory"))
    assert "was not sent to the cloud" in answer(data)
    log = harness.last_log()
    assert (log["status"], log["route"]) == ("failed", "none") and not harness.cloud.posts()


def test_error_inside_cloud_stream_is_retried_then_falls_back_local(harness):
    """An error event inside a 200 stream is a failed answer: retried once, then local."""
    harness.cloud.reply = (200, sse({"choices": [{"index": 0, "delta": {"content": "Par"}}]},
                                    {"error": {"message": "overloaded"}}), {})
    harness.local.reply = (200, sse_text("Local plan.", LOCAL_MODEL), {})
    status, data = harness.chat(user("Help me plan my week"))
    assert answer(data) == "Local plan." and b"Par" not in data       # the broken part never reached Hermes
    log = harness.last_log()
    assert [(a["route"], a["status"]) for a in log["attempts"]] == [("cloud", "error"), ("cloud", "error"), ("local", "ok")]
    assert "overloaded" in log["attempts"][0]["error"] and (log["route"], log["fallback_from"]) == ("local", "cloud")
    assert not harness.router.cooldown.active()                         # a bad answer is not a rate limit


def test_cloud_unreachable_falls_back_local(harness):
    harness.cloud.close()
    harness.local.reply = (200, sse_text("Local.", LOCAL_MODEL), {})
    harness.chat(user("Help me plan my week"))
    log = harness.last_log()
    assert (log["route"], log["fallback_from"]) == ("local", "cloud") and "Error" in log["attempts"][0]["error"]


def test_non_stream_request_works_both_ways(harness):
    harness.local.reply = (200, json.dumps({"choices": [{"message": {"content": "Ok"}, "finish_reason": "stop"}]}).encode(), {})
    status, data = harness.chat(user("hi"), stream=False)
    assert status == 200 and json.loads(data)["choices"][0]["message"]["content"] == "Ok"


def test_get_models_forwarded_and_probes_404(harness):
    status, data = harness.get("/v1/models")
    assert status == 200 and json.loads(data)["data"][0]["id"] == CLOUD_MODEL
    assert harness.get("/props")[0] == 404
    assert harness.cloud.requests[-1][1]["Authorization"] == "Bearer test-key"


def test_client_hanging_up_mid_stream_does_not_trip_the_cloud_cooldown(harness):
    """Hermes closing the connection (an interrupted turn, a killed CLI) is not a cloud failure.
    On 2026-11-13 it tripped the cooldown and the next minute was routed local as 1-rate-limit."""
    piece = b"data: " + json.dumps({"choices": [{"index": 0, "delta": {"content": "word "}}]}).encode() + b"\n\n"
    harness.cloud.reply = (200, [piece] * 40, {})  # about 2 seconds of streaming
    body = json.dumps({"model": CLOUD_MODEL, "messages": user("Help me plan my week"), "stream": True,
                       "tools": TOOLS}).encode()
    s = socket.create_connection(("127.0.0.1", harness.port), timeout=5)
    s.sendall(b"POST /v1/chat/completions HTTP/1.1\r\nHost: router\r\nContent-Type: application/json\r\n"
              b"Content-Length: %d\r\n\r\n" % len(body) + body)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
    s.close()          # hang up with a reset, like a killed process, while the router reads the answer
    log = harness.last_log()
    assert (log["route"], log["status"]) == ("cloud", "client_closed")
    assert "cooldown_s" not in log["attempts"][0] and len(log["attempts"]) == 1   # no retry on local
    assert not harness.router.cooldown.active()
    harness.cloud.reply = (200, sse_text("Here is a plan.", CLOUD_MODEL), {})
    harness.chat(user("Help me plan my week"))
    nxt = harness.last_log()
    assert (nxt["route"], nxt["rule"], nxt["status"]) == ("cloud", "3-reasoning", "ok")


def test_cloud_requests_carry_the_output_cap(harness):
    """Hermes sends no max_tokens; the router adds one so a runaway cannot run for 43 minutes."""
    harness.cloud.reply = (200, sse_text("Here is a plan.", CLOUD_MODEL), {})
    harness.chat(user("Help me plan my week"))
    assert harness.cloud.posts()[-1][2]["max_tokens"] == 16384
    assert harness.last_log()["attempts"][0]["max_tokens"] == 16384
    harness.local.reply = (200, sse_text("Ok.", LOCAL_MODEL), {})
    harness.chat(user("What does RSVP stand for?"))
    assert "max_tokens" not in harness.local.posts()[-1][2]   # the local request is left alone


REASONING_ONLY = sse({"model": CLOUD_MODEL, "choices": [{"index": 0, "delta": {"reasoning_content": "\u0444\u0438. function"}}]},
                     {"model": CLOUD_MODEL, "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]},
                     {"model": CLOUD_MODEL, "choices": [], "usage": {"prompt_tokens": 9000, "completion_tokens": 8}})


def test_empty_cloud_answer_is_asked_for_once_more(harness):
    """The 2026-11-13 garbled briefing: no content, 8 tokens of reasoning. Hermes would have sent
    the reasoning as the reply; the router never passes it on and asks the cloud again."""
    harness.cloud.queue = [(200, REASONING_ONLY, {})]
    harness.cloud.reply = (200, sse_text("Today: team meeting at 15:00.", CLOUD_MODEL), {})
    status, data = harness.chat(user("Help me plan my week"))
    assert answer(data) == "Today: team meeting at 15:00." and "\u0444\u0438".encode() not in data
    log = harness.last_log()
    assert [(a["route"], a["status"]) for a in log["attempts"]] == [("cloud", "error"), ("cloud", "ok")]
    assert "empty answer" in log["attempts"][0]["error"] and log["attempts"][0]["usage"]["completion_tokens"] == 8
    assert (log["route"], log["status"], log["fallback_from"]) == ("cloud", "ok", None)
    assert len(harness.cloud.posts()) == 2 and not harness.local.posts()


def test_cloud_only_task_with_two_empty_answers_gets_a_message_not_garbage(harness):
    """Long context cannot go local: after two empty answers Hermes gets a clear message."""
    harness.cloud.reply = (200, REASONING_ONLY, {})
    status, data = harness.chat(user("Summarize this: " + "word " * 20000))
    assert "Neither model could complete this request" in answer(data) and "\u0444\u0438".encode() not in data
    log = harness.last_log()
    assert log["rule"] == "3-long-context" and log["status"] == "failed" and len(harness.cloud.posts()) == 2
    assert not harness.local.posts()


def test_cloud_http_error_is_not_retried_on_the_cloud(harness):
    """A 503 trips the cooldown and goes local at once; only a bad 200 answer is asked for again."""
    harness.cloud.reply = (503, b'{"error": "unavailable"}', {})
    harness.local.reply = (200, sse_text("Local.", LOCAL_MODEL), {})
    harness.chat(user("Help me plan my week"))
    log = harness.last_log()
    assert [a["route"] for a in log["attempts"]] == ["cloud", "local"] and len(harness.cloud.posts()) == 1


# ---- two cloud models, primary (Ultra) then fallback (Lightning), then local -------------
import time  # noqa: E402

from conftest import FALLBACK_MODEL  # noqa: E402

OVERLOADED = (503, b'{"message":"Service temporarily overloaded","type":"Service Unavailable","code":503}', {})


def tiers(log):
    return [(a["route"], a.get("tier"), a.get("status") or ("skipped" if a.get("skipped") else a.get("http_status")))
            for a in log["attempts"]]


def models_called(upstream):
    return [r[2]["model"] for r in upstream.posts()]


def test_normal_primary_answer_is_unchanged_with_a_fallback_configured(harness):
    harness.cfg.cloud_fallback_model = FALLBACK_MODEL
    harness.cloud.reply = (200, sse_text("Here is a plan.", CLOUD_MODEL), {})
    status, data = harness.chat(user("Help me plan my week"))
    assert answer(data) == "Here is a plan."
    log = harness.last_log()
    assert tiers(log) == [("cloud", "primary", "ok")] and log["model"] == CLOUD_MODEL
    assert "model_fallback_from" not in log and log["attempts"][0]["first_output_ms"] >= 0
    assert models_called(harness.cloud) == [CLOUD_MODEL]


def test_overloaded_primary_goes_to_the_fallback_model_and_is_then_skipped(harness):
    """The 2026-11-13 afternoon: Ultra answered 503 "Service temporarily overloaded", Lightning was fine."""
    harness.cfg.cloud_fallback_model = FALLBACK_MODEL
    harness.cloud.by_model = {CLOUD_MODEL: OVERLOADED,
                              FALLBACK_MODEL: (200, sse_text("Plan from Lightning.", FALLBACK_MODEL), {})}
    status, data = harness.chat(user("Help me plan my week"))
    assert answer(data) == "Plan from Lightning."
    log = harness.last_log()
    assert tiers(log) == [("cloud", "primary", 503), ("cloud", "fallback", "ok")]
    assert (log["route"], log["rule"], log["status"], log["fallback_from"]) == ("cloud", "3-reasoning", "ok", None)
    assert (log["model"], log["model_fallback_from"]) == (FALLBACK_MODEL, CLOUD_MODEL)
    assert log["attempts"][0]["primary_cooldown_s"] == 600.0 and "cooldown_s" not in log["attempts"][0]
    assert harness.router.primary_cooldown.active() and not harness.router.cooldown.active()
    assert not harness.local.posts()                       # the cloud as a whole still works: no local fallback

    harness.chat(user("Help me plan my week"))             # ten minutes of Lightning: Ultra is not asked again
    nxt = harness.last_log()
    assert tiers(nxt) == [("cloud", "primary", "skipped"), ("cloud", "fallback", "ok")]
    assert "cooldown" in nxt["attempts"][0]["skipped"] and nxt["rule"] == "3-reasoning"
    assert models_called(harness.cloud) == [CLOUD_MODEL, FALLBACK_MODEL, FALLBACK_MODEL]


def test_primary_with_no_output_in_time_goes_to_the_fallback_model(harness):
    """Overloaded Ultra sends headers and an empty chunk at once, but its first token after 27-44 s."""
    harness.cfg.cloud_fallback_model, harness.cfg.primary_first_output_s = FALLBACK_MODEL, 0.3
    harness.cloud.stall = {CLOUD_MODEL: 3.0}
    harness.cloud.by_model = {CLOUD_MODEL: (200, sse_text("Late answer from Ultra.", CLOUD_MODEL), {}),
                              FALLBACK_MODEL: (200, sse_text("Fast answer.", FALLBACK_MODEL), {})}
    t0 = time.time()
    status, data = harness.chat(user("Help me plan my week"))
    assert answer(data) == "Fast answer." and time.time() - t0 < 2.0
    log = harness.last_log()
    first = log["attempts"][0]
    assert tiers(log) == [("cloud", "primary", 200), ("cloud", "fallback", "ok")]
    assert "no model output within 0.3 s" in first["error"] and first["primary_cooldown_s"] == 600.0
    assert first["first_byte_ms"] < 300 and "first_output_ms" not in first      # the empty chunk is not output
    assert harness.router.primary_cooldown.active() and not harness.router.cooldown.active()


def test_non_streamed_request_has_no_first_output_deadline(harness):
    """A non-streamed answer arrives all at once, so the deadline would cut off normal long answers."""
    harness.cfg.cloud_fallback_model, harness.cfg.primary_first_output_s = FALLBACK_MODEL, 0.3
    harness.cloud.stall = {CLOUD_MODEL: 0.8}
    harness.cloud.reply = (200, json.dumps({"choices": [{"message": {"content": "Plan."}, "finish_reason": "stop"}]}).encode(), {})
    status, data = harness.chat(user("Help me plan my week"), stream=False)
    assert answer(data, stream=False) == "Plan."
    assert harness.last_log()["model"] == CLOUD_MODEL and models_called(harness.cloud) == [CLOUD_MODEL]


def test_both_cloud_models_failing_falls_back_local_and_cools_the_cloud_down(harness):
    harness.cfg.cloud_fallback_model = FALLBACK_MODEL
    harness.cloud.reply = OVERLOADED
    harness.local.reply = (200, sse_text("Local plan.", LOCAL_MODEL), {})
    status, data = harness.chat(user("Help me plan my week"))
    assert answer(data) == "Local plan."
    log = harness.last_log()
    assert tiers(log) == [("cloud", "primary", 503), ("cloud", "fallback", 503), ("local", None, "ok")]
    assert (log["route"], log["fallback_from"], log["model"]) == ("local", "cloud", LOCAL_MODEL)
    assert log["attempts"][1]["cooldown_s"] == 60.0 and harness.router.cooldown.active()
    harness.chat(user("Help me plan my week"))             # whole cloud cooling down: rule 1, straight to local
    nxt = harness.last_log()
    assert (nxt["route"], nxt["rule"]) == ("local", "1-rate-limit") and len(harness.cloud.posts()) == 2


def test_two_empty_primary_answers_go_to_the_fallback_without_a_cooldown(harness):
    """Retry, then the fallback model: an empty answer is asked for once more on the same model; a second one moves on.
    Empty answers are not overload, so the primary is not put in cooldown."""
    harness.cfg.cloud_fallback_model = FALLBACK_MODEL
    harness.cloud.by_model = {CLOUD_MODEL: (200, REASONING_ONLY, {}),
                              FALLBACK_MODEL: (200, sse_text("Briefing from Lightning.", FALLBACK_MODEL), {})}
    status, data = harness.chat(user("Help me plan my week"))
    assert answer(data) == "Briefing from Lightning."
    log = harness.last_log()
    assert tiers(log) == [("cloud", "primary", "error"), ("cloud", "primary", "error"), ("cloud", "fallback", "ok")]
    assert not harness.router.primary_cooldown.active() and not harness.local.posts()


def test_private_and_simulated_limit_requests_never_reach_either_cloud_model(harness):
    harness.cfg.cloud_fallback_model = FALLBACK_MODEL
    harness.cloud.reply = (200, sse_text("Cloud answer.", CLOUD_MODEL), {})
    harness.local.reply = (200, sse_text('memory{operations:[{action:<|"|>add<|"|>}]}', LOCAL_MODEL), {})
    status, data = harness.chat(read_email_history("Remember what Priya said"))      # private, local answer is broken
    log = harness.last_log()
    assert log["rule"] == "2-privacy" and log["status"] == "failed" and "not sent to the cloud" in answer(data)
    open(harness.cfg.flag, "w").write("on")                                         # simulated limit = all of NIM
    harness.local.reply = (200, sse_text("Local plan.", LOCAL_MODEL), {})
    harness.chat(user("Help me plan my week"))
    assert harness.last_log()["rule"] == "1-rate-limit" and not harness.cloud.posts()
