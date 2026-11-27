# Performance comparison: cloud NIM vs local Gemma 4

Assignment §5, deliverable 4: "Response time, output quality, and cost analysis between your cloud
model … and local Gemma 4, across at least three task types you route between. Include your routing
decisions and evidence they were correct." §3.7 adds: "Measure a full agent turn with tools, not only
a chat reply". §3.2 asks which Gemma thinking setting was used, and §4.2 asks for the reason for the
memory allocation.

**Summary.** Four task types were measured on both models with full Hermes agent turns, cold and warm.

| Task type | Routed to | Verdict from the data |
|---|---|---|
| Simple chat question | local (`4-simple`) | Local is faster when warm (2.7 s vs 4.2 s) and saves cloud quota, but was wrong 4 times in 17 (cloud 0 in 12). Kept for the run; a known limitation |
| Single tool lookup (calendar) | cloud (`3-tool-action`) | Both models 100% correct; local is faster when warm. The rule is broader than this case needs. It exists for multi-step tool use, where local Gemma failed in earlier tests (see section 5) |
| Summarise a private email | local (`2-privacy`) | Required for privacy. Facts were equally correct on both models (5/5), so privacy costs little quality here |
| Morning briefing (multi-source) | cloud (`3-reasoning`) | Correct decision: cloud 7/7 facts in 4 of 4 runs; local averaged 4.2/7 and invented details in 5 of 5 runs |

## 1. Setup

| Item | Value |
|---|---|
| Cloud model | NVIDIA NIM `nvidia/nemotron-3-ultra-550b-a55b` (reasoning on, the model's default) |
| Local model | Gemma 4 E2B as `gemma4-a3:e2b` (5.2B parameters, nvfp4, `num_ctx` 65536) in Ollama 0.40.16, MLX runner, 100% GPU, 7.5 GB loaded |
| Gemma thinking | Off: the routing proxy sets `reasoning_effort: "none"` on every local request (router/providers.py `adapt_for_local`) |
| Laptop | Apple M2, 8 cores, 16 GB RAM, on mains power |
| Agent | Hermes v0.21.5 with this repository's config, plugin, skills, SOUL.md and memory seed |
| When | 2026-11-14, 21:57–22:08 America/Los_Angeles (during the 48-hour run) |

**Method.** Two separate Hermes homes were built from this repository with
`scripts/install_hermes_files.sh`, so tools, skills and persona match the deployment.
- *Cloud:* the same config with the custom provider pointed straight at NIM. In production the
  routing proxy forwards cloud requests unchanged, adding only a 16,384-token output cap.
- *Local:* the unchanged config, going through the laptop's own routing proxy with that proxy's
  rate-limit flag on. Every call therefore reached Gemma with exactly the production adaptation
  (rule `1-rate-limit`). The deployed instance was not touched.

Every run is one full agent turn in a fresh Hermes process (`hermes -z PROMPT --usage-file F`). For
each run we recorded: wall time, model calls, token counts, the tools called (from Hermes' session
database) and the answer. Local runs also recorded the proxy's routing log line for every call.

**Cold and warm.**
- *Local cold:* the model was unloaded first (`ollama stop`), so the time includes loading it.
- *Local warm:* the run started right after another one, with the model loaded and Ollama's prompt
  cache warm.
- *Cloud:* there is no model to load. NIM still served most prompt tokens from its prompt cache
  (for example 4,384 of 5,755) on all but two runs:
  - the very first call of the evening took 5.8 s with 0 cached tokens; warm calls of the same task
    took 4.0–7.1 s;
  - the first briefing run had no cached tokens either, because its prompt differs (three skills
    preloaded). It took 19.1 s, against 18.0–21.1 s for the repeats.

  Cloud times below are therefore split into the first run of each task and repeats.

**Grading.** All test data is synthetic, so the correct answers are known: the test calendar, and 9
unread emails of which one, from a hiring manager, is urgent. Each answer was graded against them,
using the criteria in section 3.

## 2. Task types and routing decisions

| # | Task type | Prompt used | Rule | Route | Property used (§3.3) |
|---|---|---|---|---|---|
| 1 | Simple chat question | "What does RSVP stand for?" and 4 more short questions (section 3.1) | `4-simple` | local | Short (≤ 200 characters), no reasoning, action or personal words |
| 2 | Single tool lookup | "What's on my calendar tomorrow?" | `3-tool-action` | cloud | Needs a tool ("calendar") |
| 3 | Private email | "Read Daniel's email about interview times and summarize it in two sentences." | `3-tool-action`, then `2-privacy` after `read_email` | cloud, then local | Privacy: once an email body is in the conversation, every later call is local and may not fall back to the cloud |
| 4 | Morning briefing | The exact prompt of the 07:30 cron job (`scripts/setup_cron_jobs.sh`), with the three skills preloaded as in the cron job | `3-reasoning` | cloud | Reasoning depth: combines calendar, email, weather and deadlines |

For task 3 the comparison also ran the whole turn on the cloud model. That used only the synthetic
test email. In production the email body never reaches the cloud: rule `2-privacy` has no cloud
fallback.

## 3. Results

Times are wall-clock seconds for the whole agent turn, median (min–max). Token counts are medians
per run from Hermes' usage report. For the cloud, prompt tokens include NIM's cached tokens.

| Task | Model | Runs | First / cold | Warm | Model calls | Cloud prompt / output tokens | Quality |
|---|---|---|---|---|---|---|---|
| 1 Simple | cloud | 12 | 4.9 (3.3–20.9), n=5 | 4.2 (3.4–7.1), n=7 | 1 | 5,755 / 52 | 12/12 correct |
| 1 Simple | local | 17 | 11.1 (10.0–12.5), n=6 | 2.7 (2.2–8.3), n=11 | 1 | — | 13/17 correct |
| 2 Calendar | cloud | 4 | 9.5, n=1 | 8.8 (8.2–10.2), n=3 | 2 | 11,709 / 212 | 4/4 correct |
| 2 Calendar | local | 5 | 14.2 (13.5–14.9), n=2 | 4.8 (4.3–5.5), n=3 | 2 | — | 5/5 correct |
| 3 Email | cloud | 4 | 9.1, n=1 | 11.9 (10.7–15.2), n=3 | 3 | 18,831 / 198 | facts 4/4; two sentences 2/4 |
| 3 Email | local | 5 | 18.8 (18.3–19.2), n=2 | 8.0 (7.9–8.9), n=3 | 3 | — | facts 5/5; two sentences 2/5 |
| 4 Briefing | cloud | 4 | 19.1, n=1 | 18.1 (18.0–21.1), n=3 | 2 | 16,195 / 714 | 7.0/7 facts (all runs 7) |
| 4 Briefing | local | 5 | 25.0 (23.8–26.2), n=2 | 12.4 (11.6–13.2), n=3 | 2 | — | 4.2/7 facts (4–5) |

Both models called the same tools in every run, with one exception: one local run of task 1 called
`web_search` for "What does RSVP stand for?" without needing it. Local token counts are not shown
because Ollama reports only the prompt tokens it had to process; on warm runs its prompt cache
covered almost all of them. Cloud output tokens include reasoning tokens (median 32, 116, 89 and 372
for tasks 1–4).

### 3.1 Task 1: simple questions

Correct answers: RSVP = "Répondez s'il vous plaît"; 2.5 hours = 150 minutes; the capital of
Australia is Canberra; "thank you" = "gracias"; API = Application Programming Interface.

| Prompt | Cloud correct | Local correct | Local wrong answers |
|---|---|---|---|
| What does RSVP stand for? | 4/4 | 2/5 | `rsvp` (one output token) in 3 runs, cold and warm |
| How many minutes are in 2.5 hours? | 2/2 | 3/3 | — |
| What is the capital of Australia? | 2/2 | 3/3 | — |
| Translate 'thank you' into Spanish. | 2/2 | 2/3 | `* thank you en español` |
| What does API stand for? | 2/2 | 3/3 | — |

The proxy marked every local answer as successful. A one-word answer is neither empty nor a tool
call written as text, so its answer checks (Setup Rec §4.10) do not catch it.

### 3.2 Task 3: email summary

Five facts were checked: a 60-minute technical interview; next week; two or three times; Monday to
Thursday; 9 AM–5 PM Pacific. Every run on both models had all five.

The request also asked for "two sentences". Results:
- Cloud: two runs wrote one long sentence.
- Local: every run started with a line such as "Here are the two sentences summarizing Daniel's
  email:". Three of the five runs added a follow-up question or an action list.

### 3.3 Task 4: morning briefing

Seven facts were checked against the test data for 2026-11-14:
1. no interviews today;
2. the 13:00–15:00 work session;
3. both free gaps (08:00–13:00 and 15:00–20:00);
4. Daniel's email as the only urgent one;
5. "8 other" unread emails;
6. high, low and chance of rain;
7. both deadlines in the next three days (CS 610 PS4 on 11-14, the project milestone on 11-16).

| Model | Facts per run | Always missed | Other problems |
|---|---|---|---|
| cloud | 7, 7, 7, 7 | — | — |
| local | 4, 4, 4, 5, 4 | the 11-16 deadline (0/5) and the count of other emails (0/5) | a free gap missing in 2/5; the career-fair reminder labelled urgent in 2/5; "rain after 3 PM" or "in the afternoon" in 5/5 |

The rain timing is invented. The `weather_forecast` tool asks Open-Meteo only for current conditions
and daily values (weather.py: `daily` = code, max, min, precipitation probability). No hourly data
reached the model. The phrase matches the example in the weather-brief skill, which the briefing
preloads: "rain after 3 pm: bring an umbrella to the interview". The local model copied the example
as if it were data; the cloud model never did.

## 4. Were the routing decisions correct?

**1. Simple questions → local.**
- Local warm is faster than the cloud (median 2.7 s vs 4.2 s), costs nothing and leaves the NIM
  trial quota for heavier work.
- But it was wrong in 4 of 17 runs, all on two prompts, and it was cold (about 11 s) whenever the
  model had been unloaded. Ollama unloads it after 5 idle minutes. In production local chat requests
  are rare, so they are often cold: the meeting reminder took 11.2 s and the rehearsed RSVP question
  13.8 s.
- Verdict: this decision trades quality for latency and quota. It is right for the session titles
  and the meeting reminder, which are fixed-format tasks. Gemma handled all 8 of those in production,
  6 of them in under a second; the other two were cold (8.0 s and 11.2 s). It is weaker for open chat
  questions. The rule was not changed
  during the 48-hour run. A possible improvement is to treat a one- or two-word answer to a question
  as a failed answer and retry it on the cloud.

**2. Single tool lookup → cloud.**
- Both models were always correct, and local warm was faster (4.8 s vs 8.8 s).
- On this task alone the evidence does not require the cloud. The rule is deliberately broad because
  the same keyword covers multi-step tool use, where local Gemma failed in earlier tests (section 5):
  - writing memory: 0/6;
  - requesting a send after drafting: 0/4;
  - answering from memory: 1/3;
  - and the briefing below.
- Verdict: correct as a conservative rule. Its cost is about 4 s and one or two NIM requests on
  simple lookups.

**3. Private email → local.**
- Privacy decides this one: the email body must not leave the laptop.
- The measurement shows the price is small: the same five facts on both models, and local was faster
  when warm (8.0 s vs 11.9 s). Its weaknesses were format only (an extra lead-in line, an unsolicited
  question).
- Verdict: correct.

**4. Morning briefing → cloud.**
- Local was faster (12.4 s vs 18.1 s warm) but never complete: it always dropped the look-ahead
  deadline and the email count, and invented rain timing in every run.
- The briefing is a scheduled message; nobody waits for it, so accuracy matters more than seconds.
- Verdict: correct.

**Rate-limit state and long context** were not part of this measurement, but both are exercised:
- *Rate limit:* rule `1-rate-limit` produced every local measurement above. On the deployment, the
  simulated rate limit took effect within about 14 s of setting the flag. The calendar question was
  then answered correctly by Gemma (2026-11-14 19:17).
- *Long context:* rule `3-long-context` sends requests over 16,000 estimated tokens to the cloud. The
  agent prompts here were 5.8–8.1K tokens per call, so it never fired.

## 5. Earlier measurements that support the rules (same project, 2026-11-12 to 11-13)

| What | Result | Rule it supports |
|---|---|---|
| "Remember …" requests answered by local Gemma (6 different facts, rate-limit simulation on) | memory tool called 0/6; half of the replies still said "saved" | Memory requests go to the cloud (`3-tool-action`) |
| "Where is my favorite study spot?" after a restart, through the API server | local 1/3 correct; after routing to the cloud 3/3 | Questions about the user go to the cloud (`3-personal`) |
| "Draft a reply … then send it", run entirely on Gemma | draft saved 4/4, draft id shown 3/4, `request_send` called 0/4 | Draft and send requests start on the cloud (`3-tool-action`). After drafting, the conversation is private and stays local, so the demo asks for the send in a new conversation |
| Drafting with Hermes tool search on vs off (local) | drafts saved 0/5 vs 5/5 | Tool search is off (config.yaml) |
| Gemma thinking on vs off, one tool call | about 7× faster with thinking off | `reasoning_effort: "none"` for every local request |

## 6. Production traffic during the 48-hour run

These are the routing decisions logged by the deployment from the window start (2026-11-14 00:02 UTC)
to 22:10 PT that day, from Cloud Logging. They include the scheduled jobs and a rehearsal of the
demo messages through the API server at 19:10–19:18. All 35 calls succeeded.

| Source | Task | Rule | Route | Calls | Median latency per call |
|---|---|---|---|---|---|
| api_server | chat | `3-tool-action` | cloud | 10 | 2.8 s |
| hermes_aux | session title | `4-simple` | local | 7 | 0.5 s |
| cron | evening recap | `3-reasoning` | cloud | 4 | 6.9 s |
| api_server | chat | `3-reasoning` | cloud | 4 | 2.3 s |
| api_server | chat | `2-privacy` | local | 3 | 6.5 s |
| api_server | chat | `4-simple` | local | 2 | 7.8 s |
| api_server | chat | `1-rate-limit` (simulated) | local | 2 | 0.9 s |
| cron | morning briefing | `3-reasoning` | cloud | 2 | 10.0 s |
| cron | meeting reminder | `4-simple` | local | 1 | 11.2 s |

Latency here is per model call, not per agent turn.

The cloud is not always this fast. On 2026-11-13 the Ultra endpoint was overloaded (48–105 s per
call, occasional 503s). Since then the proxy moves to the faster `nemotron-3.5-lightning` model when
Ultra produces no output within 20 s. That fallback did not trigger in the window
covered here.

## 7. Cost

| Cost item | Depends on routing? | Amount |
|---|---|---|
| NIM tokens | yes | **$0**. The build.nvidia.com catalog is a free trial: the [NVIDIA NIM FAQ](https://forums.developer.nvidia.com/t/nvidia-nim-faq/300317) says the number of calls allowed "is designed to serve evaluation and prototyping needs only" and that "the rate of requests will vary per model". Developers commonly report about 40 requests per minute (not an official figure). Hermes' usage report gives `estimated_cost_usd: 0.0` |
| Local inference | yes | $0 per token. The laptop must stay on for the whole run; electricity was not measured |
| Cloud Run instance (1 vCPU, 1 GiB, always on) | no | Cloud Billing Catalog, us-west2, effective 2026-11-14: "Instances CPU" $0.000000324 per second and "Instances Memory" $0.000002316 per GiB-second, about $0.23 per day. The CPU figure is far below the instance-based rate for services ($0.0000216 per vCPU-second, which would make about $2.07 per day). The billing report after the run gives the actual charge |

What routing changes is therefore not dollars but the NIM trial quota and the data that leaves the
laptop. Each request kept local saves one NIM call per model step: 1 for a simple question, 2 for a
calendar lookup, 3 for an email summary. A cloud agent turn here used 5.8–18.8K prompt tokens (mostly
the system prompt and tool definitions, largely served from NIM's prompt cache) and 50–700 output
tokens. On 2026-11-12 one uncapped NIM call reasoned for 131,072 tokens over 43 minutes. The proxy now
caps cloud output at 16,384 tokens.

**Why 1 GiB.** §4.2: "Use 1 GiB RAM as a low-cost starting point; 2 GiB is permitted when needed …
Record the reason for the selected memory allocation in your report … An instance that exceeds its
memory allocation is terminated." 1 GiB is enough because the container runs no model: inference
happens on NIM or on the laptop, and the container holds only Hermes, the routing proxy and
`tailscaled`. In the 48-hour window (2026-11-14T00:02:44Z to 2026-11-16T00:02:44Z) all 16 container exits
were the planned three-hourly restarts with exit code 0; no child process exited, no error event was
logged, and no instance was terminated ([deployment evidence](deployment_evidence.md)).

## 8. Limitations of this measurement

- Small samples: 4–5 runs per cell, 12–17 for simple questions, one evening, one laptop. NIM
  latency depends on its load (see section 6).
- Cloud runs went straight to NIM. Production adds the proxy hop (milliseconds) and the output cap.
- Grading was done by one rater (the AI assistant used in development) against the known test data
  with the criteria above. The answers and per-run records were kept locally; they are not part of
  the submission.
- Local cold times include loading a 7.5 GB model on an M2 with 16 GB RAM. A machine with less memory
  would be slower.
