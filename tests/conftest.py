"""Fixtures for the a3-assistant plugin tests."""
import pytest

from a3_plugin_loader import load_plugin


@pytest.fixture
def plugin(tmp_path, monkeypatch):
    monkeypatch.setenv("A3_STATE_DIR", str(tmp_path / "a3"))
    monkeypatch.setenv("A3_EMAIL_ALLOWLIST", "test.inbox+priya@example.com, test.inbox+daniel@example.com")
    monkeypatch.setenv("GMAIL_ADDRESS", "test.inbox@example.com")
    monkeypatch.setenv("GMAIL_APP_PASSWORD", "abcd efgh ijkl mnop")
    return load_plugin()
