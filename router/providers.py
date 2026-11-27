"""Upstream connections, request adaptation and response inspection for the HW3 router.

- Cloud: NVIDIA NIM over HTTPS, request forwarded unchanged with the NIM key added.
- Local: Ollama's OpenAI-compatible API, either direct (local development) or through the
  container's Tailscale SOCKS5 proxy (deployment; Setup Rec §4.4 "Forward Ollama traffic
  through an explicit local adapter").
- Inspection: an HTTP 200 does not mean inference succeeded (Setup Rec §4.10), so every
  response body is parsed for errors, empty answers and tool calls leaked as plain text.
Standard library only.
"""
import copy
import http.client
import json
import re
import socket
import ssl
import time
import uuid
from urllib.parse import urlsplit


class Endpoint:
    def __init__(self, base_url, socks=None, timeout=600):
        u = urlsplit(base_url)
        self.scheme, self.host = u.scheme, u.hostname
        self.port = u.port or (443 if u.scheme == "https" else 80)
        self.prefix = u.path.rstrip("/")
        self.socks = socks  # "host:port" of a SOCKS5 proxy, or None
        self.timeout = timeout

    def connect(self, timeout=None):
        timeout = timeout or self.timeout
        if self.scheme == "https":
            return http.client.HTTPSConnection(self.host, self.port, timeout=timeout,
                                               context=ssl.create_default_context())
        if self.socks:
            return SocksHTTPConnection(self.socks, self.host, self.port, timeout=timeout)
        return http.client.HTTPConnection(self.host, self.port, timeout=timeout)


def _recv_exact(sock, n):
    buf = b""
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            raise OSError("SOCKS5 proxy closed the connection")
        buf += chunk
    return buf


def socks5_connect(proxy, host, port, timeout):
    """Open a TCP connection to host:port through a no-auth SOCKS5 proxy (RFC 1928).

    The hostname is sent to the proxy unresolved (socks5h), so Tailscale resolves the
    tailnet name. Only the CONNECT command and no-authentication method are supported.
    """
    phost, pport = proxy.rsplit(":", 1)
    s = socket.create_connection((phost, int(pport)), timeout=timeout)
    try:
        s.sendall(b"\x05\x01\x00")                     # version 5, one method: no auth
        if _recv_exact(s, 2) != b"\x05\x00":
            raise OSError("SOCKS5 proxy refused the no-auth method")
        name = host.encode("idna")
        s.sendall(b"\x05\x01\x00\x03" + bytes([len(name)]) + name + port.to_bytes(2, "big"))
        reply = _recv_exact(s, 4)
        if reply[1] != 0:
            raise OSError(f"SOCKS5 CONNECT to {host}:{port} failed with code {reply[1]}")
        atyp = reply[3]
        skip = {1: 4, 4: 16}.get(atyp)
        if skip is None:
            skip = _recv_exact(s, 1)[0]  # domain name: length byte, then the name
        _recv_exact(s, skip + 2)         # bound address and port
        return s
    except Exception:
        s.close()
        raise


class SocksHTTPConnection(http.client.HTTPConnection):
    """HTTP to the laptop's Ollama through the tailnet. The Host header says localhost: Tailscale
    Serve hands the connection to 127.0.0.1:11434 on the laptop, and Ollama rejects other Host
    names with 403 (its DNS-rebinding guard; seen from the container on 2026-11-13). This keeps
    Ollama loopback-only, with no OLLAMA_ORIGINS or OLLAMA_HOST change on the laptop."""

    def __init__(self, proxy, host, port, timeout):
        super().__init__(host, port, timeout=timeout)
        self.proxy = proxy

    def connect(self):
        self.sock = socks5_connect(self.proxy, self.host, self.port, self.timeout)

    def putrequest(self, method, url, skip_host=False, skip_accept_encoding=False):
        super().putrequest(method, url, skip_host=True, skip_accept_encoding=skip_accept_encoding)
        if not skip_host:
            self.putheader("Host", f"localhost:{self.port}")


def adapt_for_local(body, model):
    """Rewrite a Hermes request for Ollama/Gemma.

    reasoning_effort "none" turns Gemma's thinking off: an early measurement found a 7x faster tool call,
    and Setup Rec §4.3 notes thinking can use up the output budget and return an empty answer.
    """
    b = copy.deepcopy(body)
    b["model"] = model
    b["reasoning_effort"] = "none"
    b.pop("reasoning", None)  # NIM-specific switch Hermes adds to some auxiliary calls
    return b


def cap_cloud_output(body, cap):
    """Bound how much NIM may generate. Hermes sends no max_tokens, and on 2026-11-12 one
    Nemotron call reasoned for 131,072 tokens (43 minutes) and returned nothing. Normal cloud calls
    used at most 460 completion tokens, so `cap` (default 16384) only stops runaways."""
    b = dict(body)
    keys = [k for k in ("max_tokens", "max_completion_tokens") if b.get(k) is not None]
    for k in keys or ["max_tokens"]:
        b[k] = min(int(b.get(k) or cap), cap)
    return b


# A tool call written as plain text: `memory{...}` (seen in the first tests), and `memory add(action=add, ...)` or
# `memory add({...})`, which Gemma wrote on 2026-11-13 and the first pattern missed, so a fake
# "saved" reached the user. The name must be one of the request's tools (Inspector.outcome).
LEAKED_CALL = re.compile(r"^\s*(?:call:)?([A-Za-z_][\w.-]*)(?:\s+[A-Za-z_]\w*)?\s*[{(]")
# Anywhere in the first ~400 characters: a tool of this request directly followed by ( or {. Gemma
# answered "python3=3.13.18 | skill_view(name='memory') | memory(action:replace, ...)" through the
# API server on 2026-11-13, which the start-of-text pattern missed. A normal reply practically never
# writes `memory(` or `skill_view(`; if it ever does, the cost is a retry on the cloud. The bracket
# must follow the name directly: "Saved to memory (USER.md)." is ordinary prose.
TOOL_CALL_TEXT = re.compile(r"(?<![\w.-])([A-Za-z_][\w.-]*)[{(]")
# Gemma also wrote "tool_call: a3-calendar{...}" (a skill name, not a tool of the request).
TOOL_CALL_LABEL = re.compile(r"^\s*(?:tool_call|function_call)\s*:", re.IGNORECASE)


class Inspector:
    """Collects what a chat-completions response actually contained, streamed or not."""

    def __init__(self, stream, tool_names):
        self.stream = stream
        self.tool_names = set(n for n in tool_names if n)
        self.buf = b""
        self.text = ""      # first ~400 characters, enough to recognise a leaked tool call
        self.text_len = 0
        self.tool_calls = 0
        self.finish = None
        self.usage = None
        self.errors = []
        self.model = None
        self.started = False  # any model output seen: content, reasoning or a tool call (or an error)

    def feed(self, chunk):
        self.buf += chunk
        if self.stream:
            *lines, self.buf = self.buf.split(b"\n")
            for line in lines:
                self._sse_line(line.decode("utf-8", "replace").strip())

    def _sse_line(self, line):
        if not line.startswith("data:"):
            return
        data = line[5:].strip()
        if data == "[DONE]":
            return
        try:
            obj = json.loads(data)
        except json.JSONDecodeError:
            return
        self._absorb(obj, delta=True)

    def _absorb(self, obj, delta):
        if not isinstance(obj, dict):
            return
        if obj.get("error"):
            err = obj["error"]
            self.errors.append(err.get("message", str(err)) if isinstance(err, dict) else str(err))
            self.started = True
        self.model = obj.get("model") or self.model
        if obj.get("usage"):
            self.usage = obj["usage"]
        for ch in obj.get("choices") or []:
            part = (ch.get("delta") if delta else ch.get("message")) or {}
            content = part.get("content") or ""
            self.text_len += len(content)
            if len(self.text) < 400:
                self.text += content
            calls = part.get("tool_calls") or []
            if content or calls or part.get("reasoning_content") or part.get("reasoning"):
                self.started = True
            if delta:  # a streamed tool call names its function in its first delta only
                self.tool_calls += sum(1 for tc in calls if (tc.get("function") or {}).get("name"))
            else:
                self.tool_calls += len(calls)
            self.finish = ch.get("finish_reason") or self.finish

    def close(self):
        if self.stream:
            if self.buf.strip():
                self._sse_line(self.buf.decode("utf-8", "replace").strip())
        else:
            try:
                self._absorb(json.loads(self.buf or b"{}"), delta=False)
            except json.JSONDecodeError:
                self.errors.append("response body is not JSON")
        self.buf = b""

    def outcome(self):
        """("ok" | "error", detail). Called after close()."""
        if self.errors:
            return "error", "error in response body: " + "; ".join(self.errors)[:300]
        if self.tool_calls:
            return "ok", None
        m = LEAKED_CALL.match(self.text)
        name = m.group(1) if m and m.group(1) in self.tool_names else next(
            (n for n in TOOL_CALL_TEXT.findall(self.text) if n in self.tool_names), None)
        if name:
            return "error", f"tool call to {name} written as plain text, not a structured tool call"
        if TOOL_CALL_LABEL.match(self.text):
            return "error", "tool call written as plain text, not a structured tool call"
        if not self.text.strip():
            return "error", f"empty answer (finish_reason={self.finish})"
        return "ok", None


def synthetic_response(text, stream, model="hw3-router"):
    """A chat-completions reply that the router writes itself (no model was called)."""
    rid, now = f"chatcmpl-router-{uuid.uuid4().hex[:12]}", int(time.time())
    if not stream:
        return json.dumps({"id": rid, "object": "chat.completion", "created": now, "model": model,
                           "choices": [{"index": 0, "message": {"role": "assistant", "content": text},
                                        "finish_reason": "stop"}],
                           "usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}}).encode()
    chunks = [
        {"choices": [{"index": 0, "delta": {"role": "assistant", "content": text}, "finish_reason": None}]},
        {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]},
        {"choices": [], "usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}},
    ]
    out = b""
    for c in chunks:
        c.update({"id": rid, "object": "chat.completion.chunk", "created": now, "model": model})
        out += b"data: " + json.dumps(c).encode() + b"\n\n"
    return out + b"data: [DONE]\n\n"
