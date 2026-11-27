"""Tests for the /run_job command of the a3-assistant plugin."""
import sys
import types


def fake_cron(monkeypatch, result=None, error=None):
    calls = []

    def trigger_job(name):
        calls.append(name)
        if error:
            raise error
        return result

    jobs = types.ModuleType("cron.jobs")
    jobs.trigger_job = trigger_job
    pkg = types.ModuleType("cron")
    pkg.jobs = jobs
    monkeypatch.setitem(sys.modules, "cron", pkg)
    monkeypatch.setitem(sys.modules, "cron.jobs", jobs)
    return calls


def test_run_job_triggers_the_named_scheduled_job(plugin, monkeypatch):
    calls = fake_cron(monkeypatch, result={"id": "abc"})
    assert "within about a minute" in plugin._cmd_run_job("briefing")
    assert "within about a minute" in plugin._cmd_run_job(" Recap ")
    plugin._cmd_run_job("reminder")
    assert calls == ["a3-morning-briefing", "a3-evening-recap", "a3-meeting-reminder"]


def test_run_job_rejects_unknown_names_without_touching_the_scheduler(plugin, monkeypatch):
    calls = fake_cron(monkeypatch, result={"id": "abc"})
    for arg in ("", "everything", "a3-morning-briefing; rm -rf /"):
        assert plugin._cmd_run_job(arg).startswith("Usage:")
    assert calls == []


def test_run_job_reports_a_missing_job_or_an_error(plugin, monkeypatch):
    fake_cron(monkeypatch, result=None)
    assert "no scheduled job" in plugin._cmd_run_job("recap")
    fake_cron(monkeypatch, error=ValueError("job is completed (terminal)"))
    assert "Could not start a3-evening-recap: job is completed" in plugin._cmd_run_job("recap")


def test_run_job_is_registered_as_a_command(plugin):
    commands = {}

    class Ctx:
        def register_tool(self, **kw):
            pass

        def register_command(self, name, handler, description, args_hint=None):
            commands[name] = handler

        def register_telegram_handler(self, factory):
            pass

        def register_hook(self, name, callback):
            commands["hook:" + name] = callback

    plugin.register(Ctx())
    assert commands["run-job"] is plugin._cmd_run_job
