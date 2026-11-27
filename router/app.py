"""HW3 hybrid routing proxy between Hermes and its two models.

Hermes' `custom` provider points at http://127.0.0.1:8088/v1. For every chat-completions
request the router extracts task features (rules.py), picks NVIDIA NIM (cloud) or Gemma on
Ollama (local), forwards the request, checks that the answer is real, falls back to the other
model when that is allowed, and writes one JSON line per request to stdout (Cloud Logging) and
to <log dir>/routing.jsonl.

Every answer is read completely and inspected before anything is sent to Hermes, so a broken
answer never reaches the user: a tool call that Gemma wrote as plain text is retried on the
cloud, and an empty cloud answer is asked for once more before falling back.

The cloud has two models: the primary one Hermes asks for (Nemotron Ultra) and a faster
fallback (Nemotron Lightning). When the primary answers 429/5xx, cannot be reached, or produces no
output within 20 seconds, the request goes to the fallback and the primary is skipped for the next
10 minutes; only when the fallback fails as well does the request fall back to local Gemma.

Configuration comes from environment variables (see .env.example); for local development the
NIM key can also be read from an env file with --env. Standard library only.

Usage:
  /opt/homebrew/bin/python3.13 -I router/app.py --env .env
"""
import argparse
import json
import os
import sys
import threading
import time
import uuid
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from health import CloudCooldown, LocalHealth, simulated_limit  # noqa: E402
from providers import Endpoint, Inspector, adapt_for_local, cap_cloud_output, synthetic_response  # noqa: E402
from rules import decide, extract_features  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
HOP_HEADERS = {"connection", "keep-alive", "transfer-encoding", "te", "trailer", "upgrade",
               "proxy-authorization", "proxy-authenticate", "host", "content-length", "content-encoding"}
DROP_REQUEST_HEADERS = HOP_HEADERS | {"authorization", "cookie", "accept-encoding"}

MSG_PRIVATE_BLOCKED = ("The local model is offline, so this request was not processed: it contains private "
                       "content and is never sent to the cloud model. Try again when the local model is back.")
MSG_NO_MODEL = ("The cloud model is rate-limited and the local model is offline, so no model could handle this "
                "request. Try again later.")
MSG_PRIVATE_FAILED = ("The local model could not complete this private request ({detail}). It was not sent to the "
                      "cloud model.")
MSG_BOTH_FAILED = "Neither model could complete this request ({detail})."


class ClientGone(Exception):
    """Hermes closed the connection while the router was writing the answer back (an interrupted
    turn, a gateway restart). This says nothing about the model, so it must not trip the cloud
    cooldown or mark local down: on 2026-11-13 it did, and the next minute was logged as 1-rate-limit."""


class Config:
    def __init__(self, env_file=None):
        file_vals = {}
        if env_file:
            for line in open(env_file, encoding="utf-8"):
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    k, v = line.split("=", 1)
                    file_vals[k.strip()] = v.strip().strip('"').strip("'")

        def get(name, default=None):
            return os.environ.get(name) or file_vals.get(name) or default

        self.port = int(get("ROUTER_PORT", "8088"))
        self.cloud_base = get("ROUTER_CLOUD_BASE", "https://integrate.api.nvidia.com")
        self.cloud_key = get("NVIDIA_API_KEY")
        self.local_base = get("ROUTER_LOCAL_BASE", "http://127.0.0.1:11434")
        self.local_model = get("ROUTER_LOCAL_MODEL", "gemma4-a3:e2b")
        self.socks = get("ROUTER_SOCKS_PROXY")  # e.g. 127.0.0.1:1055 in the container; unset = direct
        self.local_max_tokens = int(get("ROUTER_LOCAL_MAX_TOKENS", "16000"))
        self.cloud_max_tokens = int(get("ROUTER_CLOUD_MAX_TOKENS", "16384"))  # output cap for NIM
        self.cooldown_s = float(get("ROUTER_CLOUD_COOLDOWN_S", "60"))
        # Second cloud model, tried when the primary one fails or is too slow ("none" turns it off).
        fallback = get("ROUTER_CLOUD_FALLBACK_MODEL", "nvidia/nemotron-3.5-lightning-30b-a3b")
        self.cloud_fallback_model = None if fallback.lower() in ("none", "off", "-") else fallback
        self.primary_cooldown_s = float(get("ROUTER_CLOUD_PRIMARY_COOLDOWN_S", "600"))
        # Seconds the primary model may take to produce its first output (content, reasoning or a tool
        # call) on a streamed request. Overloaded Ultra sent headers in 0.5 s and an empty chunk at 15 s,
        # but its first token only after 27-44 s (2026-11-13); normally the first output takes 1-2 s.
        self.primary_first_output_s = float(get("ROUTER_CLOUD_FIRST_OUTPUT_S", "20"))
        self.flag = get("ROUTER_RATELIMIT_FLAG", os.path.join(HERE, "..", "state", "router", "simulate_ratelimit"))
        self.log_dir = get("ROUTER_LOG_DIR", os.path.join(HERE, "..", "state", "router"))
        if not self.cloud_key:
            sys.exit("NVIDIA_API_KEY is not set (environment or --env file)")


class Router:
    def __init__(self, cfg):
        self.cfg = cfg
        self.cloud = Endpoint(cfg.cloud_base, timeout=600)
        self.local = Endpoint(cfg.local_base, socks=cfg.socks, timeout=600)  # cold Gemma loads can take minutes
        self.health = LocalHealth(self.local, cfg.local_model)
        self.cooldown = CloudCooldown(cfg.cooldown_s)                  # whole cloud failed -> prefer local
        self.primary_cooldown = CloudCooldown(cfg.primary_cooldown_s)  # primary model failed -> use the fallback model
        self.log_lock = threading.Lock()
        os.makedirs(cfg.log_dir, exist_ok=True)
        self.log_path = os.path.join(cfg.log_dir, "routing.jsonl")

    def log(self, record):
        line = json.dumps(record, ensure_ascii=False)
        with self.log_lock:
            print(line, flush=True)
            with open(self.log_path, "a", encoding="utf-8") as f:
                f.write(line + "\n")


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    router = None  # set in main()

    def log_message(self, fmt, *args):  # routing.jsonl replaces the default access log
        pass

    # ---- entry points -------------------------------------------------------------------
    def do_GET(self):
        # Hermes asks the endpoint for /v1/models and probes a few server-type URLs
        # (/props, /version, /api/tags, ...). Only /v1/models means anything here.
        if self.path.rstrip("/").endswith("/models"):
            return self._forward_get_models()
        self._send(404, b'{"error": {"message": "not served by the HW3 router"}}', "application/json")

    def do_POST(self):
        raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        if not self.path.rstrip("/").endswith("/chat/completions"):
            return self._send(404, b'{"error": {"message": "only /v1/chat/completions is routed"}}',
                              "application/json")
        try:
            body = json.loads(raw)
        except json.JSONDecodeError:
            return self._send(400, b'{"error": {"message": "request body is not JSON"}}', "application/json")
        self._route(body)

    # ---- routing ------------------------------------------------------------------------
    def _route(self, body):
        r, cfg = self.router, self.router.cfg
        t0 = time.time()
        f = extract_features(body, cfg.local_max_tokens)
        simulated = simulated_limit(cfg.flag)
        local_ok = r.health.available()
        d = decide(f, local_ok, simulated, r.cooldown.active(), cfg.local_max_tokens)
        rec = {"ts": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
               "severity": "INFO", "component": "hw3-router", "request_id": uuid.uuid4().hex[:12],
               "source": f.source, "task_type": f.task_type, "features": f.to_log(),
               "local_available": local_ok, "local_detail": r.health.detail, "simulated": simulated,
               "rule": d.rule, "reason": d.reason, "route": d.route, "attempts": [], "fallback_from": None}
        stream = bool(body.get("stream"))
        try:
            if d.route == "none":
                msg = MSG_PRIVATE_BLOCKED if d.rule.startswith("2-") else MSG_NO_MODEL
                self._send_synthetic(msg, stream)
                rec.update(status="blocked" if d.rule.startswith("2-") else "unavailable", model=None)
                return
            order = [d.route]
            other = "local" if d.route == "cloud" else "cloud"
            if (other == "local" and d.allow_local_fallback) or (other == "cloud" and d.allow_cloud_fallback):
                order.append(other)
            steps = self._steps(order, body)
            retried = False
            for i, step in enumerate(steps):
                last = i == len(steps) - 1
                if step.get("skip"):  # primary cloud model in cooldown: say so in the log, use the next step
                    rec["attempts"].append({"route": "cloud", "model": step["model"], "tier": "primary",
                                            "skipped": step["skip"]})
                    continue
                if step["route"] == "local" and d.route != "local" and not r.health.available():
                    rec["attempts"].append({"route": "local", "skipped": "local unavailable"})
                    continue
                done = self._try(step, body, stream, rec, last)
                if not done and step["route"] == "cloud" and not retried and rec["attempts"][-1].get("bad_answer"):
                    # NIM answered but the answer was empty or broken (2026-11-13: 8 tokens of
                    # garbled reasoning, no content, which Hermes then sent as the briefing). Ask the
                    # same model once more. A 429/5xx, a connection error or a too-slow primary is not
                    # retried here: it trips a cooldown and the next step takes over.
                    retried = True
                    done = self._try(step, body, stream, rec, last)
                if done:
                    if step["route"] != d.route:
                        rec["fallback_from"] = d.route
                        rec["route"] = step["route"]
                    if step.get("tier") == "fallback":
                        rec["model_fallback_from"] = body.get("model")
                    return
            # every attempt failed before anything reached Hermes
            detail = rec["attempts"][-1].get("error", "no attempt possible") if rec["attempts"] else "no attempt"
            msg = (MSG_PRIVATE_FAILED if f.privacy else MSG_BOTH_FAILED).format(detail=detail)
            self._send_synthetic(msg, stream)
            rec.update(status="failed", route="none")
        finally:
            rec["latency_ms"] = int((time.time() - t0) * 1000)
            if rec.get("status") not in ("ok",):
                rec["severity"] = "WARNING"
            r.log(rec)

    def _steps(self, order, body):
        """Turn the route order into attempts. "cloud" becomes the primary model (the one in the
        request) followed by the fallback model; while the primary is in cooldown it is skipped."""
        r, cfg = self.router, self.router.cfg
        steps = []
        for route in order:
            if route == "local":
                steps.append({"route": "local"})
                continue
            primary = body.get("model")
            fallback = cfg.cloud_fallback_model if cfg.cloud_fallback_model != primary else None
            if not fallback:
                steps.append({"route": "cloud"})
                continue
            if r.primary_cooldown.active():
                steps.append({"route": "cloud", "model": primary, "skip":
                              f"primary cloud model in cooldown for another {int(r.primary_cooldown.remaining())} s"})
            else:
                steps.append({"route": "cloud", "tier": "primary"})
            steps.append({"route": "cloud", "model": fallback, "tier": "fallback"})
        return steps

    def _cloud_failed(self, step, att, retry_after=None):
        """A 429/5xx, a connection error or a too-slow answer from NIM. The primary model with a
        fallback behind it only puts itself in cooldown; otherwise the whole cloud is cooling down
        and rule 1 sends the next requests to local."""
        r = self.router
        if step.get("tier") == "primary":
            att["primary_cooldown_s"] = r.primary_cooldown.trip()
        else:
            att["cooldown_s"] = r.cooldown.trip(retry_after)

    def _try(self, step, body, stream, rec, last):
        """One attempt. Returns True when a response has been sent to Hermes."""
        r, cfg = self.router, self.router.cfg
        target = step["route"]
        ep = r.cloud if target == "cloud" else r.local
        first_output_s = None
        if target == "cloud":
            payload = cap_cloud_output(body, cfg.cloud_max_tokens)
            if step.get("model"):
                payload["model"] = step["model"]
            att = {"route": target, "model": payload.get("model"),
                   "max_tokens": payload.get("max_tokens", payload.get("max_completion_tokens"))}
            if step.get("tier"):
                att["tier"] = step["tier"]
            if step.get("tier") == "primary" and stream:
                first_output_s = cfg.primary_first_output_s
        else:
            payload = adapt_for_local(body, cfg.local_model)
            att = {"route": target, "model": payload.get("model")}
        rec["attempts"].append(att)
        t0 = time.time()
        headers = {k: v for k, v in self.headers.items() if k.lower() not in DROP_REQUEST_HEADERS}
        headers["Content-Type"] = "application/json"
        headers["Accept-Encoding"] = "identity"
        if target == "cloud":
            headers["Authorization"] = f"Bearer {cfg.cloud_key}"
        data = json.dumps(payload).encode()
        headers["Content-Length"] = str(len(data))
        conn = None
        try:
            conn = ep.connect(timeout=first_output_s)  # None = the endpoint's normal timeout
            conn.request("POST", ep.prefix + "/v1/chat/completions", body=data, headers=headers)
            sock = conn.sock  # kept: http.client drops conn.sock when the response will close the connection
            resp = conn.getresponse()
            att["http_status"] = resp.status
            att["headers_ms"] = int((time.time() - t0) * 1000)
            insp = Inspector(stream and resp.status == 200, [n for n in rec["features"]["tool_names"]])
            if resp.status != 200:
                err_body = resp.read()
                att["error"] = f"HTTP {resp.status}: {err_body[:200].decode('utf-8', 'replace')}"
                if target == "cloud" and (resp.status == 429 or resp.status >= 500):
                    self._cloud_failed(step, att, resp.getheader("Retry-After"))
                if target == "local":
                    r.health.mark_down(att["error"])
                    return False  # never pass a local error through; _route sends a clear message
                if last:  # nothing left to try: pass the cloud error (e.g. 429) through unchanged
                    self._relay_headers(resp.status, resp.getheaders())
                    self._write_chunk(err_body)
                    self._end_chunks()
                    self._finish(rec, att, insp, t0, status="error", error=att["error"])
                    return True
                return False
            return self._buffer_and_check(resp, insp, rec, att, t0, sock, first_output_s, ep.timeout)
        except ClientGone as e:
            # Nobody is listening any more: log it, keep both models' state, and do not retry.
            att["error"] = f"client closed the connection: {e.__cause__!r}"[:300]
            self._finish(rec, att, None, t0, status="client_closed", error=att["error"])
            self.close_connection = True
            return True
        except Exception as e:  # connection refused, timeout, SOCKS failure
            att["error"] = f"{type(e).__name__}: {e}"[:300]
            att["total_ms"] = int((time.time() - t0) * 1000)
            if target == "cloud":
                self._cloud_failed(step, att)
            else:
                r.health.mark_down(att["error"])
            return False  # nothing reached Hermes yet: _route tries the next option
        finally:
            if conn:
                conn.close()

    def _buffer_and_check(self, resp, insp, rec, att, t0, sock=None, first_output_s=None, normal_timeout=600):
        """Read the whole answer, check it, and only then pass it to Hermes. Local answers were
        always handled this way; cloud answers too since 2026-11-13. Telegram shows a reply
        all at once anyway (Hermes does not stream to Telegram by default), so nothing is lost.

        With `first_output_s` (primary cloud model) the model must produce its first output
        within that many seconds of the request, or TimeoutError is raised and the caller moves on
        to the fallback model. Headers and empty keep-alive chunks do not count as output."""
        raw = b""
        waiting = bool(first_output_s and sock)
        while True:
            if waiting:
                left = t0 + first_output_s - time.time()
                if left <= 0:
                    raise TimeoutError(f"no model output within {first_output_s:g} s")
                sock.settimeout(left)
            try:
                chunk = resp.read1(65536)
            except TimeoutError:
                if waiting:
                    raise TimeoutError(f"no model output within {first_output_s:g} s") from None
                raise
            if not chunk:
                break
            if not raw:
                att["first_byte_ms"] = int((time.time() - t0) * 1000)
            raw += chunk
            insp.feed(chunk)
            if insp.started and "first_output_ms" not in att:
                att["first_output_ms"] = int((time.time() - t0) * 1000)
                if waiting:
                    waiting = False
                    sock.settimeout(normal_timeout)
        insp.close()
        status, detail = insp.outcome()
        att["status"], att["error"] = status, detail
        if status != "ok":
            # Nothing was sent yet: _route retries the cloud once or tries the other model if
            # allowed, otherwise sends a clear message instead of the broken output.
            att["total_ms"] = int((time.time() - t0) * 1000)
            att["answer"] = {"text_chars": insp.text_len, "tool_calls": insp.tool_calls, "finish": insp.finish}
            att["usage"], att["bad_answer"] = insp.usage, True
            return False
        self._relay_headers(200, resp.getheaders())
        self._write_chunk(raw)
        self._end_chunks()
        self._finish(rec, att, insp, t0, status=status, error=detail)
        return True

    def _finish(self, rec, att, insp, t0, status, error):
        att["total_ms"] = int((time.time() - t0) * 1000)
        att["status"], att["error"] = status, error
        rec.update(status=status, error=error, model=att["model"])
        if insp is not None:
            rec["usage"] = insp.usage
            rec["answer"] = {"text_chars": insp.text_len, "tool_calls": insp.tool_calls, "finish": insp.finish}

    # ---- GET /v1/models --------------------------------------------------------------------
    def _forward_get_models(self):
        r = self.router
        conn = None
        try:
            conn = r.cloud.connect(timeout=15)
            conn.request("GET", r.cloud.prefix + self.path,
                         headers={"Authorization": f"Bearer {r.cfg.cloud_key}", "Accept-Encoding": "identity"})
            resp = conn.getresponse()
            self._send(resp.status, resp.read(), resp.getheader("Content-Type") or "application/json")
        except Exception:
            # cloud unreachable: answer with the local model so Hermes can still start
            body = {"object": "list", "data": [{"id": r.cfg.local_model, "object": "model", "owned_by": "hw3-router"}]}
            self._send(200, json.dumps(body).encode(), "application/json")
        finally:
            if conn:
                conn.close()

    # ---- low-level writes -----------------------------------------------------------------
    def _send(self, status, data, ctype):
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _send_synthetic(self, text, stream):
        data = synthetic_response(text, stream)
        self._send(200, data, "text/event-stream" if stream else "application/json")

    # Writes back to Hermes inside _try raise ClientGone, so a closed client is never taken for a
    # model failure.
    def _relay_headers(self, status, headers):
        try:
            self.send_response(status)
            for k, v in headers:
                if k.lower() not in HOP_HEADERS:
                    self.send_header(k, v)
            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
        except (BrokenPipeError, ConnectionResetError) as e:
            raise ClientGone() from e

    def _write_chunk(self, data):
        if data:
            try:
                self.wfile.write(f"{len(data):x}\r\n".encode() + data + b"\r\n")
                self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError) as e:
                raise ClientGone() from e

    def _end_chunks(self):
        try:
            self.wfile.write(b"0\r\n\r\n")
            self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError) as e:
            raise ClientGone() from e


class QuietServer(ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, request, client_address):
        # A client closing an idle keep-alive connection (e.g. the gateway restarting) is normal;
        # don't print a traceback that would look like a failure in Cloud Logging.
        if isinstance(sys.exc_info()[1], (ConnectionResetError, BrokenPipeError)):
            return
        super().handle_error(request, client_address)


def make_server(cfg, host="127.0.0.1"):
    router = Router(cfg)
    handler = type("BoundHandler", (Handler,), {"router": router})
    server = QuietServer((host, cfg.port), handler)
    server.daemon_threads = True
    return server, router


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--env", help="env file with NVIDIA_API_KEY (local development only)")
    args = ap.parse_args()
    cfg = Config(args.env)
    server, router = make_server(cfg)
    print(json.dumps({"severity": "INFO", "component": "hw3-router", "event": "start", "port": cfg.port,
                      "cloud": cfg.cloud_base, "local": cfg.local_base, "local_model": cfg.local_model,
                      "socks": cfg.socks, "flag": os.path.abspath(cfg.flag), "log": router.log_path}), flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
