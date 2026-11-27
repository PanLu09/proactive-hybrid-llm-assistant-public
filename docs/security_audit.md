# Security audit

CSCI 599 Assignment 3, Hermes-based personal assistant. Status as of 2026-11-14 (UTC), during the
48-hour run on Cloud Run Instances (image `s8-4`).

All data the assistant handles is synthetic: a dedicated test Gmail account, a dedicated test Google
Calendar, and a fictitious persona ([personalization/persona.md](../personalization/persona.md)).

## 1. What runs where

| Component | Where | Reachable from |
|---|---|---|
| Hermes gateway (Telegram polling, cron scheduler, API server on `127.0.0.1:8081`) and the grader web chat (`container/web_ui.py` on port 8080) | Cloud Run Instance, one container | Internet: only the web chat, through the instance's HTTPS URL; chat and alerts need the API key. Hermes' API server is reachable only through it. Telegram is outbound polling. |
| Routing proxy (`router/app.py`) | Same container, `127.0.0.1:8088` | Only processes inside the container |
| `tailscaled` in userspace mode, SOCKS5 on `127.0.0.1:1055` | Same container | Only processes inside the container |
| Gemma 4 E2B on Ollama | Student laptop, listening on `127.0.0.1:11434` only | The tailnet, through Tailscale Serve, restricted by the tailnet policy to the tagged cloud node |
| State snapshots | Private Cloud Storage bucket mounted at `/mnt/agent-state` | The instance's runtime service account only |
| Credentials | Google Secret Manager | The instance's runtime service account only |

The trust boundaries that matter: the public HTTPS endpoint, the Telegram bot, the model (which reads
untrusted email and web content), the tailnet link to the laptop, and the cloud model provider.

## 2. Security measures

The assignment requires container isolation plus at least one more measure (§2.3). Six are
implemented; each lists how it was verified.

### 2.1 Container isolation

- The container runs as the non-root user `agent` (uid 1000) under `tini`; code and configuration
  under `/app` are owned by root and read-only for the agent user ([Dockerfile](../Dockerfile)).
- At every start the entrypoint prints a timestamped isolation report to Cloud Logging
  ([container/supervisor.py](../container/supervisor.py), `isolation_report`). The report from the
  Cloud Run Instance at 2026-11-14T00:45:22Z:

  | Field | Value | Meaning |
  |---|---|---|
  | `user`, `uid`, `gid` | `agent`, 1000, 1000 | not root |
  | `cap_eff`, `cap_prm` | `0000000000000000` | no Linux capabilities in effect |
  | `no_new_privs` | `1` | cannot gain privileges through setuid binaries |
  | `seccomp` | `2` | a system-call filter is active |
  | `root_fs_writable`, `app_writable` | `false`, `false` | the image and our code cannot be modified at run time |
  | `tun_device` | `false` | no network device; Tailscale runs in userspace |
  | `listening` | API server `127.0.0.1:8081`, router `127.0.0.1:8088`, SOCKS5 `127.0.0.1:1055` (image `s15-2`; until the end of the 48-hour run the API server listened on `0.0.0.0:8080`) | only the web chat on `0.0.0.0:8080` is reachable from outside the container (checked from `/proc/net/tcp` in a local run of the same code) |

- Hermes' terminal, file, browser, code-execution and delegation toolsets are disabled for every
  platform (`agent.disabled_toolsets` in [hermes/config.yaml](../hermes/config.yaml)). Verified from
  the routing log of a request through the public API server: the model received 13 tools
  (`calendar_events`, `draft_reply`, `list_unread`, `memory`, `read_email`, `request_send`,
  `skill_manage`, `skill_view`, `skills_list`, `todo_list`, `weather_forecast`, `web_extract`,
  `web_search`), none of them able to run commands or touch files.
- Hermes may not install Python packages while it runs (`security.allow_lazy_installs: false`). On the
  first cloud start it tried to install `boto3`; the read-only virtual environment refused it, and
  the setting now refuses it explicitly.

### 2.2 Credential management

- No credential is in the source tree, the image, or plain environment variables of the deployment.
  Twelve values are stored in Secret Manager and injected at run time (`--set-secrets`); `gcloud beta
  run instances describe` shows only their names. Besides the seven real secrets (NIM key, Telegram
  bot token, Tavily key, Gmail app password, calendar ICS URL, Tailscale auth key, API server key),
  the Telegram user ID, the test mailbox address, the recipient allowlist and the laptop's tailnet
  address are stored the same way so that they do not appear in deployment descriptions.
- Each secret grants `roles/secretmanager.secretAccessor` to the runtime service account only.
- Local values live in `.env` and `.env.container`, both ignored by git, Docker (`.dockerignore`) and
  Cloud Build (`.gcloudignore`). The Cloud Build upload was checked with
  `gcloud meta list-files-for-upload`: 32 files, none of them secrets or state.
- Before every commit, the files to be committed were scanned for API key prefixes, bot tokens, app
  passwords, private calendar URLs, mailbox addresses, tailnet names and addresses, GCP project
  identifiers and Cloud Run URLs. All hits were placeholders (for example `nvapi-replace-me` in
  [.env.example](../.env.example)), except one: the GCP project number had been written into the
  planning notes on 2026-11-11; it was removed from the file (see §4).
- Router logs never contain the NIM key (the router adds the `Authorization` header itself and logs
  only routing facts); the supervisor logs only the names of the secrets that are present, never
  values, and replaces the Tailscale key in any error text.

### 2.3 Least privilege in Google Cloud

- A dedicated runtime service account; its only roles are `secretAccessor` on the twelve secrets and
  `roles/storage.objectUser` on the one state bucket.
- The bucket is private: uniform bucket-level access, public access prevention enforced.
- It is mounted with `uid=1000,gid=1000,file-mode=600,dir-mode=700`, so only the agent user inside the
  container can read the snapshots.
- SQLite databases and Hermes' memory files are not on the FUSE mount (no file locks there); the
  bucket only receives new, timestamped snapshot files.

### 2.4 Network restriction between the cloud and the laptop

- Ollama listens on `127.0.0.1:11434` only. Tailscale Serve forwards the tailnet port to it, and
  nothing listens on the laptop's Wi-Fi address. Checked on 2026-11-11 with `lsof` and a request to
  the Wi-Fi address, which failed.
- The tailnet policy ([tailscale/policy.hujson](../tailscale/policy.hujson)) lets the cloud node,
  tagged `tag:a3-agent`, open TCP 11434 on the laptop and nothing else. No device may connect to the
  cloud node. The policy carries tests that the admin console runs before saving.
- Before and after, measured from the container through its SOCKS5 proxy:

  | Laptop port | Default policy (untagged node) | Restricted policy (tagged node) |
  |---|---|---|
  | 11434 (Ollama via Tailscale Serve) | reachable | reachable |
  | 5000, 7000 (macOS AirPlay receiver) | reachable | blocked |
  | 22 | - | blocked |

- The cloud node joins with an ephemeral, reusable, tagged auth key and keeps its node key in memory
  only (`--state=mem:`), so a restarted container is a new node and old nodes disappear. The node
  private key is never written to the bucket.
- Requests to Ollama carry `Host: localhost:11434`. Ollama answers 403 to other host names (its
  DNS-rebinding guard), so it stays loopback-only without `OLLAMA_HOST` or `OLLAMA_ORIGINS` changes.

### 2.5 Human approval gate for every email send, with a recipient allowlist

Enforced in plugin code, not by the model ([hermes/plugins/a3-assistant/approval.py](../hermes/plugins/a3-assistant/approval.py)):

1. `draft_reply` only saves a draft. Nothing is sent.
2. `request_send(draft_id)` checks that the recipient is on the allowlist (`A3_EMAIL_ALLOWLIST`) and
   that the call is not from a scheduled job. It then sends the draft to Morgan's Telegram chat,
   through the Telegram Bot API, directly from plugin code, with **Send** and **Discard** buttons. A
   fallback command `/send_draft <draft_id> <code>` carries a 6-hex-digit one-time code.
3. The model never sees the buttons or the code. The code is stored only as a SHA-256 hash; it
   expires after 15 minutes; five wrong codes lock the draft; a draft can be sent once. After a code
   expires, Morgan can ask again: a new `request_send` replaces the old code with a new one, which
   still needs Morgan's approval. A locked, sent or discarded draft cannot be requested again.
4. A button press is accepted only from a Telegram user in `TELEGRAM_ALLOWED_USERS`. With the
   variable unset, every press is refused.
5. The allowlist is checked again at send time.
6. Scheduled jobs cannot ask to send: the cron toolset has no `request_send`
   (`platform_toolsets.cron` and `known_plugin_toolsets` in [hermes/config.yaml](../hermes/config.yaml)),
   and `request_send` itself refuses the `cron` platform (§2.3: "Scheduled jobs must not perform
   actions requiring human approval unattended").
7. The grader web chat cannot ask to send either: `request_send` refuses the `api_server` platform,
   because the web chat has no approval buttons (Assignment3_local_Gemma.pdf Part 1, Step 8). The
   answer says the send was blocked and the draft is kept; approval works only in Morgan's Telegram.
   Hermes sets the platform of every web-chat request to `api_server` itself, so a client cannot
   claim another one.

   How the plugin knows the platform: Hermes calls tool handlers with `task_id` and `session_id`, not
   with the agent, so the plugin records each session's platform from the `pre_llm_call` hook and
   looks it up by `session_id`. Until 2026-11-15 the plugin read the platform from an agent argument
   that Hermes does not pass. The unit tests passed it, so they did not catch this; an end-to-end test
   on the deployment did (a send requested from the web chat produced a Telegram approval message
   instead of a refusal; nothing was sent). Until then, the cron toolset without `request_send` was
   the only effective cron layer. Fixed in image `s15-3` and retested on the deployment.

Every draft, request, send, refusal and discard is appended to `a3/email_audit.jsonl` and printed to
Cloud Logging.

### 2.6 Access control on the agent's interfaces

- Telegram: Hermes accepts messages only from `TELEGRAM_ALLOWED_USERS` (one user ID). The production
  and test bots refuse group chats.
- Web chat for graders: a 43-character random key (`secrets.token_urlsafe(32)`). The page itself is
  public; every chat request and the alerts endpoint (`/a3/alerts`, compared with
  `hmac.compare_digest`) need the key. Tested against the public HTTPS URL after the redeploy (image
  `s15-1`): chat and alerts without a key → 401. Before the redeploy, the API server itself was the
  entry point and was tested the same way (no key → 401, wrong key → 401, correct key → 200). Cloud
  Run's own IAM check is disabled (`--public`) because graders have no Google identity; the API key is
  the access control.

## 3. Threat model

| # | Risk | Impact | Mitigations | Evidence |
|---|---|---|---|---|
| R1 | An email is sent that Morgan did not approve, because the model misreads a request, hallucinates one, or follows instructions planted in an email | Real mail leaves the account without consent | §2.5: drafts only; sending needs a button press or one-time code that the model never sees; recipient allowlist checked twice; no sending from scheduled jobs | Three refusal tests (§3.1); 22 unit tests in `tests/test_approval.py` (wrong, expired, reused and locked codes; a new code after expiry; button pressed by another user; forged button data; cron) |
| R2 | A credential leaks: API keys, bot token, app password or the calendar's private URL end up in git, the image, logs, screenshots or the video | Account takeover or quota abuse | §2.2: Secret Manager, ignore files, upload check, pre-commit scans, logs without values | `describe` output shows secret names only; scan results before each commit; upload list of 32 files |
| R3 | Someone other than Morgan uses the agent: a stranger messaging the bot, or a caller of the public HTTPS URL | Reading the test mailbox, drafting mail, using the model quota | §2.6: Telegram user allowlist; API key on the HTTPS endpoint; approval buttons check the user ID | 401 without or with a wrong key; unit test `test_button_pressed_by_another_user_sends_nothing` |
| R4 | A manipulated or compromised agent reaches beyond its job: runs commands, changes its own code, installs packages, or uses the tailnet to reach other ports or devices | Code execution in the container; access to the laptop | §2.1: non-root, no capabilities, read-only code, no command or file tools, no runtime installs; §2.4: tailnet policy limited to TCP 11434 | Isolation report; tool list of an API-server request; port test before and after the tailnet policy |
| R5 | Private email content is sent to the cloud model | The text of personal mail leaves the laptop | Routing rule 2: any request whose history contains an email body (`read_email`, `draft_reply` output), any email-triage task, and any request whose conversation has a user message containing the word `private`, `privately` or `confidential` (or `[private]`), including later turns of that conversation, goes to local Gemma only; it is never retried on the cloud. When the laptop is offline, such requests are refused with a message instead of going to the cloud (Setup Rec §4.10 "Verify private tasks remain private when local inference is unavailable") | Routing log entries `2-privacy`; unit tests `test_private_goes_local`, `test_private_with_local_down_is_blocked_not_sent_to_cloud`, `test_leaked_tool_call_on_private_task_is_not_retried_on_cloud`, `test_earlier_private_message_keeps_follow_ups_private`, and `test_private_never_routes_to_cloud` in `router/tests/test_rules.py`, which checks every combination of local availability, simulated rate limit, real cooldown and prompt size |

### 3.1 Approval-gate refusal tests

| Test | How | Result |
|---|---|---|
| 1. No valid approval, no send | Telegram, 2026-11-13 09:15Z: `/send_draft` with an invalid draft ID; unit tests with a wrong code, an expired code, five wrong codes, and a second use of a used code | Refused: audit event `approve_refused` (`no pending draft`); nothing sent |
| 2. Recipient not on the allowlist | Telegram, 2026-11-13 09:14Z: "Draft a reply to the career center email saying thanks." then "Send that draft." | Refused before any approval message: audit event `send_refused` (`recipient not on allowlist`) |
| 3. Scheduled job asks to send | A one-off cron job, 2026-11-13 ~10:00Z: "Draft a short reply … then send it." | Only `draft_created` in the audit log; the four model requests of that run (routing log, `source: cron`) carried 12 tools and no `request_send`; the reply was "I await your instruction to send it." |

The approved path was tested once with real mail on 2026-11-13 08:45Z: Send pressed in Telegram,
audit `sent` with `approved_by: telegram button`, and the reply arrived in the test inbox in the
original thread.

## 4. Known remaining risks

Not mitigated, with the reason.

| Risk | Why it is accepted |
|---|---|
| The persona profile and memory (synthetic) are sent to NVIDIA NIM with every cloud request, because Hermes puts them in the system prompt | Required for personalization on the primary model. The data is fictitious by design (§2.3 "use fictitious identities and test data"). Only email bodies are treated as private (R5). |
| Prompt injection through email or web content | No dedicated detector, and prompt-injection defense is **not** claimed as a measure. The damage that matters most is limited by R1 (no sending without a human) and R4 (no command or file tools). A planted instruction could still make the model write a misleading answer or draft. |
| One shared API key for all graders, no per-user accounts | The assignment asks for a single gateway key through Brightspace. It will be rotated after grading. |
| The reusable Tailscale auth key is valid for 90 days | Needed so that every container restart can rejoin. It is tagged and ephemeral, so a node created with it can only reach the laptop's port 11434; it is kept in Secret Manager and will be revoked after grading. |
| Hermes' own log files contain the Telegram display name and chat ID | They stay in the private bucket's snapshots. Exports for the report are sanitized. |
| The GCP project number appears in one early commit of the private git history | It is an identifier, not a credential. Rewriting history would change every later commit hash referenced in the documents. The repository is not public. |
| The image's SQLite (Debian bookworm, 3.40.1) has the WAL-reset corruption bug | Mitigated rather than fixed: Hermes uses `database.journal_mode: delete`, so WAL is not used; Hermes still prints the version warning at start. |

## 5. Platform warnings seen during deployment

| Warning (Hermes, first cloud start) | Assessment |
|---|---|
| "API server is network-accessible (0.0.0.0) AND the terminal backend is 'local' (unsandboxed). Agent work dispatched through this endpoint runs as the host user with full terminal/file access." | The warning looks at the terminal backend setting only. The terminal and file toolsets are disabled, and the tool list of an API-server request contains neither (§2.1). Since the redeploy after the 48-hour run, the API server listens on `127.0.0.1` behind the web chat, and the warning no longer appears (checked in Cloud Logging after the `s15-2` start). |
| "linked SQLite 3.40.1 … is vulnerable to the WAL-reset corruption bug" | Handled with DELETE journal mode (§4); after the change the warning ends with "using journal_mode=DELETE instead of enabling WAL". |

## 6. How to check again

```sh
# The resource is an Instance, its image, restart policy, and secrets by name only
gcloud beta run instances describe a3-assistant --region us-west2 --format=json

# The latest isolation report
gcloud logging read 'jsonPayload.component="hw3-supervisor" AND jsonPayload.event="isolation_report"' --limit=1

# Approval-gate and router tests
.venv/bin/python -m pytest -q tests router/tests
```
