"""Response inspection, request adaptation, synthetic replies and the SOCKS5 client (providers.py)."""
import json
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from conftest import sse, sse_text, sse_tool_call
from providers import Endpoint, Inspector, adapt_for_local, cap_cloud_output, synthetic_response

TOOLS = ["memory", "tool_search"]


def inspect(data, stream=True, split=7):
    insp = Inspector(stream, TOOLS)
    for i in range(0, len(data), split):  # feed in small pieces: SSE lines get split across reads
        insp.feed(data[i:i + split])
    insp.close()
    return insp


def test_stream_text_ok():
    insp = inspect(sse_text("HERMES_OK", "m"))
    assert insp.outcome() == ("ok", None) and insp.text == "HERMES_OK" and insp.usage["completion_tokens"] == 3


def test_stream_tool_call_ok():
    insp = inspect(sse_tool_call("memory", {"action": "add"}, "m"))
    assert insp.outcome() == ("ok", None) and insp.tool_calls == 1


def test_error_inside_http_200_stream_is_failure():
    data = sse({"choices": [{"index": 0, "delta": {"content": "par"}}]}, {"error": {"message": "upstream overloaded"}})
    status, detail = inspect(data).outcome()
    assert status == "error" and "upstream overloaded" in detail


def test_empty_answer_is_failure():
    status, detail = inspect(sse({"choices": [{"index": 0, "delta": {}, "finish_reason": "length"}]})).outcome()
    assert status == "error" and "empty" in detail and "length" in detail


@pytest.mark.parametrize("text", ['memory{operations:[{action:<|"|>add<|"|>}]}', 'tool_search{queries:[<|"|>weather<|"|>]}',
                                  '  call:memory{action:add}',
                                  # 2026-11-13, tool search off: the first pattern missed these
                                  'memory add(action=add, content="Favorite study spot is room 301.",target=user) Confirmed.',
                                  'memory add({"action": "add", "content": "spot is room 304."}) confirmed',
                                  'memory({"action": "add"})',
                                  # 2026-11-13, API server: the call is not at the start
                                  "python3=3.13.18 | skill_view(name='memory') | memory(action:replace,content:x)",
                                  'tool_call: a3-calendar{start_date:<|"|>2026-11-13<|"|>}'])
def test_tool_call_leaked_as_text_is_failure(text):
    status, detail = inspect(sse_text(text, "gemma")).outcome()
    assert status == "error" and "plain text" in detail


def test_braces_that_are_not_a_known_tool_are_fine():
    assert inspect(sse_text('json{"a": 1} is how you write it', "gemma")).outcome() == ("ok", None)
    assert inspect(sse_text("memory is saved across sessions (see USER.md).", "gemma")).outcome() == ("ok", None)
    assert inspect(sse_text("Your study spot is the third-floor room (the quiet one).", "gemma")).outcome() == ("ok", None)
    assert inspect(sse_text("Saved to memory (USER.md).", "gemma")).outcome() == ("ok", None)


def test_non_stream_json():
    ok = json.dumps({"choices": [{"message": {"content": "hi"}, "finish_reason": "stop"}]}).encode()
    calls = json.dumps({"choices": [{"message": {"tool_calls": [{"function": {"name": "memory"}}]}}]}).encode()
    assert inspect(ok, stream=False).outcome() == ("ok", None)
    assert inspect(calls, stream=False).tool_calls == 1
    assert inspect(b"<html>", stream=False).outcome()[0] == "error"


def test_adapt_for_local_turns_thinking_off_without_touching_original():
    original = {"model": "nvidia/x", "reasoning_effort": "medium", "reasoning": {"enabled": False}, "stream": True}
    local = adapt_for_local(original, "gemma4-a3:e2b")
    assert local == {"model": "gemma4-a3:e2b", "reasoning_effort": "none", "stream": True}
    assert original["model"] == "nvidia/x" and "reasoning" in original


@pytest.mark.parametrize("stream", [True, False])
def test_synthetic_response_is_valid_chat_completion(stream):
    insp = inspect(synthetic_response("Local model is offline.", stream), stream=stream)
    assert insp.outcome() == ("ok", None) and insp.text == "Local model is offline." and insp.finish == "stop"


# ---- SOCKS5 -----------------------------------------------------------------------------
class FakeSocks5:
    """Accepts one CONNECT per connection and pipes it to a fixed backend; records the requested host."""

    def __init__(self, backend_port):
        self.backend_port = backend_port
        self.requested = []
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen()
        self.port = self.sock.getsockname()[1]
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self):
        while True:
            try:
                client, _ = self.sock.accept()
            except OSError:
                return
            threading.Thread(target=self._handle, args=(client,), daemon=True).start()

    def _handle(self, c):
        assert c.recv(3) == b"\x05\x01\x00"
        c.sendall(b"\x05\x00")
        head = c.recv(5)
        name = c.recv(head[4]).decode()
        port = int.from_bytes(c.recv(2), "big")
        self.requested.append((name, port))
        up = socket.create_connection(("127.0.0.1", self.backend_port))
        c.sendall(b"\x05\x00\x00\x01" + bytes(4) + b"\x00\x00")

        def pipe(a, b):
            try:
                while data := a.recv(65536):
                    b.sendall(data)
            except OSError:
                pass
            finally:
                b.close()

        threading.Thread(target=pipe, args=(up, c), daemon=True).start()
        pipe(c, up)


def test_http_through_socks5_sends_hostname_unresolved():
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            seen_host.append(self.headers["Host"])
            self.send_response(200)
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"ok")

    seen_host = []

    backend = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=backend.serve_forever, daemon=True).start()
    proxy = FakeSocks5(backend.server_address[1])
    ep = Endpoint("http://a3-laptop.example-tailnet.ts.net:11434", socks=f"127.0.0.1:{proxy.port}", timeout=5)
    conn = ep.connect()
    conn.request("GET", "/api/tags")
    resp = conn.getresponse()
    assert (resp.status, resp.read()) == (200, b"ok")
    assert proxy.requested == [("a3-laptop.example-tailnet.ts.net", 11434)]
    assert seen_host == ["localhost:11434"]   # Ollama answers 403 to any other Host name
    backend.shutdown()


def test_socks5_unreachable_proxy_raises():
    ep = Endpoint("http://a3-laptop:11434", socks="127.0.0.1:9", timeout=1)  # port 9: nothing listens
    with pytest.raises(OSError):
        ep.connect().request("GET", "/api/tags")


def test_cloud_output_cap_sets_lowers_or_keeps_the_limit():
    body = {"model": "m", "messages": []}
    assert cap_cloud_output(body, 16384)["max_tokens"] == 16384 and "max_tokens" not in body   # Hermes sent none
    assert cap_cloud_output({**body, "max_tokens": 131072}, 16384)["max_tokens"] == 16384
    assert cap_cloud_output({**body, "max_tokens": 900}, 16384)["max_tokens"] == 900
    capped = cap_cloud_output({**body, "max_completion_tokens": 50000}, 16384)
    assert capped["max_completion_tokens"] == 16384 and "max_tokens" not in capped
