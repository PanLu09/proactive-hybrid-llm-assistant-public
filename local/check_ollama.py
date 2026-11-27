"""Check an Ollama server: version, model, served context, memory, and timed requests.

Usage:
    /opt/homebrew/bin/python3.13 local/check_ollama.py [--base URL] [--model TAG] [--no-cold]

Runs one cold request (after unloading the model), then warm requests:
plain reply and tool call, with thinking off and on, over the native API
(/api/chat) and the OpenAI-compatible API (/v1/chat/completions).
Prints latency, whether each answer was correct, and what /api/ps reports.
Standard library only, so it also runs inside the container later.
"""
import argparse
import json
import time
import urllib.error
import urllib.request

PLAIN = [{"role": "user", "content": "Reply with exactly: LOCAL_OK"}]
TOOL_MSG = [{"role": "user", "content": "What's the weather in Paris today?"}]
TOOLS = [{
    "type": "function",
    "function": {
        "name": "get_weather",
        "description": "Get today's weather forecast for a city.",
        "parameters": {
            "type": "object",
            "properties": {"city": {"type": "string"}},
            "required": ["city"],
        },
    },
}]


def call(base, method, path, body=None, timeout=600):
    req = urllib.request.Request(
        base + path,
        data=json.dumps(body).encode() if body is not None else None,
        method=method,
        headers={"Content-Type": "application/json"},
    )
    t0 = time.time()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, json.loads(r.read() or b"{}"), time.time() - t0
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode(errors="replace")[:200], time.time() - t0
    except Exception as e:  # timeouts, connection refused, etc.
        return None, f"{type(e).__name__}: {e}"[:200], time.time() - t0


def judge(content, tool_calls, want_tool):
    if want_tool:
        for c in tool_calls or []:
            fn = c.get("function", {})
            args = fn.get("arguments")
            if isinstance(args, str):
                try:
                    args = json.loads(args)
                except json.JSONDecodeError:
                    args = {}
            if fn.get("name") == "get_weather" and "paris" in str(args.get("city", "")).lower():
                return "OK  tool get_weather(city=Paris)"
        return f"BAD no correct tool call; content={(content or '')[:60]!r}"
    if "LOCAL_OK" in (content or ""):
        return "OK  reply contains LOCAL_OK"
    return f"BAD reply={(content or '')[:60]!r}"


def native(base, model, messages, think, tools=None):
    body = {"model": model, "messages": messages, "stream": False, "think": think}
    if tools:
        body["tools"] = tools
    s, r, dt = call(base, "POST", "/api/chat", body)
    if s != 200:
        return dt, f"HTTP {s}: {r}", None
    msg = r.get("message", {})
    verdict = judge(msg.get("content"), msg.get("tool_calls"), bool(tools))
    return dt, verdict, r.get("eval_count")


def openai(base, model, messages, tools=None):
    body = {"model": model, "messages": messages, "reasoning_effort": "none", "max_tokens": 1024}
    if tools:
        body["tools"] = tools
    s, r, dt = call(base, "POST", "/v1/chat/completions", body)
    if s != 200:
        return dt, f"HTTP {s}: {r}", None
    msg = r["choices"][0]["message"]
    verdict = judge(msg.get("content"), msg.get("tool_calls"), bool(tools))
    return dt, verdict, r.get("usage", {}).get("completion_tokens")


def show_ps(base, model):
    s, r, _ = call(base, "GET", "/api/ps", timeout=10)
    for m in (r.get("models", []) if s == 200 else []):
        if m.get("name") == model or m.get("model") == model:
            size, vram = m.get("size", 0), m.get("size_vram", 0)
            print(f"  /api/ps: context_length={m.get('context_length')}, "
                  f"size={size / 2**30:.2f} GiB, on GPU={vram / 2**30:.2f} GiB "
                  f"({100 * vram / size if size else 0:.0f}%)")
            return
    print(f"  /api/ps: model not loaded (HTTP {s})")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://127.0.0.1:11434")
    ap.add_argument("--model", default="gemma4-a3:e2b")
    ap.add_argument("--no-cold", action="store_true", help="skip unloading the model first")
    a = ap.parse_args()

    s, v, _ = call(a.base, "GET", "/api/version", timeout=5)
    print(f"server: HTTP {s}, version={v.get('version') if s == 200 else v}")
    s, tags, _ = call(a.base, "GET", "/api/tags", timeout=5)
    names = [m["name"] for m in tags.get("models", [])] if s == 200 else []
    print(f"installed: {names}")
    if a.model not in names:
        raise SystemExit(f"model {a.model} is not installed")

    runs = []
    if not a.no_cold:
        call(a.base, "POST", "/api/generate", {"model": a.model, "keep_alive": 0})
        runs.append(("cold  native plain  think=off", lambda: native(a.base, a.model, PLAIN, False)))
    runs += [
        ("warm  native plain  think=off", lambda: native(a.base, a.model, PLAIN, False)),
        ("warm  native tool   think=off", lambda: native(a.base, a.model, TOOL_MSG, False, TOOLS)),
        ("warm  native plain  think=on ", lambda: native(a.base, a.model, PLAIN, True)),
        ("warm  native tool   think=on ", lambda: native(a.base, a.model, TOOL_MSG, True, TOOLS)),
        ("warm  openai plain  effort=none", lambda: openai(a.base, a.model, PLAIN)),
        ("warm  openai tool   effort=none", lambda: openai(a.base, a.model, TOOL_MSG, TOOLS)),
    ]
    for label, fn in runs:
        dt, verdict, tokens = fn()
        print(f"{label}: {dt:6.1f}s  tokens={tokens}  {verdict}")
        if label.startswith("cold"):
            show_ps(a.base, a.model)
    show_ps(a.base, a.model)


if __name__ == "__main__":
    main()
