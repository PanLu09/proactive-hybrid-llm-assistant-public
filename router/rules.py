"""Task features and routing rules for the HW3 hybrid router (pure functions, no I/O).

Hermes sends no task metadata of its own (found by logging its requests), so features come from the request
body: a `[task:name]` marker that our cron prompts carry, the `Platform:` line Hermes writes
into its system prompt, which tools earlier turns called, the latest user message, and an
estimated prompt size.

Rules are checked in order and the first match wins:
  1. cloud rate-limited (simulated flag or a real 429/5xx cooldown) -> local
  2. privacy-sensitive -> local; if local is unavailable the task is blocked, never sent to
     the cloud
  3. prompt too long for the local model, reasoning-heavy, or a chat request that asks for an
     action needing a tool (remember, remind, draft, search, check email/calendar) -> cloud.
     The tool-action rule exists because, with the persona SOUL, Gemma E2B still skipped the
     memory tool in about 1 of 10 memory requests and ignored a tool error, and the router cannot
     see either failure (tests on 2026-11-12).
  4. simple task and local available -> local
  5. everything else -> cloud
"""
import json
import re
from dataclasses import asdict, dataclass, field

# Cron prompts carry one of these markers. Unknown markers get no flags.
TASKS = {
    "morning_briefing": {"reasoning": True},
    "evening_recap": {"reasoning": True},
    "meeting_reminder": {"simple": True},
    "email_triage": {"privacy": True, "simple": True},
    "email_summary": {"privacy": True, "simple": True},
}
# Tools whose results contain email bodies. Once one of them has been called, every later
# request in that turn carries the body in its history, so the whole request is private.
# list_unread is not here: it returns only sender, subject and date (by design).
PRIVATE_TOOLS = {"read_email", "draft_reply"}

TASK_MARKER = re.compile(r"\[task:([a-z0-9_]+)\]")
PLATFORM_LINE = re.compile(r"^Platform: *([A-Za-z0-9_-]+) *$", re.MULTILINE)
EXPLICIT_PRIVATE = re.compile(r"\[private\]|\b(?:private|privately|confidential)\b", re.IGNORECASE)
REASONING_WORDS = re.compile(
    r"\b(?:plan|planning|compare|comparison|analy[sz]e|analysis|strategy|strategi[sz]e|step[- ]by[- ]step|"
    r"pros and cons|trade-?offs?|prioriti[sz]e|evaluate|brainstorm|prepare me|mock interview|"
    r"explain why|why does|why do|why is|derive|prove)\b",
    re.IGNORECASE)
# Chat requests that need a tool to be carried out go to the cloud.
ACTION_WORDS = re.compile(
    r"\b(?:remember|forget|memori[sz]e|note (?:that|down)|save (?:this|that)|update my|remind(?: me)?|reminders?|"
    r"draft|reply to|send|search|look up|google|check my|inbox|unread|e-?mails?|calendar|schedule|meetings?|"
    r"weather|forecast|news)\b",
    re.IGNORECASE)
# Chat questions about Morgan's own information go to the cloud: answering them means
# using the profile and memory in the system prompt, and local Gemma got 1 of 3 right on
# "Where is my favorite study spot?" (2026-11-13, container, API server). A bare "me" is left out:
# "Give me a one-line note" asks nothing about Morgan.
PERSONAL_WORDS = re.compile(r"\b(?:my|mine|myself|i|i'm|i've|i'd|i'll)\b|\babout me\b", re.IGNORECASE)
SIMPLE_MAX_CHARS = 200     # a short chat message, e.g. "What does RSVP stand for?"
REASONING_MIN_CHARS = 600  # a long, detailed request is treated as reasoning-heavy


@dataclass
class Features:
    source: str = "unknown"          # telegram / cli / cron / hermes_aux / unknown
    task_type: str = "chat"          # task marker name, "session_title", or "chat"
    task_marker: str | None = None
    n_messages: int = 0
    n_tools: int = 0
    tool_names: list = field(default_factory=list)
    approx_tokens: int = 0
    last_user_chars: int = 0
    privacy: bool = False
    privacy_reason: str | None = None
    reasoning: bool = False
    reasoning_reason: str | None = None
    action: bool = False             # chat request that needs a tool
    action_reason: str | None = None
    personal: bool = False           # chat question about Morgan's own information
    personal_reason: str | None = None
    simple: bool = False
    simple_reason: str | None = None

    def to_log(self):
        return asdict(self)


@dataclass
class Decision:
    route: str            # "cloud", "local" or "none" (nothing is sent; a fixed reply is returned)
    rule: str             # which rule matched, e.g. "2-privacy"
    reason: str           # human-readable explanation for the routing log
    allow_cloud_fallback: bool = True   # may a failed local attempt be retried on the cloud?
    allow_local_fallback: bool = True   # may a failed cloud attempt be retried locally?


def _text(content):
    if isinstance(content, list):  # multi-part content
        return "".join(p.get("text", "") for p in content if isinstance(p, dict))
    return content or ""


def _called_tools(message):
    """Names of tools an assistant message invoked, looking inside Hermes' tool_call wrapper."""
    names = []
    for tc in message.get("tool_calls") or []:
        fn = tc.get("function") or {}
        name = fn.get("name")
        if name == "tool_call":  # tool-search mode: {"calls": [{"name": ..., "arguments": ...}]}
            args = fn.get("arguments")
            try:
                args = json.loads(args) if isinstance(args, str) else (args or {})
            except json.JSONDecodeError:
                args = {}
            names += [c.get("name") for c in args.get("calls") or [] if isinstance(c, dict)]
        elif name:
            names.append(name)
    return names


def extract_features(body, local_max_tokens):
    msgs = body.get("messages") or []
    tools = body.get("tools") or []
    f = Features(n_messages=len(msgs), n_tools=len(tools),
                 tool_names=[(t.get("function") or {}).get("name") for t in tools])
    chars = len(json.dumps(tools)) if tools else 0
    system, last_user, markers, called, marked_private = "", "", [], [], []
    for m in msgs:
        text = _text(m.get("content"))
        chars += len(text) + (len(json.dumps(m["tool_calls"])) if m.get("tool_calls") else 0)
        role = m.get("role")
        if role == "system" and not system:
            system = text
        elif role == "user":
            last_user = text
            markers += TASK_MARKER.findall(text)
            marked_private.append(bool(EXPLICIT_PRIVATE.search(text)))
        elif role == "assistant":
            called += _called_tools(m)
    f.approx_tokens = chars // 4  # rough: about 4 characters per token
    f.last_user_chars = len(last_user)

    platform = PLATFORM_LINE.search(system)
    fmt = (body.get("response_format") or {}).get("json_schema") or {}
    if fmt.get("name") == "session_title" or system.startswith("You name chat sessions"):
        f.source, f.task_type = "hermes_aux", "session_title"
    elif platform:
        f.source = platform.group(1).lower()
    if markers:
        f.task_marker = markers[-1]
        f.task_type = markers[-1]
        if f.source == "unknown":
            f.source = "cron"
    flags = TASKS.get(f.task_marker or "", {})

    private_called = sorted({n for n in called if n in PRIVATE_TOOLS})
    if flags.get("privacy"):
        f.privacy, f.privacy_reason = True, f"task {f.task_marker} handles email content"
    elif private_called:
        f.privacy, f.privacy_reason = True, f"history contains output of {', '.join(private_called)}"
    elif any(marked_private):
        # The whole history goes to the model, so a message marked private keeps every later turn
        # of the conversation private, not only the turn that carries the word.
        f.privacy, f.privacy_reason = True, ("user marked the request private" if marked_private[-1]
                                             else "an earlier message in this conversation was marked private")

    word = REASONING_WORDS.search(last_user)
    if flags.get("reasoning"):
        f.reasoning, f.reasoning_reason = True, f"task {f.task_marker} combines several sources"
    elif word and f.task_type == "chat":
        f.reasoning, f.reasoning_reason = True, f"request asks to {word.group(0).lower()!r}"
    elif f.last_user_chars >= REASONING_MIN_CHARS and f.task_type == "chat":
        f.reasoning, f.reasoning_reason = True, f"long request ({f.last_user_chars} chars)"

    act = ACTION_WORDS.search(last_user)
    if act and f.task_type == "chat":
        f.action, f.action_reason = True, f"asks for an action that needs a tool ({act.group(0).lower()!r})"
    own = PERSONAL_WORDS.search(last_user)
    if own and f.task_type == "chat":
        f.personal, f.personal_reason = True, f"asks about Morgan's own information ({own.group(0).lower()!r})"

    if flags.get("simple"):
        f.simple, f.simple_reason = True, f"task {f.task_marker} is a short classification or summary"
    elif f.task_type == "session_title":
        f.simple, f.simple_reason = True, "session title (3-7 words)"
    elif f.task_type == "chat" and not (f.reasoning or f.action or f.personal) and 0 < f.last_user_chars <= SIMPLE_MAX_CHARS:
        f.simple, f.simple_reason = True, f"short message ({f.last_user_chars} chars)"
    if f.approx_tokens > local_max_tokens:
        f.simple = False
    return f


def decide(f, local_ok, simulated_limit, cloud_cooldown, local_max_tokens):
    """Apply the rules in order. `cloud_cooldown` is a real 429/5xx seen recently."""
    limited = simulated_limit or cloud_cooldown
    why_limited = "cloud rate limit simulated (flag file)" if simulated_limit else "cloud in cooldown after 429/5xx"
    if limited:
        if local_ok:
            return Decision("local", "1-rate-limit", why_limited + " -> local",
                            allow_cloud_fallback=not simulated_limit and not f.privacy)
        if f.privacy:
            return Decision("none", "2-privacy-blocked",
                            f"{why_limited}; private ({f.privacy_reason}) and local unavailable -> not sent")
        if simulated_limit:
            return Decision("none", "1-rate-limit-no-local", why_limited + "; local unavailable -> no model")
        # A cooldown is only our guess that the cloud is still failing; try it rather than fail outright.
        return Decision("cloud", "1-cooldown-local-down", why_limited + "; local unavailable -> try cloud anyway",
                        allow_local_fallback=False)
    if f.privacy:
        if local_ok:
            return Decision("local", "2-privacy", f"private ({f.privacy_reason}) -> local", allow_cloud_fallback=False)
        return Decision("none", "2-privacy-blocked",
                        f"private ({f.privacy_reason}) and local unavailable -> not sent to cloud")
    if f.approx_tokens > local_max_tokens:
        return Decision("cloud", "3-long-context", f"~{f.approx_tokens} tokens > local limit {local_max_tokens} -> cloud",
                        allow_local_fallback=False)
    if f.reasoning:
        return Decision("cloud", "3-reasoning", f"reasoning-heavy ({f.reasoning_reason}) -> cloud")
    if f.action:
        return Decision("cloud", "3-tool-action", f"multi-step tool use ({f.action_reason}) -> cloud")
    if f.personal:
        return Decision("cloud", "3-personal", f"needs the profile and memory ({f.personal_reason}) -> cloud")
    if f.simple:
        if local_ok:
            return Decision("local", "4-simple", f"simple ({f.simple_reason}) -> local")
        return Decision("cloud", "5-default", f"simple ({f.simple_reason}) but local unavailable -> cloud",
                        allow_local_fallback=False)
    return Decision("cloud", "5-default", "no local-suited property -> cloud")
