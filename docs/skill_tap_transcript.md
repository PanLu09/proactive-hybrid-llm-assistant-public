# Published skill: fresh-install transcript

Assignment §7.2, Advanced integration criterion, option "Custom student-created skill published …
for Hermes, to a public GitHub repository used as a Hermes skill tap". The assignment asks for the
public location, a commit hash or pinned version, and a transcript of installing and running the
skill on a fresh Hermes install.

| Item | Value |
|---|---|
| Public location | [github.com/PanLu09/hermes-weather-brief](https://github.com/PanLu09/hermes-weather-brief) |
| Pinned version | tag `v0.1.1` = commit `86a5d8bfbd1a75c7c56d5e08d9c695e249362f1a` |
| Skill | `skills/weather-brief/SKILL.md` (identical to [skills/weather-brief/SKILL.md](../skills/weather-brief/SKILL.md) in this repository) |
| Add the tap | `hermes skills tap add PanLu09/hermes-weather-brief` |
| Install the skill | `hermes skills install PanLu09/hermes-weather-brief/skills/weather-brief` |
| Earlier tag | `v0.1.0` = commit `8f412ec3574614d6fb497e1f6700e5e838c31926` (same SKILL.md; its README still had `<owner>` placeholders) |

## How the transcript was made

- Recorded on 2026-11-14 at about 09:31 UTC, in a new Docker container built from
  `python:3.13-slim-bookworm` (the same pinned digest as our [Dockerfile](../Dockerfile)) plus
  `git`, `ca-certificates`, `sqlite3` and `uv` 0.5.31. The container held nothing from this project, and
  `~/.hermes` did not exist when it started.
- Hermes was installed inside the container at the same release we deploy (v0.21.5, tag
  `v2026.9.24`) from its lock file. The only configuration was the model provider (NVIDIA NIM,
  `nvidia/nemotron-3-ultra-550b-a55b`) and the web-search backend (Tavily). Their two API keys were
  passed in with `docker run --env-file` and are never printed. A redaction pass over the output
  found no key string to remove.
- Each command is shown after a `$` prompt exactly as it was run, followed by its output. Nothing was edited.

## Notes for reading it

1. **"skills.sh" in the install output.** In Hermes v0.21.5, `hermes skills install owner/repo/path`
   tries the hub sources in a fixed order, and the skills.sh adapter comes before the GitHub tap
   adapter (`create_source_router` in `tools/skills_hub_search.py`). That adapter accepts any GitHub
   path, fetches the files through Hermes' GitHub adapter, and labels the result "skills.sh"
   (`SkillsShSource.fetch` in `tools/skills_hub_skillssh.py`). The files still come from the tap
   repository: `lock.json` records `source_url` and `source_revision` = `86a5d8b…` (tag `v0.1.1`), and
   section 5 shows that the installed `SKILL.md` has the same SHA-256 as the file at that tag.
2. **No `weather_forecast` tool.** That tool comes from this project's `a3-assistant` plugin, which a
   fresh install does not have. The skill's documented fallback is `web_search`, and both runs used it.
3. **`tool_search` calls.** Tool search is on by default in a fresh Hermes; the model used it to
   check for `weather_forecast`. (Our deployment turns tool search off.)
4. **6a versus 6b.** With `-s`, Hermes adds the skill text to the system prompt at call time only
   (`ephemeral_system_prompt`; `agent/system_prompt.py`: "injected at API-call time only, never
   cached"), and the copy of the system prompt saved in `state.db` does not contain it (checked in the
   third run). So 6a's evidence is the model's reasoning ("According to the weather-brief skill…"). In 6b the skill is not preloaded, and the database shows the agent
   loading it itself with `skill_view {"name": "weather-brief"}`.
5. **Repeat runs.** This is the fourth container run that day; the first three were used to fix the
   recording script (command quoting, the order of the "fresh" check, a database query). Across all
   five skill runs the model used `web_search` after finding no `weather_forecast` tool, and wrote at
   most three bullets. In one run (the third) it left out the line saying the numbers came from a web
   search, and in 6b below it added one sentence after the bullets.
6. The `tirith security scanner … not available` warning refers to an optional command-scanning
   binary that the bare install does not include; it does not affect skills.

## Transcript

```text
### 0. Environment: clean container (python:3.13-slim-bookworm + git + uv); no Hermes, no HW3 files

$ date -u
Sat Nov 14 09:30:59 UTC 2026

$ python3 --version
Python 3.13.18

$ command -v hermes || echo "hermes: not installed"
hermes: not installed

$ ls -A ~/.hermes 2>/dev/null || echo "~/.hermes: does not exist"
~/.hermes: does not exist

### 1. Install Hermes v0.21.5 (tag v2026.9.24) from its lock file

$ git -c advice.detachedHead=false clone -q --depth 1 --branch v2026.9.24 https://github.com/NousResearch/hermes-agent /opt/hermes-agent

$ cd /opt/hermes-agent && uv sync -q --frozen --no-dev --python /usr/local/bin/python3.13

$ export PATH=/opt/hermes-agent/.venv/bin:$PATH

$ hermes --version
Hermes Agent v0.21.5 (2026.9.24)
Install directory: /opt/hermes-agent
Install method: git
Python: 3.13.18
OpenAI SDK: 2.24.0
Update available: 30185 commits behind — run 'hermes update'

$ hermes skills list
              Installed Skills               
┏━━━━━━┳━━━━━━━━━━┳━━━━━━━━┳━━━━━━━┳━━━━━━━━┓
┃ Name ┃ Category ┃ Source ┃ Trust ┃ Status ┃
┡━━━━━━╇━━━━━━━━━━╇━━━━━━━━╇━━━━━━━╇━━━━━━━━┩
└──────┴──────────┴────────┴───────┴────────┘
0 hub-installed, 0 builtin, 0 local — 0 enabled, 0 disabled


### 2. Minimal configuration: model provider and web search backend
# Both keys are passed in with docker --env-file; only their names are printed.

$ env | grep -E "^(NVIDIA|TAVILY)_API_KEY=" | sed "s/=.*/=<set>/" | sort
NVIDIA_API_KEY=<set>
TAVILY_API_KEY=<set>

$ hermes config set model.provider nvidia
✓ Set model.provider = nvidia in /root/.hermes/config.yaml

$ hermes config set model.default nvidia/nemotron-3-ultra-550b-a55b
✓ Set model.default = nvidia/nemotron-3-ultra-550b-a55b in /root/.hermes/config.yaml

$ hermes config set web.backend tavily
✓ Set web.backend = tavily in /root/.hermes/config.yaml

### 3. The published tap and its pinned versions

$ git ls-remote https://github.com/PanLu09/hermes-weather-brief
86a5d8bfbd1a75c7c56d5e08d9c695e249362f1a	HEAD
86a5d8bfbd1a75c7c56d5e08d9c695e249362f1a	refs/heads/main
8f412ec3574614d6fb497e1f6700e5e838c31926	refs/tags/v0.1.0
86a5d8bfbd1a75c7c56d5e08d9c695e249362f1a	refs/tags/v0.1.1

### 4. Add the tap and install the skill from it

$ hermes skills tap add PanLu09/hermes-weather-brief
Added tap: PanLu09/hermes-weather-brief


$ hermes skills tap list
             Configured Taps              
┏━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━┳━━━━━━━━━┓
┃ Repo                         ┃ Path    ┃
┡━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━╇━━━━━━━━━┩
│ PanLu09/hermes-weather-brief │ skills/ │
└──────────────────────────────┴─────────┘


$ hermes skills install PanLu09/hermes-weather-brief/skills/weather-brief --yes

Fetching: PanLu09/hermes-weather-brief/skills/weather-brief
Quarantined to .hub/quarantine/weather-brief
Running security scan...
Scan: weather-brief 
(skills-sh/PanLu09/hermes-weather-brief/skills/weather-brief/community)  
Verdict: SAFE
Decision: ALLOWED — Allowed (community source, safe verdict)
Scan provenance: fresh; scanner skills-guard-v6; hash 
sha256:ec36f08d34ba36622d0bae57ecfb29d3a2f141c0aa44c671839bdb264ef38845
Source: 
https://github.com/PanLu09/hermes-weather-brief/tree/86a5d8bfbd1a75c7c56d5e08d9c
695e249362f1a/skills/weather-brief; scanned 2026-11-14T09:31:15.822476+00:00; 
rules: none
╭───────────────────────────── Upstream Metadata ──────────────────────────────╮
│ Repo: https://github.com/PanLu09/hermes-weather-brief                        │
│ Detail Page:                                                                 │
│ https://skills.sh/PanLu09/hermes-weather-brief/skills/weather-brief          │
╰──────────────────────────────────────────────────────────────────────────────╯
Installed: weather-brief
Files: SKILL.md


$ hermes skills list
                       Installed Skills                       
┏━━━━━━━━━━━━━━━┳━━━━━━━━━━┳━━━━━━━━━━━┳━━━━━━━━━━━┳━━━━━━━━━┓
┃ Name          ┃ Category ┃ Source    ┃ Trust     ┃ Status  ┃
┡━━━━━━━━━━━━━━━╇━━━━━━━━━━╇━━━━━━━━━━━╇━━━━━━━━━━━╇━━━━━━━━━┩
│ weather-brief │          │ skills.sh │ community │ enabled │
└───────────────┴──────────┴───────────┴───────────┴─────────┘
1 hub-installed, 0 builtin, 0 local — 1 enabled, 0 disabled


$ cat ~/.hermes/skills/.hub/lock.json
{
  "version": 1,
  "installed": {
    "weather-brief": {
      "source": "skills.sh",
      "identifier": "skills-sh/PanLu09/hermes-weather-brief/skills/weather-brief",
      "trust_level": "community",
      "scan_verdict": "safe",
      "content_hash": "sha256:ec36f08d34ba3662",
      "install_path": "weather-brief",
      "files": [
        "SKILL.md"
      ],
      "metadata": {
        "source_url": "https://github.com/PanLu09/hermes-weather-brief/tree/86a5d8bfbd1a75c7c56d5e08d9c695e249362f1a/skills/weather-brief",
        "source_revision": "86a5d8bfbd1a75c7c56d5e08d9c695e249362f1a",
        "detail_url": "https://skills.sh/PanLu09/hermes-weather-brief/skills/weather-brief",
        "repo_url": "https://github.com/PanLu09/hermes-weather-brief"
      },
      "scan_provenance": {
        "bundle_hash": "sha256:ec36f08d34ba36622d0bae57ecfb29d3a2f141c0aa44c671839bdb264ef38845",
        "scanner_version": "skills-guard-v6",
        "source": "skills-sh/PanLu09/hermes-weather-brief/skills/weather-brief",
        "source_url": "https://github.com/PanLu09/hermes-weather-brief/tree/86a5d8bfbd1a75c7c56d5e08d9c695e249362f1a/skills/weather-brief",
        "verdict": "safe",
        "trust_level": "community",
        "findings": [],
        "rules": [],
        "scanned_at": "2026-11-14T09:31:15.822476+00:00",
        "summary": "weather-brief: clean scan, no threats detected",
        "fresh": true
      },
      "installed_at": "2026-11-14T09:31:15.834383+00:00",
      "updated_at": "2026-11-14T09:31:15.834383+00:00"
    }
  }
}

### 5. The installed file is the file at tag v0.1.1

$ git -c advice.detachedHead=false clone -q --depth 1 --branch v0.1.1 https://github.com/PanLu09/hermes-weather-brief /tmp/tap-v0.1.1

$ sha256sum /tmp/tap-v0.1.1/skills/weather-brief/SKILL.md ~/.hermes/skills/weather-brief/SKILL.md
d319613f18bc8ce0aa7684e738e05804b45f03c9186187dc84868b5efd910767  /tmp/tap-v0.1.1/skills/weather-brief/SKILL.md
d319613f18bc8ce0aa7684e738e05804b45f03c9186187dc84868b5efd910767  /root/.hermes/skills/weather-brief/SKILL.md

### 6a. Run the skill, preloaded with -s

$ hermes chat -s weather-brief -q "Give me a weather brief for Los Angeles." --oneshot
Query: Give me a weather brief for Los Angeles.
Initializing agent...
  ⚠ tirith security scanner enabled but not available — command scanning will use pattern matching only
────────────────────────────────────────


┌─ Reasoning ──────────────────────────────────────────────────────────────────┐
The user wants a weather brief for Los Angeles. According to the weather-brief skill,
 I should:
1. First try the weather_forecast tool if available
2. If not available or it fails, use web_search

Let me check if weather_forecast is available - it's not in my tool list, so I'll
 need to use web_search.
└──────────────────────────────────────────────────────────────────────────────┘
  ┊ 🔍 preparing web_search…
  ┊ 🔍 search    Los Angeles weather forecast today  0.2s

┌─ Reasoning ──────────────────────────────────────────────────────────────────┐
The search results have current weather data. Let me extract the key information:

From result #4 (weatherapi.com), the current conditions as of 2026-11-14 01:15 (which
 is 1:15 AM PST):
- Temperature: 16.6°C / 61.9°F
- Condition: Patchy light drizzle
- Chance of rain: 58%
- Humidity: 88%

From result #1 (weather25.com), today's forecast (Nov 14):
- High: 20°C / 68°F
- Low: 14°C / 57°F
- Patchy rain possible, 9.3 mm

From result #2 (Times of India), today's forecast (Nov 14):
- High: 22°C / 72°F
- Low: 13°C / 55°F
- A shower in spots early; blend of sun and clouds

Let me compile this into a brief. The data comes from web search since there's no weather_forecast
 tool available.
└──────────────────────────────────────────────────────────────────────────────┘

╭─ ☤ Hermes ───────────────────────────────────────────────────────────────────╮
- Now (1:15 AM PST): 62°F (16.6°C), patchy light drizzle, 58% chance of rain, 88% humidity — from web search (weatherapi.com)
- Today (Nov 14): High 68–72°F (20–22°C) / Low 55–57°F (13–14°C), patchy rain possible early then sun and clouds, ~9 mm rain expected — from web search (weather25.com, Times of India)
- Plan for: Morning drizzle tapering off; keep an umbrella handy for the commute. Evening clears to partly cloudy.
╰──────────────────────────────────────────────────────────────────────────────╯

Resume this session with:
  hermes --resume 20261114_093118_fa0aba
  hermes -c "Weather brief for Los Angeles"

Session:        20261114_093118_fa0aba
Title:          Weather brief for Los Angeles
Duration:       1m 0s
Messages:       4 (1 user, 2 tool calls)

### 6b. Run it again without preloading: the agent has to load the installed skill itself

$ hermes chat -q "Use the weather-brief skill to give me a weather brief for Los Angeles." --oneshot
Query: Use the weather-brief skill to give me a weather brief for Los Angeles.
Initializing agent...
────────────────────────────────────────


┌─ Reasoning ──────────────────────────────────────────────────────────────────┐
The user is asking for a weather brief for Los Angeles. They mentioned the "weather-brief"
 skill, which is listed in the available skills. I should load that skill and use it to get the weather
 brief.
└──────────────────────────────────────────────────────────────────────────────┘
  ┊ 📚 preparing skill_view…
  ┊ 📚 skill     weather-brief  0.0s

┌─ Reasoning ──────────────────────────────────────────────────────────────────┐
The skill is available. Now I need to get the weather for Los Angeles. Let me first check if there
's a weather_forecast tool available by searching for it.
└──────────────────────────────────────────────────────────────────────────────┘
  ┊ ⚡ preparing a tool search…
  ┊ 🔎 Searching tools · weather_forecast city  0.0s

┌─ Reasoning ──────────────────────────────────────────────────────────────────┐
The weather_forecast tool is not available. According to the skill, I should use web_search
 instead to get the weather for Los Angeles.
└──────────────────────────────────────────────────────────────────────────────┘
  ┊ 🔍 preparing web_search…
  ┊ 🔍 search    Los Angeles weather forecast today  0.2s

┌─ Reasoning ──────────────────────────────────────────────────────────────────┐
Based on the search results, I have good weather data for Los Angeles. Let me extract
 the key information:

1. Current conditions (from weatherapi.com): 16.6°C (61.9°F), Patchy light drizzle, chance
 of rain 58%
2. Today (Nov 14): High 20°C (68°F) / Low 14°C (57°F), Patchy rain possible, 9.3mm
 rain
3. Tomorrow (Nov 15): High 21°C (70°F) / Low 14°C (57°F), Partly cloudy, 0mm rain


This data comes from web search since the weather_forecast tool wasn't available. I'll format
 this into a brief as the skill specifies.
└──────────────────────────────────────────────────────────────────────────────┘

╭─ ☤ Hermes ───────────────────────────────────────────────────────────────────╮
Based on web search data (Open-Meteo tool not available):

- Now: 62°F (17°C) with patchy light drizzle — 58% chance of rain
- Today (Nov 14): High 68°F / Low 57°F — patchy rain possible, ~9mm expected
- Tomorrow (Nov 15): Drier and slightly warmer — high 70°F / low 57°F, partly cloudy, minimal rain chance

The rain tapers off overnight; tomorrow looks like the better day for outdoor plans. Keep an umbrella handy today.
╰──────────────────────────────────────────────────────────────────────────────╯

Resume this session with:
  hermes --resume 20261114_093219_11192b
  hermes -c "Weather brief Los Angeles"

Session:        20261114_093219_11192b
Title:          Weather brief Los Angeles
Duration:       13s
Messages:       8 (1 user, 6 tool calls)

### 7. Evidence from the session database
# Tool calls per session, in order. (A skill preloaded with -s is added to the system prompt at
# call time and is not stored, so session 6a shows no skill_view; 6b must call skill_view.)

$ sqlite3 ~/.hermes/state.db "select m.session_id, json_extract(m.tool_calls, '\$[0].function.name'), json_extract(m.tool_calls, '\$[0].function.arguments') from messages m where m.tool_calls is not null order by m.id;"
20261114_093118_fa0aba|web_search|{"query":"Los Angeles weather forecast today","limit":5}
20261114_093219_11192b|skill_view|{"name":"weather-brief"}
20261114_093219_11192b|tool_search|{"queries":["weather_forecast city","weather forecast tool"]}
20261114_093219_11192b|web_search|{"query":"Los Angeles weather forecast today","limit":5}

$ sqlite3 ~/.hermes/state.db "select id, model, source from sessions order by started_at;"
20261114_093118_fa0aba|nvidia/nemotron-3-ultra-550b-a55b|oneshot
20261114_093219_11192b|nvidia/nemotron-3-ultra-550b-a55b|oneshot
```
