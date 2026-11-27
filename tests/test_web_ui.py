"""Tests for container/web_ui.py: the grader chat page, its proxy to Hermes, and /a3/alerts."""
import http.server
import json
import os
import sys
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime

import pytest

HW3 = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(HW3, "container"))
import web_ui  # noqa: E402

KEY = "test-key-0123456789abcdef"


def write_run(home, job_id, name, run_ts, response=None, mtime=None):
    """A Hermes run record as cron writes it: title, Run Time (local time), prompt, optional response.
    `mtime` defaults to the run time; a restored snapshot gives old files a new mtime."""
    run = datetime.fromtimestamp(run_ts, web_ui.LOCAL_TZ)
    path = home / "cron" / "output" / job_id / f"{run:%Y-%m-%d_%H-%M-%S}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    text = f"# Cron Job: {name}\n\n**Job ID:** {job_id}\n**Run Time:** {run:%Y-%m-%d %H:%M:%S}\n\n"
    if response is None:
        text += "Script gate returned `wakeAgent=false` — agent skipped.\n"
    else:
        text += "## Prompt\n\nWrite the briefing. Reply [SILENT] if there is nothing new.\n\n## Response\n\n" + response + "\n"
    path.write_text(text, encoding="utf-8")
    os.utime(path, (mtime or run_ts, mtime or run_ts))
    return path


NOW = time.time()


@pytest.fixture
def home(tmp_path):
    write_run(tmp_path, "rem1", "a3-meeting-reminder", NOW - 600)                       # skipped by the script gate
    write_run(tmp_path, "rem1", "a3-meeting-reminder", NOW - 300,
              "Meeting at 11:00-11:30 Demo sync with Priya. Want me to pull related emails?")
    write_run(tmp_path, "brief", "a3-morning-briefing", NOW - 200, "[SILENT]")
    write_run(tmp_path, "other", "some-other-job", NOW - 100, "not ours")
    write_run(tmp_path, "recap", "a3-evening-recap", NOW - 3 * 86400, "Old recap")      # older than a day
    return tmp_path


def test_only_delivered_messages_of_our_jobs_from_the_last_day(home):
    items = web_ui.delivered_messages(str(home), now=NOW)
    assert [i["job"] for i in items] == ["meeting reminder"]
    assert items[0]["text"].startswith("Meeting at 11:00-11:30 Demo sync with Priya")
    assert items[0]["time"] == datetime.fromtimestamp(NOW - 300, web_ui.LOCAL_TZ).strftime("%Y-%m-%d %H:%M:%S")
    assert items[0]["id"].startswith(os.path.join("cron", "output", "rem1", ""))


def test_the_word_silent_in_the_prompt_does_not_hide_a_delivered_message(home):
    write_run(home, "brief", "a3-morning-briefing", NOW - 50, "Interviews today: none.")
    assert [i["job"] for i in web_ui.delivered_messages(str(home), now=NOW)] == ["meeting reminder", "morning briefing"]


def test_order_and_age_come_from_the_run_time_not_the_file_time(home):
    """After a snapshot restore every file has the same new mtime: order by Run Time, and keep old runs out."""
    restored = NOW - 30
    for path in (home / "cron" / "output").glob("*/*.md"):
        os.utime(path, (restored, restored))
    write_run(home, "brief", "a3-morning-briefing", NOW - 900, "Briefing", mtime=restored)
    items = web_ui.delivered_messages(str(home), now=NOW)
    assert [i["text"] for i in items] == ["Briefing", "Meeting at 11:00-11:30 Demo sync with Priya. Want me to pull related emails?"]
    # a page that polled before the restore must not get the restored old recap as a new alert
    assert "Old recap" not in [i["text"] for i in web_ui.delivered_messages(str(home), since=NOW - 60, now=NOW)]


def test_polling_returns_files_written_after_the_last_poll(home):
    since = NOW - 10
    assert web_ui.delivered_messages(str(home), since=since, now=NOW) == []
    # a run that started before the last poll and finished after it still counts
    write_run(home, "recap", "a3-evening-recap", since - 120, "Recap that took two minutes", mtime=NOW)
    assert [i["text"] for i in web_ui.delivered_messages(str(home), since=since, now=NOW)] == ["Recap that took two minutes"]


def test_limit_keeps_the_newest(home):
    for k in range(5):
        write_run(home, "rem1", "a3-meeting-reminder", NOW - 100 + k, f"Meeting {k}")
    assert [i["text"] for i in web_ui.delivered_messages(str(home), now=NOW, limit=2)] == ["Meeting 3", "Meeting 4"]


class FakeHermes(http.server.BaseHTTPRequestHandler):
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        out = json.dumps({"choices": [{"message": {"content": "echo: " + body["messages"][-1]["content"]}}],
                          "auth": self.headers.get("Authorization")}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)

    def log_message(self, *args):
        pass


@pytest.fixture
def server(home, monkeypatch):
    backend = http.server.HTTPServer(("127.0.0.1", 0), FakeHermes)
    threading.Thread(target=backend.serve_forever, daemon=True).start()
    monkeypatch.setattr(web_ui, "BACKEND_PORT", backend.server_address[1])
    monkeypatch.setenv("API_SERVER_KEY", KEY)
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setattr(web_ui.ProxyHandler, "log_message", lambda *a: None)
    ui = web_ui.ThreadedServer(("127.0.0.1", 0), web_ui.ProxyHandler)
    threading.Thread(target=ui.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{ui.server_address[1]}"
    ui.shutdown()
    backend.shutdown()


def get(url, key=None):
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {key}"} if key else {})
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def test_alerts_need_the_api_key(server):
    assert get(server + "/a3/alerts")[0] == 401
    assert get(server + "/a3/alerts", "wrong-key")[0] == 401
    status, body = get(server + "/a3/alerts", KEY)
    data = json.loads(body)
    assert status == 200 and [i["job"] for i in data["items"]] == ["meeting reminder"]
    assert abs(data["now"] - time.time()) < 5


def test_alerts_since_returns_only_newer(server, home):
    now = time.time()
    status, body = get(server + f"/a3/alerts?since={now}", KEY)
    assert status == 200 and json.loads(body)["items"] == []
    write_run(home, "rem1", "a3-meeting-reminder", now + 1, "Meeting at 13:30")
    assert [i["text"] for i in json.loads(get(server + f"/a3/alerts?since={now}", KEY)[1])["items"]] == ["Meeting at 13:30"]


def test_alerts_are_off_without_a_server_key(server, monkeypatch):
    monkeypatch.delenv("API_SERVER_KEY")
    assert get(server + "/a3/alerts", KEY)[0] == 503


def test_chat_page_and_proxy_still_work(server):
    status, page = get(server + "/")
    assert status == 200 and b"pollAlerts" in page and b"/v1/chat/completions" in page
    req = urllib.request.Request(server + "/v1/chat/completions", method="POST",
                                 data=json.dumps({"model": "hermes-agent", "messages": [{"role": "user", "content": "hi"}]}).encode(),
                                 headers={"Content-Type": "application/json", "Authorization": f"Bearer {KEY}"})
    with urllib.request.urlopen(req, timeout=5) as r:
        data = json.loads(r.read())
    assert data["choices"][0]["message"]["content"] == "echo: hi"
    assert data["auth"] == f"Bearer {KEY}"                      # the key is passed on to Hermes
