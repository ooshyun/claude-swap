"""Read Antigravity quota through ocx without accessing Google credentials."""

from __future__ import annotations

import json
import logging
import math
import os
import shutil
import subprocess
import time
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path

from claude_swap import poll_policy
from claude_swap.settings import atomic_write_json
from claude_swap.tool_usage import ToolSection, ToolUsage
from claude_swap.usage_store import UsageEntry

_logger = logging.getLogger(__name__)
CACHE_FILE = "antigravity_usage.json"
RETRY_AFTER_FAILURE_S = 60.0


def _find_ocx() -> str | None:
    found = shutil.which("ocx")
    if found:
        return found
    for path in (
        Path("/opt/homebrew/bin/ocx"),
        Path("/usr/local/bin/ocx"),
        Path.home() / ".local/bin/ocx",
    ):
        if path.is_file() and os.access(path, os.X_OK):
            return str(path)
    return None


def _run(argv: list[str]) -> str:
    return subprocess.run(
        argv, capture_output=True, text=True, check=True, timeout=20,
    ).stdout


def _number(value: object) -> float:
    if isinstance(value, bool):
        raise ValueError("Expected a finite number")
    number = float(value)
    if not math.isfinite(number):
        raise ValueError("Expected a finite number")
    return number


def _sections(windows: list) -> dict[str, dict]:
    if not isinstance(windows, list) or not windows:
        raise ValueError("Missing custom quota windows")
    sections: dict[str, dict] = {}
    for window in windows:
        label = window["label"]
        if not isinstance(label, str) or not label.strip():
            raise ValueError("Missing quota window label")
        weekly = label.endswith(" (Weekly)")
        label = label.removesuffix(" (Weekly)")
        label = {"Gem": "Gemini", "Cla": "Claude"}.get(label, label)
        key = "seven_day" if weekly else "five_hour"
        usage = sections.setdefault(label, {})
        if key in usage:
            raise ValueError("Duplicate quota window")
        row: dict = {"pct": _number(window["percent"])}
        reset = window.get("resetAt")
        if reset is not None:
            row["resets_at"] = (
                datetime.fromtimestamp(_number(reset) / 1000, timezone.utc)
                .isoformat(timespec="seconds")
                .replace("+00:00", "Z")
            )
        usage[key] = row
    return sections


def _load_cache(path: Path) -> dict:
    try:
        cache = json.loads(path.read_text())
        for key in ("fetchedAt", "lastAttemptAt"):
            if cache.get(key) is not None:
                cache[key] = _number(cache[key])
        if cache.get("lastGood") is not None:
            _sections(cache["lastGood"])
            if cache.get("fetchedAt") is None:
                return {}
        if not isinstance(cache.get("plan", ""), str):
            return {}
        return cache
    except (OSError, ValueError, TypeError, KeyError, AttributeError, OverflowError):
        return {}


def _to_result(cache: dict, now: float) -> ToolUsage | None:
    if cache.get("lastGood") is None:
        return None
    fetched_at = cache["fetchedAt"]
    return ToolUsage(
        key="antigravity",
        name="Antigravity",
        plan=cache.get("plan") or "",
        sections=tuple(
            ToolSection(label, UsageEntry(
                last_good=usage,
                fetched_at=fetched_at,
                age_s=max(0.0, now - fetched_at),
                last_attempt_at=cache.get("lastAttemptAt"),
                last_error=cache.get("lastError"),
            ))
            for label, usage in _sections(cache["lastGood"]).items()
        ),
        note=None,
    )


def read_antigravity_usage(
    cache_dir: Path,
    *,
    fetch: bool = True,
    now: float | None = None,
    runner: Callable[[list[str]], str] | None = None,
) -> ToolUsage | None:
    """Serve cached quota, refreshing through ocx only when stale and eligible."""
    now = time.time() if now is None else now
    binary = _find_ocx()
    if binary is None:
        return None
    path = cache_dir / CACHE_FILE
    cache = _load_cache(path)
    fetched = cache.get("fetchedAt")
    attempt = cache.get("lastAttemptAt")
    fresh = fetched is not None and now - fetched < poll_policy.SERVE_TTL_S
    backing_off = (
        cache.get("lastError") and attempt is not None
        and now - attempt < RETRY_AFTER_FAILURE_S
    )
    if not fetch or fresh or backing_off:
        return _to_result(cache, now)
    run = runner if runner is not None else _run
    try:
        report = json.loads(run([binary, "account", "refresh", "google-antigravity", "--json"]))
        windows = report["report"]["quota"]["customWindows"]
        _sections(windows)
        accounts = json.loads(run([binary, "account", "list", "google-antigravity", "--json"]))
        if not isinstance(accounts["accounts"], list):
            raise ValueError("Missing account list")
        active = next((a for a in accounts["accounts"] if a.get("active") is True), {})
        plan = active.get("plan") or ""
        cache = {
            "plan": plan.strip().removeprefix("g1-").removesuffix("-tier"),
            "lastGood": windows,
            "fetchedAt": now,
            "lastAttemptAt": now,
            "lastError": None,
        }
    except Exception as error:  # noqa: BLE001 - optional display data cannot break cswap
        cache = {**cache, "lastAttemptAt": now, "lastError": type(error).__name__}
        _logger.debug("Antigravity usage fetch failed: %s", type(error).__name__)
    try:
        atomic_write_json(path, cache)
    except OSError:
        _logger.debug("Could not cache Antigravity usage", exc_info=True)
    return _to_result(cache, now)
