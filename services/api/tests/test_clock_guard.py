"""Guards against real-clock time bombs: app code reads "now" only through app.clock, TRIP_FAKE_NOW is test-only, and
the time-sensitive suites pass with the clock shifted before and well after the October 2026 pilot trip."""

from __future__ import annotations

import ast
import os
import subprocess
import sys
import time
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from app import clock
from app.config import Settings
from app.main import create_app
from tests.conftest import make_settings

API_ROOT = Path(__file__).resolve().parents[1]
APP_DIR = API_ROOT / "app"

# Modules whose assertions depend on the app clock (each pins it explicitly or derives instants from app.clock).
TIME_SENSITIVE = [
    "tests/test_curation.py",
    "tests/test_places.py",
    "tests/test_review_regressions.py",
    "tests/test_offline_package.py",
    "tests/qa/test_qa_unknowns_routing.py",
]


# --- (a) no direct real-clock reads outside app/clock.py ------------------------------------------------------
_DT_ATTRS = ("now", "utcnow", "today")
_TIME_FUNCS = ("time", "time_ns", "gmtime", "localtime")


def clock_reads(source: str) -> list[str]:
    """References to the real clock, called or not (e.g. `default=datetime.now`): datetime.now/utcnow/today,
    date.today and time.time/time_ns/gmtime/localtime, however imported."""
    tree = ast.parse(source)
    modules: dict[str, str] = {}  # local name -> "datetime" | "time"
    classes: set[str] = set()  # local names bound to datetime.datetime / datetime.date
    funcs: set[str] = set()  # local names bound to time.time & co
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                if a.name in ("datetime", "time"):
                    modules[a.asname or a.name] = a.name
        elif isinstance(node, ast.ImportFrom) and node.module in ("datetime", "time"):
            for a in node.names:
                if node.module == "datetime" and a.name in ("datetime", "date"):
                    classes.add(a.asname or a.name)
                if node.module == "time" and a.name in _TIME_FUNCS:
                    funcs.add(a.asname or a.name)
    found = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load) and node.id in funcs:
            found.append(f"{node.lineno}: {node.id}")
        elif isinstance(node, ast.Attribute):
            v = node.value
            if node.attr in _DT_ATTRS:
                if isinstance(v, ast.Name) and v.id in classes:
                    found.append(f"{node.lineno}: {v.id}.{node.attr}")
                elif (
                    isinstance(v, ast.Attribute)
                    and v.attr in ("datetime", "date")
                    and isinstance(v.value, ast.Name)
                    and modules.get(v.value.id) == "datetime"
                ):
                    found.append(f"{node.lineno}: {v.value.id}.{v.attr}.{node.attr}")
            elif node.attr in _TIME_FUNCS and isinstance(v, ast.Name) and modules.get(v.id) == "time":
                found.append(f"{node.lineno}: {v.id}.{node.attr}")
    return found


@pytest.mark.parametrize(
    "source",
    [
        "from datetime import datetime\ndatetime.now()",
        "from datetime import UTC, datetime as dt\ndt.now(UTC)",
        "from datetime import datetime\ndatetime.utcnow()",
        "from datetime import date\ndate.today()",
        "import datetime\ndatetime.datetime.now()",
        "import datetime as d\nd.date.today()",
        "import time\ntime.time()",
        "from time import time\ntime()",
    ],
)
def test_scanner_detects_real_clock_reads(source):
    assert clock_reads(source), source


def test_scanner_allows_clock_free_code():
    assert clock_reads("from datetime import datetime\ndatetime.fromisoformat('2026-10-21T00:00:00+00:00')") == []
    assert clock_reads("import time\ntime.monotonic()\nfrom app import clock\nclock.utcnow()") == []


def test_app_reads_the_clock_only_through_app_clock():
    sources = [*sorted(APP_DIR.rglob("*.py")), *sorted((API_ROOT / "scripts").rglob("*.py"))]
    offenders = {
        str(p.relative_to(API_ROOT)): hits
        for p in sources
        if p != APP_DIR / "clock.py" and (hits := clock_reads(p.read_text(encoding="utf-8")))
    }
    assert offenders == {}, offenders


# --- (b) TRIP_FAKE_NOW ------------------------------------------------------------------------------------------
@pytest.fixture
def env_clock(monkeypatch) -> Iterator[pytest.MonkeyPatch]:
    """Let a test change APP_ENV/TRIP_FAKE_NOW; the shift is re-read from the restored environment afterwards."""
    monkeypatch.delenv(clock.FAKE_NOW_ENV, raising=False)
    clock._forget_env_shift()
    yield monkeypatch
    clock._forget_env_shift()


@pytest.mark.parametrize("app_env", ["production", "development", None])
def test_fake_now_outside_test_env_fails_loudly(env_clock, app_env):
    env_clock.setenv(clock.FAKE_NOW_ENV, "2027-06-01T12:00:00Z")
    if app_env is None:
        env_clock.delenv("APP_ENV", raising=False)  # unset means production
    else:
        env_clock.setenv("APP_ENV", app_env)
    with pytest.raises(RuntimeError, match="TRIP_FAKE_NOW"):
        clock.utcnow()
    with pytest.raises(RuntimeError, match="TRIP_FAKE_NOW"):
        clock.today_local()


@pytest.mark.parametrize("app_env", ["production", "development"])
def test_app_refuses_to_start_with_fake_now_outside_test(env_clock, tmp_path, app_env):
    # The process environment says test (conftest), but the app's resolved settings decide.
    env_clock.setenv(clock.FAKE_NOW_ENV, "2027-06-01T12:00:00Z")
    url = f"sqlite:///{(tmp_path / 'boot.db').as_posix()}"
    with pytest.raises(RuntimeError, match="TRIP_FAKE_NOW"):
        create_app(Settings(app_env=app_env, database_url=url, auth_mode="dev", edit_proposer_ai="mock"))
    create_app(make_settings(url))  # APP_ENV=test boots


def test_fake_now_in_test_env_shifts_the_clock(env_clock):
    env_clock.setenv("APP_ENV", "test")
    env_clock.setenv(clock.FAKE_NOW_ENV, "2027-06-01T12:00:00Z")
    target = datetime(2027, 6, 1, 12, tzinfo=UTC)
    first = clock.utcnow()
    assert first.tzinfo is not None
    assert target <= first < target + timedelta(seconds=5)
    time.sleep(0.02)
    assert clock.utcnow() > first  # time keeps advancing from the faked instant


def test_fake_now_must_carry_an_offset(env_clock):
    env_clock.setenv("APP_ENV", "test")
    env_clock.setenv(clock.FAKE_NOW_ENV, "2027-06-01T12:00:00")
    with pytest.raises(ValueError, match="timezone-aware"):
        clock.utcnow()


def test_without_override_the_clock_is_real(env_clock):
    now = clock.utcnow()
    assert now.tzinfo is not None
    assert abs(now - datetime.now(UTC)) < timedelta(seconds=1)


def test_freeze_travel_and_reset(env_clock):
    instant = datetime(2026, 10, 21, 12, tzinfo=UTC)
    with clock.freeze(instant) as frozen:
        assert clock.utcnow() == instant
        frozen.move_to(instant + timedelta(days=1))
        assert clock.utcnow() == instant + timedelta(days=1)
    with clock.travel_to(instant):
        assert instant <= clock.utcnow() < instant + timedelta(seconds=5)
    with pytest.raises(ValueError):
        clock.freeze(datetime(2026, 10, 21)).__enter__()  # noqa: DTZ001  naive instants are refused
    frozen_cm = clock.freeze(instant)
    frozen_cm.__enter__()
    clock.reset()
    assert abs(clock.utcnow() - datetime.now(UTC)) < timedelta(seconds=1)


# --- (c) time-sensitive suites under shifted clocks ------------------------------------------------------------
@pytest.mark.parametrize("fake_now", ["2026-09-01T12:00:00Z", "2027-06-01T12:00:00Z"])
def test_time_sensitive_suites_pass_under_shifted_clock(fake_now):
    env = {**os.environ, "APP_ENV": "test", "PYTHONPATH": ".", clock.FAKE_NOW_ENV: fake_now}
    cmd = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", *TIME_SENSITIVE]
    r = subprocess.run(cmd, cwd=API_ROOT, env=env, capture_output=True, text=True, timeout=1800)  # noqa: S603
    tail = "\n".join((r.stdout + r.stderr).splitlines()[-60:])
    assert r.returncode == 0, f"TRIP_FAKE_NOW={fake_now}: {' '.join(cmd)} exited {r.returncode}\n{tail}"
