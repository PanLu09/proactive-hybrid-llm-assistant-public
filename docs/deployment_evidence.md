# Deployment evidence: the 48-hour run

Assignment §5, deliverable 2: "Google Cloud Run Instances HTTPS URL. Log excerpts or screenshots
demonstrating at least 48 hours of continuous operation. Timestamp coverage should show the full
48-hour window, not just the start and end. Include evidence of the Cloud Storage persistence
configuration."

| Item | Value |
|---|---|
| HTTPS URL | In the Brightspace submission (not in this repository) |
| Window | 2026-11-14T00:02:44Z to 2026-11-16T00:02:44Z (2026-11-13 16:02:44 to 2026-11-15 16:02:44 America/Los_Angeles) |
| Image during the window | `s8-4`, unchanged for the whole window |
| Result | 576 health checks, all ok, at most 315 s apart; 48/48 hourly inference checks ok; 192 snapshots; 16 planned restarts, each exit code 0 and back in 13–23 s; no other exit, no child-process crash, no error event |

Sources: every structured log line the container wrote to Cloud Logging in the window (exported right
after it ended: 982 entries), the instance description, the bucket's snapshot list, and Hermes'
own log inside the last snapshot of the window (scheduled runs and Telegram deliveries are logged at
INFO level, which Hermes writes to its log file, not to stdout). Times below are America/Los_Angeles
unless marked Z. Project identifiers are replaced by `<project>`.

## 1. Cloud Storage persistence configuration

From `gcloud beta run instances describe a3-assistant --region us-west2 --format=json` (the fields that
matter):

```json
{
  "volumes": [
    {
      "name": "state",
      "csi": {
        "driver": "gcsfuse.run.googleapis.com",
        "volumeAttributes": {
          "bucketName": "<project>-a3-agent-state",
          "mountOptions": "uid=1000,gid=1000,file-mode=600,dir-mode=700"
        }
      }
    }
  ],
  "containers[0].volumeMounts": [
    {
      "mountPath": "/mnt/agent-state",
      "name": "state"
    }
  ],
  "containers[0].resources": {
    "limits": {
      "cpu": "1",
      "memory": "1Gi"
    }
  },
  "containers[0].image": "us-west2-docker.pkg.dev/<project>/a3/assistant:s8-4",
  "restartPolicy": "Always"
}
```

The bucket is mounted with Cloud Storage FUSE at `/mnt/agent-state`, owned by the non-root `agent`
user (uid 1000). The supervisor ([container/supervisor.py](../container/supervisor.py)) keeps Hermes'
state on the container's local disk and writes a snapshot to the bucket every 15 minutes and at every
shutdown (SQLite files through the online backup API); at start it restores the newest one. Each
restart below restored the snapshot taken seconds before ("Files restored" column). The bucket keeps the newest
ten snapshots; at the end of the window it held:

| Snapshot | Bytes |
|---|---|
| `hermes-state-20261115T214501Z.tar.gz` | 409,740 |
| `hermes-state-20261115T220019Z.tar.gz` | 413,197 |
| `hermes-state-20261115T221519Z.tar.gz` | 414,434 |
| `hermes-state-20261115T223019Z.tar.gz` | 414,987 |
| `hermes-state-20261115T224519Z.tar.gz` | 415,677 |
| `hermes-state-20261115T230020Z.tar.gz` | 416,379 |
| `hermes-state-20261115T231521Z.tar.gz` | 417,124 |
| `hermes-state-20261115T233021Z.tar.gz` | 417,639 |
| `hermes-state-20261115T234521Z.tar.gz` | 418,889 |
| `hermes-state-20261116T000022Z.tar.gz` | 419,656 |

## 2. Coverage of the whole window

Health checks (Ollama on the laptop through the tailnet, every 5 minutes; a real inference every
hour), per three-hour block. The first and last blocks are partial because the window started at 16:02
and ended at 16:02.

| Block (America/Los_Angeles) | Health checks | ok | Inference checks | ok |
|---|---|---|---|---|
| 11-13 15:00–18:00 | 23 | 23 | 2 | 2 |
| 11-13 18:00–21:00 | 36 | 36 | 3 | 3 |
| 11-13 21:00–24:00 | 36 | 36 | 3 | 3 |
| 11-14 00:00–03:00 | 36 | 36 | 3 | 3 |
| 11-14 03:00–06:00 | 36 | 36 | 3 | 3 |
| 11-14 06:00–09:00 | 36 | 36 | 3 | 3 |
| 11-14 09:00–12:00 | 36 | 36 | 3 | 3 |
| 11-14 12:00–15:00 | 36 | 36 | 3 | 3 |
| 11-14 15:00–18:00 | 36 | 36 | 3 | 3 |
| 11-14 18:00–21:00 | 36 | 36 | 3 | 3 |
| 11-14 21:00–24:00 | 36 | 36 | 3 | 3 |
| 11-15 00:00–03:00 | 36 | 36 | 3 | 3 |
| 11-15 03:00–06:00 | 36 | 36 | 3 | 3 |
| 11-15 06:00–09:00 | 36 | 36 | 3 | 3 |
| 11-15 09:00–12:00 | 36 | 36 | 3 | 3 |
| 11-15 12:00–15:00 | 36 | 36 | 3 | 3 |
| 11-15 15:00–18:00 | 13 | 13 | 1 | 1 |

## 3. Every restart in the window

A planned clean restart every three hours at :45 (a design choice for the run; switched off after it).
"Down" is from the planned restart to the new container's ready event.

| # | Planned restart | Uptime before (min) | Exit code | New container start | Files restored | Ready | Down |
|---|---|---|---|---|---|---|---|
| 1 | 11-13 16:45:00 | 58 | 0 | 16:45:20 | 33 | 16:45:23 | 23 s |
| 2 | 11-13 19:45:00 | 179 | 0 | 19:45:15 | 51 | 19:45:18 | 18 s |
| 3 | 11-13 22:45:00 | 179 | 0 | 22:45:17 | 67 | 22:45:21 | 20 s |
| 4 | 11-14 01:45:00 | 179 | 0 | 01:45:16 | 67 | 01:45:19 | 18 s |
| 5 | 11-14 04:45:00 | 179 | 0 | 04:45:14 | 67 | 04:45:18 | 17 s |
| 6 | 11-14 07:45:00 | 179 | 0 | 07:45:12 | 68 | 07:45:15 | 15 s |
| 7 | 11-14 10:45:00 | 179 | 0 | 10:45:11 | 68 | 10:45:15 | 14 s |
| 8 | 11-14 13:45:00 | 179 | 0 | 13:45:14 | 68 | 13:45:17 | 17 s |
| 9 | 11-14 16:45:00 | 179 | 0 | 16:45:12 | 68 | 16:45:15 | 15 s |
| 10 | 11-14 19:45:00 | 179 | 0 | 19:45:13 | 68 | 19:45:17 | 16 s |
| 11 | 11-14 22:45:00 | 179 | 0 | 22:45:10 | 69 | 22:45:13 | 13 s |
| 12 | 11-15 01:45:00 | 179 | 0 | 01:45:14 | 69 | 01:45:17 | 17 s |
| 13 | 11-15 04:45:00 | 179 | 0 | 04:45:15 | 69 | 04:45:19 | 18 s |
| 14 | 11-15 07:45:00 | 179 | 0 | 07:45:18 | 70 | 07:45:21 | 20 s |
| 15 | 11-15 10:45:00 | 179 | 0 | 10:45:16 | 70 | 10:45:19 | 19 s |
| 16 | 11-15 13:45:00 | 179 | 0 | 13:45:15 | 70 | 13:45:18 | 18 s |

## 4. Scheduled work delivered

From Hermes' log in the last snapshot of the window. Every message was delivered once; the meeting
check ran every 10 minutes and skipped 285 times because no meeting was within 30 minutes.

| Delivered (America/Los_Angeles) | Job | Telegram message id |
|---|---|---|
| 11-13 21:01:09 | a3-evening-recap | 47 |
| 11-14 07:31:11 | a3-morning-briefing | 51 |
| 11-14 12:30:46 | a3-meeting-reminder | 54 |
| 11-14 21:00:37 | a3-evening-recap | 58 |
| 11-15 07:31:19 | a3-morning-briefing | 62 |
| 11-15 13:30:48 | a3-meeting-reminder | 65 |

## 5. Routing decisions in the window

Every model request, from the routing proxy's log (source, task, rule, route, model, outcome):

| Source | Task | Rule | Route | Model | Status | Requests |
|---|---|---|---|---|---|---|
| api_server | chat | `3-tool-action` | cloud | `nvidia/nemotron-3-ultra-550b-a55b` | ok | 10 |
| hermes_aux | session_title | `4-simple` | local | `gemma4-a3:e2b` | ok | 7 |
| cron | evening_recap | `3-reasoning` | cloud | `nvidia/nemotron-3-ultra-550b-a55b` | ok | 4 |
| cron | morning_briefing | `3-reasoning` | cloud | `nvidia/nemotron-3-ultra-550b-a55b` | ok | 4 |
| api_server | chat | `3-reasoning` | cloud | `nvidia/nemotron-3-ultra-550b-a55b` | ok | 4 |
| api_server | chat | `2-privacy` | local | `gemma4-a3:e2b` | ok | 3 |
| cron | meeting_reminder | `4-simple` | local | `gemma4-a3:e2b` | ok | 2 |
| api_server | chat | `4-simple` | local | `gemma4-a3:e2b` | ok | 2 |
| api_server | chat | `1-rate-limit` | local | `gemma4-a3:e2b` | ok | 2 |

## 6. Log excerpts

The first health check of the window, one complete restart (2026-11-14 07:45 America/Los_Angeles),
and the last health check of the window, as written to Cloud Logging:

```json
{"check": "api_tags", "component": "hw3-supervisor", "detail": null, "event": "heartbeat", "laptop_online": true, "ms": 130, "result": "ok", "ts": "2026-11-14T00:07:34+00:00"}
{"at": "2026-11-14T07:45:00-08:00", "component": "hw3-supervisor", "event": "planned_restart", "ts": "2026-11-14T15:45:00+00:00", "uptime_minutes": 179}
{"component": "hw3-supervisor", "event": "shutdown", "exit_code": 0, "reason": "planned restart (every three hours)", "ts": "2026-11-14T15:45:00+00:00"}
{"bytes": 202739, "component": "hw3-supervisor", "event": "snapshot", "object": "hermes-state-20261114T154501Z.tar.gz", "reason": "shutdown", "ts": "2026-11-14T15:45:01+00:00"}
{"bucket": "/mnt/agent-state", "component": "hw3-supervisor", "event": "start", "hermes_home": "/home/agent/.hermes", "image_tag": "s8-4", "ts": "2026-11-14T15:45:12+00:00"}
{"component": "hw3-supervisor", "error": null, "event": "tailscale_up", "ok": true, "ts": "2026-11-14T15:45:14+00:00"}
{"app_writable": false, "bucket_mount": {"fstype": "fuse.gcsfuse", "options": "rw,nosuid,nodev,relatime,user_id=0,group_id=0,default_permissions,allow_other"}, "cap_bnd": "000001fff7fcffff", "cap_eff": "0000000000000000", "cap_prm": "0000000000000000", "component": "hw3-supervisor", "event": "isolation_report", "gid": 1000, "listening": {"api_server": "0.0.0.0:8080", "router": "127.0.0.1:8088", "socks5": "127.0.0.1:1055"}, "no_new_privs": "1", "root_fs_writable": false, "seccomp": "2", "secrets_present": ["NVIDIA_API_KEY", "TELEGRAM_BOT_TOKEN", "TAVILY_API_KEY", "GMAIL_APP_PASSWORD", "CALENDAR_ICS_URL", "TAILSCALE_AUTHKEY", "API_SERVER_KEY"], "ts": "2026-11-14T15:45:14+00:00", "tun_device": false, "uid": 1000, "user": "agent"}
{"component": "hw3-supervisor", "event": "restore", "files": 68, "snapshot": "hermes-state-20261114T154501Z.tar.gz", "ts": "2026-11-14T15:45:14+00:00"}
{"component": "hw3-supervisor", "event": "install_hermes_files", "ok": true, "output": "installed config.yaml, SOUL.md, plugin a3-assistant, cron scripts and skills: a3-calendar a3-email weather-brief \n", "ts": "2026-11-14T15:45:14+00:00"}
{"component": "hw3-supervisor", "created": false, "event": "cron_jobs", "present": ["a3-evening-recap", "a3-meeting-reminder", "a3-morning-briefing"], "ts": "2026-11-14T15:45:14+00:00"}
{"component": "hw3-supervisor", "event": "ready", "router": true, "tailscale": true, "ts": "2026-11-14T15:45:15+00:00"}
{"at": "2026-11-14T10:45:00-08:00", "component": "hw3-supervisor", "event": "planned_restart_scheduled", "ts": "2026-11-14T15:45:15+00:00"}
{"check": "api_tags", "component": "hw3-supervisor", "detail": null, "event": "heartbeat", "laptop_online": true, "ms": 322, "result": "ok", "ts": "2026-11-14T15:45:46+00:00"}
{"check": "api_tags", "component": "hw3-supervisor", "detail": null, "event": "heartbeat", "laptop_online": true, "ms": 112, "result": "ok", "ts": "2026-11-16T00:01:02+00:00"}
```

## 7. After the window

On 2026-11-15 after the window, the instance was redeployed (images `s15-1` to `s15-3`) to add the
grader web chat described in the README, with planned restarts switched off
(`A3_PLANNED_RESTARTS=off`) so the web chat is not interrupted while graders test. The evidence above
is from image `s8-4` only.

On 2026-11-16 (America/Los_Angeles) it was redeployed twice more. At 00:11, the image stayed
`s15-3` and `A3_SELF_HEAL_MIN_HOURS=10000000` switched off the self-repair container restart. At 14:51,
image `s16-1` made two fixes: once any user message in a conversation is marked private, every later
request of that conversation stays private, and a send request whose approval code expired can be
requested again with a new code. No other setting changed. The new container restored the snapshot
the old one wrote at shutdown (214 files). A live check after the deploy, with the laptop's Ollama
off: a plain question was answered by the cloud (`5-default`), and the same question after a message
marked confidential was held (`2-privacy-blocked`).

## 8. How these were collected

```sh
gcloud logging read 'jsonPayload.component:* AND timestamp>="2026-11-14T00:02:44Z" AND timestamp<="2026-11-16T00:02:44Z"' \
  --limit 20000 --order asc --format=json > window_logs.json
gcloud beta run instances describe a3-assistant --region us-west2 --format=json > instance_describe.json
gcloud storage ls -l gs://<project>-a3-agent-state/snapshots/
```
