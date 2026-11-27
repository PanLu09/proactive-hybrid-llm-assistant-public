"""Shared fixtures: fake NIM and fake Ollama servers, and a router wired to them."""
import http.client
import json
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import app  # noqa: E402

LOCAL_MODEL = "gemma4-a3:e2b"
CLOUD_MODEL = "nvidia/nemotron-3-ultra-550b-a55b"
FALLBACK_MODEL = "nvidia/nemotron-3.5-lightning-30b-a3b"
TOOLS = [{"type": "function", "function": {"name": n, "description": n, "parameters": {"type": "object"}}}
         for n in ("memory", "read_email", "list_unread")]


def sse(*objs):
    out = b""
    for o in objs:
        out += b"data: " + json.dumps(o).encode() + b"\n\n"
    return out + b"data: [DONE]\n\n"


def sse_text(text, model):
    return sse({"model": model, "choices": [{"index": 0, "delta": {"role": "assistant", "content": text}}]},
               {"model": model, "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]},
               {"model": model, "choices": [], "usage": {"prompt_tokens": 10, "completion_tokens": 3}})


def sse_tool_call(name, args, model):
    return sse({"model": model, "choices": [{"index": 0, "delta": {"tool_calls": [
        {"index": 0, "id": "call_1", "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}]}}]},
        {"model": model, "choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls"}]})


class FakeUpstream:
    """A tiny HTTP server whose next responses are set by the test.

    `reply` is (status, body bytes, extra headers); `requests` records (path, headers, json body).
    """

    def __init__(self, models=None):
        self.reply = (200, b"{}", {})
        self.queue = []  # replies used once each, in order, before falling back to `reply`
        self.by_model = {}  # model id -> reply, used before `reply` (two cloud models on one server)
        self.stall = {}     # model id -> seconds between an empty first chunk and the real answer
        self.models = models  # for /api/tags; None = 404
        self.requests = []
        outer = self

        class H(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):
                pass

            def do_GET(self):
                outer.requests.append((self.path, dict(self.headers), None))
                if self.path == "/api/tags" and outer.models is not None:
                    data = json.dumps({"models": [{"name": m, "model": m} for m in outer.models]}).encode()
                    return self._send(200, data, {})
                if self.path == "/v1/models":
                    return self._send(200, json.dumps({"object": "list", "data": [{"id": CLOUD_MODEL}]}).encode(), {})
                self._send(404, b"{}", {})

            def do_POST(self):
                raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                body = json.loads(raw)
                outer.requests.append((self.path, dict(self.headers), body))
                model = body.get("model")
                status, data, extra = (outer.queue.pop(0) if outer.queue
                                       else outer.by_model.get(model) or outer.reply)
                if model in outer.stall:
                    # Like overloaded Ultra: headers at once, an empty keep-alive chunk (streams only),
                    # then a long wait before the real answer.
                    keep_alive = [b": keep-alive\n\n"] if data.startswith(b"data:") else []
                    data = keep_alive + [outer.stall[model], data]
                self._send(status, data, extra)

            def _send(self, status, data, extra):
                pieces = data if isinstance(data, list) else None  # a list is streamed slowly, piece by piece
                self.send_response(status)
                head = next(p for p in pieces if isinstance(p, bytes)) if pieces else data
                self.send_header("Content-Type", "text/event-stream" if head.startswith((b"data:", b":")) else "application/json")
                if pieces:
                    self.send_header("Connection", "close")
                else:
                    self.send_header("Content-Length", str(len(data)))
                for k, v in extra.items():
                    self.send_header(k, v)
                self.end_headers()
                if not pieces:
                    self.wfile.write(data)
                    return
                self.close_connection = True
                for p in pieces:
                    if isinstance(p, (int, float)):  # a pause inside the stream
                        time.sleep(p)
                        continue
                    try:
                        self.wfile.write(p)
                        self.wfile.flush()
                    except OSError:  # the router hung up on us
                        return
                    time.sleep(0.05)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.server.daemon_threads = True
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def posts(self):
        return [r for r in self.requests if r[2] is not None]

    def close(self):
        self.server.shutdown()
        self.server.server_close()


class RouterHarness:
    def __init__(self, tmp_path, cloud, local):
        cfg = app.Config.__new__(app.Config)  # skip env loading
        cfg.port = 0
        cfg.cloud_base, cfg.cloud_key = cloud.url, "test-key"
        cfg.local_base, cfg.local_model, cfg.socks = local.url, LOCAL_MODEL, None
        cfg.local_max_tokens, cfg.cooldown_s = 16000, 60.0
        cfg.cloud_max_tokens = 16384
        # The second cloud model is off unless a test turns it on with harness.cfg.cloud_fallback_model = FALLBACK_MODEL.
        cfg.cloud_fallback_model, cfg.primary_cooldown_s, cfg.primary_first_output_s = None, 600.0, 20.0
        cfg.flag = str(tmp_path / "simulate_ratelimit")
        cfg.log_dir = str(tmp_path / "log")
        self.cfg = cfg
        self.seen = 0  # routing.jsonl lines already returned by last_log()
        self.server, self.router = app.make_server(cfg)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def chat(self, messages, stream=True, tools=TOOLS, **extra):
        body = {"model": CLOUD_MODEL, "messages": messages, "stream": stream, "tools": tools, **extra}
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=30)
        c.request("POST", "/v1/chat/completions", body=json.dumps(body), headers={"Content-Type": "application/json"})
        r = c.getresponse()
        return r.status, r.read()

    def get(self, path):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=30)
        c.request("GET", path)
        r = c.getresponse()
        return r.status, r.read()

    def last_log(self):
        """The newest routing record. The router logs after it has finished the response, so wait for it."""
        path = os.path.join(self.cfg.log_dir, "routing.jsonl")
        deadline = time.time() + 5
        while time.time() < deadline:
            lines = open(path, encoding="utf-8").read().splitlines() if os.path.exists(path) else []
            if len(lines) > self.seen:
                self.seen = len(lines)
                return json.loads(lines[-1])
            time.sleep(0.01)
        raise AssertionError("router wrote no new log line")

    def close(self):
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def harness(tmp_path):
    cloud = FakeUpstream()
    local = FakeUpstream(models=[LOCAL_MODEL])
    h = RouterHarness(tmp_path, cloud, local)
    h.cloud, h.local = cloud, local
    yield h
    h.close()
    cloud.close()
    local.close()
