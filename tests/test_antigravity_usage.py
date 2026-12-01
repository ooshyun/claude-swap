"""Antigravity reports use ocx, never Google credentials."""

import json
import subprocess
from unittest.mock import Mock

import pytest

from claude_swap import antigravity_usage
from claude_swap.antigravity_usage import _find_ocx, read_antigravity_usage

NOW = 1796117220.918
REPORT = {
    "provider": "google-antigravity",
    "report": {
        "provider": "google-antigravity",
        "label": "Google Antigravity",
        "source": "google-antigravity:retrieveUserQuotaSummary",
        "quota": {
            "customWindows": [
                {"label": "Gem", "percent": 1.39706, "resetAt": 1796134812000},
                {"label": "Gem (Weekly)", "percent": 0.349265, "resetAt": 1796721612000},
                {"label": "Cla", "percent": 0},
                {"label": "Cla (Weekly)", "percent": 0},
            ],
            "updatedAt": 1796117220918,
        },
        "updatedAt": 1796117220918,
        "routingQuota": {"state": "unknown"},
    },
}
ACCOUNTS = {"accounts": [
    {"active": False, "plan": "g1-ultra-tier"},
    {"active": True, "plan": "g1-pro-tier"},
], "notes": []}


@pytest.fixture(autouse=True)
def ocx_path(monkeypatch):
    monkeypatch.setattr(antigravity_usage, "_find_ocx", lambda: "/fake/ocx")


def runner(report=REPORT, accounts=ACCOUNTS):
    return Mock(side_effect=[json.dumps(report), json.dumps(accounts)])


def test_report_maps_sections_windows_plan_and_epoch_milliseconds(tmp_path):
    run = runner()
    tool = read_antigravity_usage(tmp_path, now=NOW, runner=run)

    assert (tool.key, tool.name, tool.plan, tool.note) == (
        "antigravity", "Antigravity", "pro", None,
    )
    assert [section.label for section in tool.sections] == ["Gemini", "Claude"]
    gemini, claude = [section.entry for section in tool.sections]
    assert gemini.last_good == {
        "five_hour": {"pct": 1.39706, "resets_at": "2026-12-01T14:20:12Z"},
        "seven_day": {"pct": 0.349265, "resets_at": "2026-12-08T09:20:12Z"},
    }
    assert claude.last_good == {"five_hour": {"pct": 0.0}, "seven_day": {"pct": 0.0}}
    assert (gemini.fetched_at, gemini.age_s, gemini.last_error) == (NOW, 0, None)
    assert [call.args[0] for call in run.call_args_list] == [
        ["/fake/ocx", "account", "refresh", "google-antigravity", "--json"],
        ["/fake/ocx", "account", "list", "google-antigravity", "--json"],
    ]


def test_cache_within_ttl_and_fetch_false_do_not_run_ocx(tmp_path):
    read_antigravity_usage(tmp_path, now=NOW, runner=runner())
    run = Mock(side_effect=AssertionError("must not fetch"))
    for age, fetch in ((179, True), (600, False)):
        tool = read_antigravity_usage(tmp_path, now=NOW + age, fetch=fetch, runner=run)
        assert tool.plan == "pro"
        assert tool.sections[0].entry.last_good["five_hour"]["pct"] == 1.39706
        assert tool.sections[0].entry.age_s == age
    run.assert_not_called()


def test_failure_serves_last_good_and_backs_off_for_sixty_seconds(tmp_path):
    read_antigravity_usage(tmp_path, now=NOW, runner=runner())
    run = Mock(side_effect=TimeoutError("offline"))
    failed = read_antigravity_usage(tmp_path, now=NOW + 180, runner=run)
    again = read_antigravity_usage(tmp_path, now=NOW + 239, runner=run)
    assert failed.sections[0].entry.last_good["five_hour"]["pct"] == 1.39706
    assert again.sections[0].entry.last_error == "TimeoutError"
    assert again.sections[0].entry.age_s == 239
    assert run.call_count == 1
    recovered = read_antigravity_usage(tmp_path, now=NOW + 240, runner=runner())
    assert recovered.sections[0].entry.last_error is None
    assert recovered.sections[0].entry.age_s == 0


def test_initial_failure_stays_hidden_and_backs_off(tmp_path):
    run = Mock(side_effect=RuntimeError("no account"))
    assert read_antigravity_usage(tmp_path, now=NOW, runner=run) is None
    assert read_antigravity_usage(tmp_path, now=NOW + 59, runner=run) is None
    assert run.call_count == 1
    assert read_antigravity_usage(tmp_path, now=NOW + 60, runner=runner()).plan == "pro"


def test_missing_ocx_hides_cached_report(tmp_path, monkeypatch):
    assert read_antigravity_usage(tmp_path, now=NOW, runner=runner()).plan == "pro"
    monkeypatch.setattr(antigravity_usage, "_find_ocx", lambda: None)
    run = Mock(side_effect=AssertionError("must not fetch"))
    assert read_antigravity_usage(tmp_path, now=NOW, runner=run) is None
    run.assert_not_called()


@pytest.mark.parametrize("body", [
    "not json", "null", "[]", "{}", '{"report":{"quota":{}}}',
    '{"report":{"quota":{"customWindows":[]}}}',
    '{"report":{"quota":{"customWindows":[{"label":"Gem","percent":"NaN"}]}}}',
])
def test_invalid_report_is_hidden_until_success(tmp_path, body):
    run = Mock(return_value=body)
    assert read_antigravity_usage(tmp_path, now=NOW, runner=run) is None
    assert read_antigravity_usage(tmp_path, now=NOW + 60, runner=runner()).plan == "pro"


def test_unknown_label_weekly_first_and_missing_plan(tmp_path):
    report = {"report": {"quota": {"customWindows": [
        {"label": "Other (Weekly)", "percent": 12},
        {"label": "Other", "percent": 4},
    ]}}}
    tool = read_antigravity_usage(
        tmp_path, now=NOW, runner=runner(report, {"accounts": [{"active": True}]}),
    )
    assert tool.plan == ""
    assert tool.sections[0].label == "Other"
    assert tool.sections[0].entry.last_good == {
        "five_hour": {"pct": 4.0}, "seven_day": {"pct": 12.0},
    }


def test_account_list_failure_does_not_replace_last_good(tmp_path):
    read_antigravity_usage(tmp_path, now=NOW, runner=runner())
    run = Mock(side_effect=[json.dumps(REPORT), "not json"])
    tool = read_antigravity_usage(tmp_path, now=NOW + 180, runner=run)
    assert tool.plan == "pro"
    assert tool.sections[0].entry.fetched_at == NOW
    assert tool.sections[0].entry.last_error == "JSONDecodeError"


def test_corrupt_cache_can_be_replaced_by_a_report(tmp_path):
    (tmp_path / "antigravity_usage.json").write_text('{"fetchedAt":"bad"}')
    tool = read_antigravity_usage(tmp_path, now=NOW, runner=runner())
    assert tool.plan == "pro"
    assert tool.sections[0].entry.age_s == 0


def test_fetch_false_without_cache_never_runs(tmp_path):
    run = Mock(side_effect=AssertionError("must not fetch"))
    assert read_antigravity_usage(tmp_path, now=NOW, fetch=False, runner=run) is None
    run.assert_not_called()
    assert read_antigravity_usage(tmp_path, now=NOW, runner=runner()).plan == "pro"


def test_default_runner_captures_stdout_with_timeout(tmp_path, monkeypatch):
    run = Mock(side_effect=[
        subprocess.CompletedProcess([], 0, json.dumps(REPORT), ""),
        subprocess.CompletedProcess([], 0, json.dumps(ACCOUNTS), ""),
    ])
    monkeypatch.setattr(antigravity_usage.subprocess, "run", run)
    tool = read_antigravity_usage(tmp_path, now=NOW)
    assert tool.plan == "pro"
    assert run.call_args_list[0].kwargs == {
        "capture_output": True, "text": True, "check": True, "timeout": 20,
    }


@pytest.mark.parametrize("error", [
    subprocess.CalledProcessError(1, ["ocx"]),
    subprocess.TimeoutExpired(["ocx"], 20),
    FileNotFoundError("ocx"),
])
def test_subprocess_failure_is_hidden(tmp_path, monkeypatch, error):
    monkeypatch.setattr(antigravity_usage.subprocess, "run", Mock(side_effect=error))
    assert read_antigravity_usage(tmp_path, now=NOW) is None
    assert read_antigravity_usage(tmp_path, now=NOW + 60, runner=runner()).plan == "pro"


def test_ocx_path_takes_priority(monkeypatch):
    monkeypatch.setattr(antigravity_usage.shutil, "which", lambda name: "/custom/ocx")
    assert _find_ocx() == "/custom/ocx"


@pytest.mark.parametrize("location", [
    "/opt/homebrew/bin/ocx", "/usr/local/bin/ocx", "/isolated/.local/bin/ocx",
])
def test_ocx_launchd_fallback_paths(monkeypatch, location):
    from pathlib import Path

    monkeypatch.setattr(antigravity_usage.shutil, "which", lambda name: None)
    monkeypatch.setattr(Path, "home", lambda: Path("/isolated"))
    monkeypatch.setattr(Path, "is_file", lambda path: str(path) == location)
    monkeypatch.setattr(antigravity_usage.os, "access", lambda path, mode: True)
    assert _find_ocx() == location
    monkeypatch.setattr(antigravity_usage.os, "access", lambda path, mode: False)
    assert _find_ocx() is None
