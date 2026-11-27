"""Pass-through logging proxy between Hermes and NVIDIA NIM (HW3 development tool).

Hermes points its `custom` provider at http://127.0.0.1:8088/v1. Every request is
forwarded unchanged to NIM, the response (including SSE streams) is relayed back as it
arrives, and one JSON line per request is appended to state/passthrough/requests.jsonl
describing what Hermes actually sent: message roles and sizes, tool names and schema
size, other request parameters, upstream status, time to first byte and total time.
The first few raw request bodies are also saved under state/passthrough/raw/ so the
system prompt and tool schemas can be inspected. state/ is git-ignored.

This is a measurement tool, not the router: it never changes the request. The step-3
router replaces it.

Usage:
  /opt/homebrew/bin/python3.13 -I router/passthrough.py --env .env [--port 8088]
The NIM key is read from NVIDIA_API_KEY in the env file and never logged.
Standard library only.
"""
import argparse
import http.client
import json
import os
import ssl
import sys
import threading
import time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

UPSTREAM_HOST = "integrate.api.nvidia.com"
UPSTREAM_PREFIX = ""  # Hermes already sends /v1/...
SENSITIVE_HEADERS = {"authorization", "cookie", "x-api-key", "api-key"}
HOP_HEADERS = {"connection", "keep-alive", "transfer-encoding", "te", "trailer", "upgrade",
               "proxy-authorization", "proxy-authenticate", "host", "content-length"}

STATE = {"key": None, "log_dir": None, "raw_saved": 0, "raw_limit": 5, "lock": threading.Lock(), "seq": 0}


def load_key(env_path):
    for line in open(env_path, encoding="utf-8"):
        if line.startswith("NVIDIA_API_KEY="):
            return line.split("=", 1)[1].strip().strip('"').strip("'")
    sys.exit("NVIDIA_API_KEY not found in env file")


def summarize_request(body):
    """Describe the structure and size of a chat-completions request."""
    info = {}
    msgs = body.get("messages") or []
    roles = {}
    for m in msgs:
        content = m.get("content")
        if isinstance(content, list):  # multi-part content
            text = "".join(p.get("text", "") for p in content if isinstance(p, dict))
        else:
            text = content or ""
        extra = len(json.dumps(m.get("tool_calls"))) if m.get("tool_calls") else 0
        r = roles.setdefault(m.get("role", "?"), {"count": 0, "chars": 0})
        r["count"] += 1
        r["chars"] += len(text) + extra
    tools = body.get("tools") or []
    tools_chars = len(json.dumps(tools))
    msg_chars = sum(r["chars"] for r in roles.values())
    info["model"] = body.get("model")
    info["stream"] = bool(body.get("stream"))
    info["n_messages"] = len(msgs)
    info["roles"] = roles
    info["n_tools"] = len(tools)
    info["tool_names"] = [t.get("function", {}).get("name") for t in tools]
    info["tools_json_chars"] = tools_chars
    info["approx_prompt_tokens"] = (msg_chars + tools_chars) // 4  # rough: ~4 chars per token
    info["other_params"] = {k: v for k, v in body.items() if k not in ("messages", "tools")}
    return info


def append_log(record):
    with STATE["lock"]:
        with open(os.path.join(STATE["log_dir"], "requests.jsonl"), "a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):  # keep stderr quiet; we log JSON ourselves
        pass

    def do_GET(self):
        self._forward(None)

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        self._forward(self.rfile.read(length) if length else b"")

    def _forward(self, raw):
        with STATE["lock"]:
            STATE["seq"] += 1
            seq = STATE["seq"]
        t0 = time.time()
        record = {"seq": seq, "ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                  "method": self.command, "path": self.path,
                  "client_headers": {k: v for k, v in self.headers.items()
                                     if k.lower() not in SENSITIVE_HEADERS}}
        body = None
        if raw:
            try:
                body = json.loads(raw)
                record["request"] = summarize_request(body)
            except json.JSONDecodeError:
                record["request"] = {"unparsed_bytes": len(raw)}
            with STATE["lock"]:
                if STATE["raw_saved"] < STATE["raw_limit"]:
                    STATE["raw_saved"] += 1
                    with open(os.path.join(STATE["log_dir"], "raw", f"{seq:04d}.json"), "wb") as f:
                        f.write(raw)
        headers = {k: v for k, v in self.headers.items() if k.lower() not in HOP_HEADERS | SENSITIVE_HEADERS}
        headers["Authorization"] = f"Bearer {STATE['key']}"
        headers["Accept-Encoding"] = "identity"  # uncompressed, so usage can be read from the stream
        if raw is not None:
            headers["Content-Length"] = str(len(raw))
        conn = http.client.HTTPSConnection(UPSTREAM_HOST, timeout=600, context=ssl.create_default_context())
        first_byte = None
        out_bytes = 0
        usage = None
        try:
            conn.request(self.command, UPSTREAM_PREFIX + self.path, body=raw, headers=headers)
            resp = conn.getresponse()
            record["upstream_status"] = resp.status
            record["upstream_headers_s"] = round(time.time() - t0, 3)
            self.send_response(resp.status)
            for k, v in resp.getheaders():
                if k.lower() not in HOP_HEADERS:
                    self.send_header(k, v)
            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            tail = b""
            while True:
                chunk = resp.read1(65536) if hasattr(resp, "read1") else resp.read(65536)
                if not chunk:
                    break
                if first_byte is None:
                    first_byte = time.time() - t0
                out_bytes += len(chunk)
                tail = (tail + chunk)[-8192:]
                self.wfile.write(f"{len(chunk):x}\r\n".encode() + chunk + b"\r\n")
                self.wfile.flush()
            self.wfile.write(b"0\r\n\r\n")
            self.wfile.flush()
            usage = find_usage(tail)
        except Exception as e:  # record the failure; Hermes sees a dropped connection
            record["error"] = f"{type(e).__name__}: {e}"[:300]
        finally:
            conn.close()
            record["first_byte_s"] = round(first_byte, 3) if first_byte is not None else None
            record["total_s"] = round(time.time() - t0, 3)
            record["response_bytes"] = out_bytes
            record["usage"] = usage
            append_log(record)
            req = record.get("request", {})
            print(f"[{seq}] {self.command} {self.path} model={req.get('model')} stream={req.get('stream')} "
                  f"msgs={req.get('n_messages')} tools={req.get('n_tools')} ~tok={req.get('approx_prompt_tokens')} "
                  f"status={record.get('upstream_status')} first_byte={record['first_byte_s']}s "
                  f"total={record['total_s']}s usage={usage}", flush=True)


def find_usage(tail):
    """Pull the `usage` object out of the last part of a JSON or SSE response, if present."""
    text = tail.decode("utf-8", errors="replace")
    candidates = [text] + [line[5:].strip() for line in text.splitlines() if line.startswith("data:")]
    for c in reversed(candidates):
        try:
            obj = json.loads(c)
        except (json.JSONDecodeError, ValueError):
            continue
        if isinstance(obj, dict) and obj.get("usage"):
            return obj["usage"]
    return None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--env", required=True, help="env file holding NVIDIA_API_KEY")
    ap.add_argument("--port", type=int, default=8088)
    ap.add_argument("--log-dir", default=os.path.join(os.path.dirname(__file__), "..", "state", "passthrough"))
    a = ap.parse_args()
    STATE["key"] = load_key(a.env)
    STATE["log_dir"] = os.path.abspath(a.log_dir)
    os.makedirs(os.path.join(STATE["log_dir"], "raw"), exist_ok=True)
    server = ThreadingHTTPServer(("127.0.0.1", a.port), Handler)
    print(f"passthrough listening on 127.0.0.1:{a.port} -> https://{UPSTREAM_HOST}; log dir {STATE['log_dir']}", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
