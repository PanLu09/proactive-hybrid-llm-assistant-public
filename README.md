# Proactive personal assistant on Cloud Run Instances (CSCI 599, Assignment 3)

A Hermes-based assistant for a fictitious student, Morgan Hale, reachable on Telegram and through
an OpenAI-compatible HTTPS API. It runs as one container on a Google Cloud Run Instance and sends
every model request through its own routing proxy, which picks NVIDIA NIM in the cloud or Gemma 4
on the student's laptop (over Tailscale) per request.

All accounts and data are dedicated test resources with synthetic content: a test Gmail inbox, a
test Google Calendar and an invented persona ([personalization/persona.md](personalization/persona.md)).

## What it does

| Feature (§2.4) | How |
|---|---|
| Morning briefing | Cron job at 07:30 America/Los_Angeles: today's interviews, other events and free gaps, urgent and unread email (sender and subject only), weather, deadlines in the next three days |
| End-of-day recap | Cron job at 21:00: what the assistant did today (from its own logs), drafts and urgent mail waiting for a decision, tomorrow's first event and deadlines |
| Proactive alerts | Every 10 minutes a script checks the calendar; a meeting that starts within 30 minutes is announced once ("Meeting at 15:00-16:00 …. Want me to pull related emails?") |
| Email integration | List unread, read, draft replies; sending only after Morgan presses **Send** in Telegram (human approval gate with a recipient allowlist) |
| Skills | `a3-email`, `a3-calendar`, `weather-brief` (ours), Hermes' web search (Tavily) |
| Memory | Hermes memory files, seeded from the persona; kept across restarts through bucket snapshots |

## Architecture

```mermaid
flowchart LR
    U[Morgan on Telegram] <--> TG[Telegram Bot API]
    G[Grader in Chrome, with API key] -->|HTTPS| WEB

    subgraph CR[Cloud Run Instance, one container]
        SV[supervisor.py]
        WEB[Web chat web_ui.py :8080]
        API[Hermes API server 127.0.0.1:8081]
        GW[Hermes gateway and cron scheduler]
        PL[a3-assistant plugin]
        RT[Routing proxy 127.0.0.1:8088]
        TS[tailscaled userspace, SOCKS5 127.0.0.1:1055]
    end

    TG <--> GW
    WEB -->|chat and health| API
    API --> GW
    GW -.->|delivered reminders, briefings, recaps| WEB
    GW --> PL
    GW -->|every model request| RT
    RT -->|primary| ULTRA[NIM Nemotron 3 Ultra]
    RT -->|fallback| LIGHT[NIM Nemotron 3.5 Lightning]
    RT -->|local route| TS
    TS -->|tailnet, TCP 11434 only| SERVE[Tailscale Serve on the laptop]
    SERVE --> OLL[Ollama gemma4-a3:e2b on 127.0.0.1:11434]
    PL -->|IMAP and SMTP| GM[Test Gmail]
    PL -->|private ICS feed| CAL[Test Google Calendar]
    SV -->|snapshot every 15 min| BK[(Cloud Storage bucket)]
    SM[Secret Manager] -.->|environment at start| CR
```

**Routing** ([router/rules.py](router/rules.py), rules applied in order, every decision logged with
its reason):

1. Cloud rate-limited (a real 429/5xx cooldown, or the simulation flag) → local Gemma.
2. Private (the history contains an email body, an email-triage task, or any user message in the
   conversation says "private") → local only, never the cloud; refused with a message when the
   laptop is offline.
3. Long context, reasoning-heavy tasks (briefing, recap, planning), chat requests that need a tool,
   and questions about Morgan's own information → cloud.
4. Short, simple messages and session titles → local.
5. Everything else → cloud.

The cloud has two models: Nemotron 3 Ultra first, Nemotron 3.5 Lightning when Ultra answers
429/5xx, cannot be reached, or produces no output within 20 seconds; Ultra is then skipped for 10
minutes. Only when Lightning fails as well does a request fall back to local Gemma. Every answer is
read in full and checked before it reaches Hermes (an empty answer, or a tool call written as text,
is retried rather than delivered).

## Grader access

Open the Cloud Run Instance URL from the Brightspace submission in Chrome. The page is a small chat
window ([container/web_ui.py](container/web_ui.py), adapted from the course's `web_ui.py`). Paste the
API key from Brightspace into the API Key field, click Save, and chat. `<URL>/health` shows the
Hermes version the instance runs.

- Hermes' API server listens inside the container only (127.0.0.1:8081); the web chat forwards
  `/v1/*` and `/health` to it. Requests without the key, or with a wrong key, get HTTP 401. The key
  also works with any OpenAI-compatible client, for example:

  ```sh
  URL=https://<instance URL from Brightspace>
  KEY=<API key from Brightspace>
  curl -s "$URL/v1/chat/completions" -H "Authorization: Bearer $KEY" -H "Content-Type: application/json" \
    -d '{"model": "hermes-agent", "messages": [{"role": "user", "content": "What is on my calendar on Monday 2026-11-16?"}]}'
  ```

- Replies are not streamed: each one appears when it is complete. The first reply after the instance
  starts can take about 45 seconds while Hermes loads; later ones take seconds (measured after the
  redeploy: 45.3 s, then 2.0 s). Reloading the page starts a new conversation.
- **Sending email is blocked in the web chat.** Every send needs a human to press Send on an
  approval message (§2.3), and the web chat cannot show approval buttons. A request to send is
  answered at once that the send was blocked; the draft stays saved and can be sent from Morgan's
  Telegram chat.

### Proactive messages, and how to check an alert

Scheduled messages go to Morgan's Telegram chat and also appear in the web chat:

- morning briefing at 07:30 and end-of-day recap at 21:00 (America/Los_Angeles);
- meeting reminders: every 10 minutes the scheduler checks the test calendar, and a meeting that
  starts within the next 30 minutes is announced once.

While the web chat is open with a saved key, it asks for newly delivered messages every 20 seconds
and shows each one as a "Proactive …" message, without being asked. When the page opens, it first
lists the messages delivered in the last 24 hours.

To check the alert: sign in to the test calendar (credentials in Brightspace), add a meeting that
starts 30–40 minutes later, and keep the web chat open with the key saved. The reminder arrives at
the first 10-minute check within 30 minutes of the start, once Google has updated the calendar's
private ICS feed. A page opened later still lists it.

### When the laptop is offline (the likely case while grading)

- Tasks that may use the cloud are answered by the cloud model (short questions, meeting reminders
  and the other jobs included).
- **Private tasks are held, never sent to the cloud.** A request whose history contains an email body,
  an email-triage task, or a user message containing the word `private`, `privately` or `confidential` (or `[private]`)
  is answered "The local model is
  offline, so this request was not processed: it contains private content and is never sent to the
  cloud model." The routing log records it with route `none`, status `blocked` and rule
  `2-privacy-blocked`. The router enforces this ([router/rules.py](router/rules.py), rule 2), so
  private email content does not go to the cloud (Setup Rec §4.10). Every request carries the whole
  conversation, so one such message keeps the rest of that conversation private, and later questions
  in it are held too. `/new` in Telegram, or reloading the web chat page, starts a new conversation.
- The health check logs "laptop offline" and does not restart networking.
- While graders test, nothing restarts the container: planned restarts are off
  (`A3_PLANNED_RESTARTS=off`), and self-repair may restart Tailscale but not the container
  (`A3_SELF_HEAL_MIN_HOURS=10000000`). With the laptop online but Ollama not running, the health check
  cannot reach Ollama; a container restart would not fix that and would interrupt the web chat.

The 48-hour run (2026-11-14T00:02:44Z to 2026-11-16T00:02:44Z) ran with the laptop online and planned
restarts on.

## Repository layout

| Path | Contents |
|---|---|
| [router/](router/) | Hybrid routing proxy: rules, NIM and Ollama clients, SOCKS5, health and cooldowns, tests |
| [hermes/config.yaml](hermes/config.yaml) | Hermes configuration (toolsets, providers, memory, security settings) |
| [hermes/plugins/a3-assistant/](hermes/plugins/a3-assistant/) | Our plugin: email, calendar and weather tools, approval gate, Telegram buttons |
| [hermes/scripts/](hermes/scripts/) | Scripts run by cron jobs: meeting window check, activity summary for the recap |
| [skills/](skills/) | `a3-email`, `a3-calendar`, `weather-brief` |
| [personalization/](personalization/) | `SOUL.md`, the memory seed `memories/USER.md`, the memory after the 48-hour run ([after_48h_run/USER.md](personalization/after_48h_run/USER.md), from the final snapshot), and the persona they come from |
| [container/supervisor.py](container/supervisor.py), [container/web_ui.py](container/web_ui.py), [Dockerfile](Dockerfile) | Container entrypoint, grader web chat (adapted from the course file), image |
| [scripts/](scripts/) | Install Hermes files, create cron jobs, build the container environment file, seed test data, rate-limit simulation |
| [tailscale/policy.hujson](tailscale/policy.hujson) | Tailnet access policy (the laptop's IP is a placeholder) |
| [local/](local/) | Ollama Modelfile for `gemma4-a3:e2b` (64K context) and its check script |
| [tests/](tests/) | Plugin, cron script and supervisor tests |
| [PROCESS_LOG.md](PROCESS_LOG.md) | How AI tools were used in development: tools, narrative, code attribution, verification |
| [docs/](docs/) | [Deployment evidence (48-hour run)](docs/deployment_evidence.md), [performance comparison](docs/performance_report.md), [security audit](docs/security_audit.md), [published skill: fresh-install transcript](docs/skill_tap_transcript.md) |
| [.env.example](.env.example) | Every setting and secret name, with placeholders |

## Platform and extension points

- Hermes Agent v0.21.5 (tag `v2026.9.24`, MIT), installed unmodified from the upstream tag with
  `uv sync --frozen --extra messaging`. Nothing in Hermes is patched.
- Our code plugs in through Hermes' documented extension points: a `custom` OpenAI-compatible
  provider pointing at the routing proxy; a plugin (`ctx.register_tool`, `ctx.register_command`,
  `ctx.register_telegram_handler`); skills in `HERMES_HOME/skills`; `SOUL.md` and memory files; cron
  jobs created with `hermes cron create` (`--skill`, `--script`).
- Tailscale binaries are copied from the official `tailscale/tailscale:v1.104.4` image.

## Published skill (advanced integration, §7.2)

`weather-brief` is published as a Hermes skill tap:

- Public location: [github.com/PanLu09/hermes-weather-brief](https://github.com/PanLu09/hermes-weather-brief)
- Pinned version: tag `v0.1.1`, commit `86a5d8bfbd1a75c7c56d5e08d9c695e249362f1a`
- Install:

  ```sh
  hermes skills tap add PanLu09/hermes-weather-brief
  hermes skills install PanLu09/hermes-weather-brief/skills/weather-brief
  ```

- Transcript of installing and running it on a fresh Hermes install:
  [docs/skill_tap_transcript.md](docs/skill_tap_transcript.md)

## Run it

### 1. Laptop: local model and tailnet

```sh
ollama create gemma4-a3:e2b -f local/Modelfile        # Gemma 4 E2B with a 65,536-token context
tailscale serve --bg --tcp=11434 tcp://127.0.0.1:11434
```

Ollama must listen on `127.0.0.1` only. Apply [tailscale/policy.hujson](tailscale/policy.hujson) in the
Tailscale admin console (replace `100.x.y.z`), then create an auth key: reusable, ephemeral, tag
`tag:a3-agent`. Keep the laptop awake during the run (`caffeinate -dims`).

### 2. Configuration

Copy `.env.example` to `.env` and fill it in, then build the container environment file (values are
never printed; a random `API_SERVER_KEY` is generated if missing):

```sh
python3 scripts/make_container_env.py --hermes-env <path to a Hermes .env with the mail and calendar settings>
```

### 3. Try the container locally

```sh
docker build -t a3-assistant .
docker run -d --name a3 --env-file .env.container -v "$PWD/state/container-bucket:/mnt/agent-state" \
  -p 127.0.0.1:8080:8080 --cap-drop=ALL --security-opt no-new-privileges --memory=1g a3-assistant
docker logs a3 | grep hw3-supervisor        # start, tailscale_up, isolation_report, restore, ready, heartbeat
```

### 4. Deploy to Cloud Run Instances

Region must support Instances (not us-central1, us-east1 or europe-west1). The commands below use
`us-west2`; `PROJECT` is your project ID.

```sh
gcloud services enable run.googleapis.com artifactregistry.googleapis.com cloudbuild.googleapis.com \
  secretmanager.googleapis.com storage.googleapis.com iam.googleapis.com
gcloud artifacts repositories create a3 --repository-format=docker --location=us-west2
gcloud builds submit --region=us-west2 --tag us-west2-docker.pkg.dev/PROJECT/a3/assistant:TAG .

gcloud iam service-accounts create a3-agent-runtime
gcloud storage buckets create gs://PROJECT-a3-agent-state --location=us-west2 \
  --uniform-bucket-level-access --public-access-prevention
gcloud storage buckets add-iam-policy-binding gs://PROJECT-a3-agent-state \
  --member=serviceAccount:a3-agent-runtime@PROJECT.iam.gserviceaccount.com --role=roles/storage.objectUser
```

Store each of these as a Secret Manager secret of the same name and grant the runtime account
`roles/secretmanager.secretAccessor` on it: `NVIDIA_API_KEY`, `TELEGRAM_BOT_TOKEN`, `TAVILY_API_KEY`,
`GMAIL_ADDRESS`, `GMAIL_APP_PASSWORD`, `CALENDAR_ICS_URL`, `API_SERVER_KEY`, `TELEGRAM_ALLOWED_USERS`,
`TELEGRAM_HOME_CHANNEL`, `A3_EMAIL_ALLOWLIST`, `ROUTER_LOCAL_BASE`, `TAILSCALE_AUTHKEY`. Then:

```sh
gcloud beta run instances deploy a3-assistant --region us-west2 \
  --image us-west2-docker.pkg.dev/PROJECT/a3/assistant:TAG --cpu 1 --memory 1Gi --port 8080 \
  --service-account a3-agent-runtime@PROJECT.iam.gserviceaccount.com \
  --restart-policy always --public \
  --set-secrets NVIDIA_API_KEY=NVIDIA_API_KEY:latest,…,TAILSCALE_AUTHKEY=TAILSCALE_AUTHKEY:latest \
  --set-env-vars ROUTER_LOCAL_MODEL=gemma4-a3:e2b,ROUTER_SOCKS_PROXY=127.0.0.1:1055,ROUTER_RATELIMIT_FLAG=/mnt/agent-state/simulate_ratelimit,TAILSCALE_HOSTNAME=a3-agent,A3_PLANNED_RESTARTS=off \
  --add-volume "name=state,type=cloud-storage,bucket=PROJECT-a3-agent-state,mount-options=uid=1000;gid=1000;file-mode=600;dir-mode=700" \
  --add-volume-mount volume=state,mount-path=/mnt/agent-state \
  --startup-probe tcpSocket.port=8080,periodSeconds=10,failureThreshold=30,timeoutSeconds=5
```

`--restart-policy always` matters: a planned restart exits with code 0, which the default
`on-failure` policy would not restart. `A3_PLANNED_RESTARTS=off` is the setting for grading; the
48-hour run used the default (on). The URL is in `status.urls` of
`gcloud beta run instances describe`. On first start the supervisor seeds the memory and creates
the three cron jobs; later starts restore the newest snapshot and leave existing jobs alone.

### Rate-limit simulation

```sh
RATELIMIT_FLAG_GCS=gs://PROJECT-a3-agent-state/simulate_ratelimit sh scripts/simulate_ratelimit.sh on    # or off, status
```

While the flag exists every request goes to local Gemma with rule `1-rate-limit` and
`"simulated": true` in the routing log. It takes effect within seconds; switching it off can take up
to a minute because of the bucket mount's metadata cache.

## Reliability

The supervisor ([container/supervisor.py](container/supervisor.py)) checks the laptop's Ollama
through the SOCKS path every 5 minutes and runs a real inference every hour. Three consecutive
transport failures restart `tailscaled` only; if the path still fails, the container exits for a
clean restart, at most once per three hours. A missing model, an HTTP error, or a laptop that
Tailscale reports offline never triggers a network repair. A planned clean restart runs every three
hours at :45 (01:45, 04:45, …, 22:45 America/Los_Angeles), clear of the 07:30 and 21:00 jobs; each one
writes a snapshot first and restores it on start. Both ran during the 48-hour window. While graders
test, the planned restart is off (`A3_PLANNED_RESTARTS=off`) and the self-repair container restart is
off (`A3_SELF_HEAL_MIN_HOURS=10000000`: the cooldown counts from the last container restart, 1970 if
there was none, so a smaller value such as 100000 hours would still allow one); restarting `tailscaled`
stays on. The web chat is then not interrupted.

## Shared state and concurrent writes (§4.5)

We use **single-writer discipline**: each piece of state has exactly one writer, and everything that
can write the agent's state runs in one process, the Hermes gateway. Telegram messages, the grader
web chat (through Hermes' API server) and the cron jobs are all handled there. We chose it because
there is no second writer to coordinate, so version-aware writes or a journal would add code without
adding safety.

| State | Only writer | How writes stay safe |
|---|---|---|
| Memory (`memories/MEMORY.md`, `memories/USER.md`) | Hermes' `memory` tool, during a conversation turn or a cron run | Hermes locks a separate `.lock` file and replaces the memory file atomically. Background memory review is off (`auxiliary.background_review.enabled: false` and `memory.nudge_interval: 0` in [hermes/config.yaml](hermes/config.yaml)), so no background task writes memory at the same time |
| `SOUL.md`, `config.yaml` | [scripts/install_hermes_files.sh](scripts/install_hermes_files.sh), at container start, before Hermes starts | The model cannot write files: the `file` and `terminal` toolsets are disabled |
| `state.db` (sessions, messages, cron runs) | Hermes | SQLite's own locking, on local disk |
| `a3/drafts.json` (drafts and approval state) | The `a3-assistant` plugin | A lock around every read-modify-write; the new version is written to a temporary file and renamed over the old one |
| `a3/email_audit.jsonl`, `routing.jsonl` | The plugin; the router | Append-only, one line per event, under a lock |
| `a3/announced_meetings.json` | The meeting-reminder script (one job) | Temporary file, then rename |
| Bucket: `snapshots/hermes-state-*.tar.gz` | The supervisor | Every 15 minutes and at shutdown, a new timestamped object, uploaded as `.partial` and then renamed; never appended to or rewritten. SQLite files are copied with the online backup API, which gives a consistent copy while Hermes writes. The newest 10 are kept |
| Bucket: `self_heal.json` | The supervisor | One small file, written only just before a self-repair container restart (off while graders test) |

The Cloud Storage mount holds only those two kinds of bucket files. No database, memory file or lock
file lives on it, because Cloud Storage FUSE has no file locks and does not make simultaneous writes
atomic. Restarts follow the same rule: at start, the supervisor restores the newest snapshot and
creates the cron jobs before it starts the gateway, router and web chat; at shutdown, it stops the
gateway first and takes the last snapshot after that. The design assumes one container uses the
bucket at a time. If two ran at once, for example while a redeploy overlaps, each would write its own
snapshots, and the next start would restore the newest one; nothing would be merged.

## Tests

```sh
.venv/bin/python -m pytest -q tests router/tests      # 191 tests: routing rules and proxy, approval gate, plugin, cron scripts, supervisor, web chat
```

## Logs and evidence

- Cloud Logging receives the supervisor's events (start, isolation report, restore, snapshots,
  health checks, self-repair, planned restarts), every routing decision, and the email audit.
- Cron runs, deliveries and incoming messages are recorded in Hermes' own log files, which are part
  of every snapshot in the bucket.

## Known limitations

- Local Gemma 4 E2B is unreliable at multi-step tool use inside Hermes (for example it writes memory
  tool calls as text). Such requests are routed to the cloud; when Gemma still gets one (rate-limit
  simulation, private email sessions) and fails, the proxy reports the failure instead of passing on
  a wrong answer.
- Remaining security risks are listed in the [security audit](docs/security_audit.md#4-known-remaining-risks).
