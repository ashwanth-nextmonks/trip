"""The app clock seam must reach request handlers (which TestClient runs on worker threads, not the test's thread) and
must never leak a frozen/shifted instant from one test into the next."""

from __future__ import annotations

import os
import subprocess
import sys
import textwrap
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import clock
from tests.conftest import Api

API_ROOT = Path(__file__).resolve().parents[1]
MID_TRIP = datetime(2026, 10, 24, 18, tzinfo=UTC)  # 11:00 in Page, AZ (MST, no DST) and in Las Vegas (PDT)


def _probe(client: TestClient) -> None:
    """Register a test-only route that reports the clock and thread it runs on."""
    if any(getattr(r, "path", None) == "/__qa_clock" for r in client.app.routes):
        return

    @client.app.get("/__qa_clock")
    def qa_clock() -> dict[str, object]:  # sync handler: runs in the anyio worker thread pool
        return {"now": clock.utcnow().isoformat(), "thread": threading.get_ident()}


def test_frozen_clock_is_seen_inside_handler_threads(client):
    _probe(client)
    with clock.freeze(MID_TRIP) as frozen:
        body = client.get("/__qa_clock").json()
        assert body["thread"] != threading.get_ident()  # really another thread
        assert datetime.fromisoformat(body["now"]) == MID_TRIP
        frozen.move_to(MID_TRIP + timedelta(days=3))
        assert datetime.fromisoformat(client.get("/__qa_clock").json()["now"]) == MID_TRIP + timedelta(days=3)
    real = datetime.fromisoformat(client.get("/__qa_clock").json()["now"])
    assert abs(real - clock.utcnow()) < timedelta(seconds=5)  # restored on exit, inside handlers too


def test_travel_to_is_seen_inside_handler_threads(client):
    _probe(client)
    with clock.travel_to(MID_TRIP):
        seen = datetime.fromisoformat(client.get("/__qa_clock").json()["now"])
    assert MID_TRIP <= seen < MID_TRIP + timedelta(seconds=30)


def test_column_defaults_written_in_a_handler_use_the_frozen_clock(api: Api):
    with clock.freeze(MID_TRIP):
        trip = api.post("/v1/trips/import-pilot-fixture").json()
        v = api.get(f"/v1/trips/{trip['id']}/versions/{trip['imported_version_id']}").json()
    assert datetime.fromisoformat(v["created_at"]) == MID_TRIP


@pytest.mark.parametrize(
    ("instant", "phase"),
    [
        # Each instant falls on the same side of the Oct 21-27 trip in every zone from UTC-12 to UTC+14, so the
        # expectation holds whatever the server host's timezone (the dashboard groups by server-local date).
        (datetime(2026, 9, 1, 12, tzinfo=UTC), "upcoming"),
        (MID_TRIP, "active"),
        (datetime(2027, 6, 1, 12, tzinfo=UTC), "past"),
    ],
)
def test_dashboard_phase_follows_the_app_clock(api: Api, instant, phase):
    trip = api.post("/v1/trips/import-pilot-fixture").json()
    with clock.freeze(instant):
        groups = api.get("/v1/me/dashboard").json()["trips"]
    assert {k: [t["id"] for t in v] for k, v in groups.items()} == {
        p: ([trip["id"]] if p == phase else []) for p in ("upcoming", "active", "past")
    }


def test_conftest_resets_a_leaked_override_before_the_next_test(tmp_path):
    """Run an inner session with tests/conftest.py as a plugin: test 1 deliberately never exits its freeze, test 2
    (on a fresh TestClient app) must see the real clock both directly and inside a handler."""
    inner = tmp_path / "test_inner_clock_leak.py"
    inner.write_text(
        textwrap.dedent(
            """
            from datetime import UTC, datetime, timedelta
            from app import clock

            PAST = datetime(2026, 10, 21, 7, tzinfo=UTC)
            LEAKED = []  # keeps the generator alive: a collected @contextmanager runs its finally and un-freezes

            def test_1_leaks_a_freeze():
                LEAKED.append(clock.freeze(PAST))
                LEAKED[0].__enter__()  # never exited
                assert clock.utcnow() == PAST

            def test_2_sees_the_real_clock(client):
                assert abs(clock.utcnow() - datetime.now(UTC)) < timedelta(seconds=5)
                @client.app.get("/__inner_clock")
                def inner_clock():
                    return {"now": clock.utcnow().isoformat()}
                seen = datetime.fromisoformat(client.get("/__inner_clock").json()["now"])
                assert abs(seen - datetime.now(UTC)) < timedelta(seconds=5)
            """
        ),
        encoding="utf-8",
    )
    env = {k: v for k, v in os.environ.items() if k != clock.FAKE_NOW_ENV}
    env.update({"APP_ENV": "test", "PYTHONPATH": str(API_ROOT)})
    cmd = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-p", "tests.conftest",
           "--rootdir", str(tmp_path), str(inner)]  # fmt: skip
    r = subprocess.run(cmd, cwd=API_ROOT, env=env, capture_output=True, text=True, timeout=300)  # noqa: S603
    out = r.stdout + r.stderr
    assert r.returncode == 0 and "2 passed" in out, out[-3000:]
