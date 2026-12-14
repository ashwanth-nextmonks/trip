from __future__ import annotations

import itertools
import os

# Dev auth is refused unless APP_ENV is explicitly development/test (default is production).
os.environ.setdefault("APP_ENV", "test")
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app import clock
from app.config import Settings
from app.db import Base, Database
from app.main import create_app

_counter = itertools.count()


@pytest.fixture(autouse=True)
def _reset_clock() -> Iterator[None]:
    """No test may leak a frozen or shifted app clock into the next one."""
    yield
    clock.reset()


def _test_db_url(tmp_path) -> str:
    # Set TEST_DATABASE_URL=postgresql+psycopg://... to run the same suite on PostgreSQL.
    return os.environ.get("TEST_DATABASE_URL") or f"sqlite:///{(tmp_path / 'test.db').as_posix()}"


@pytest.fixture
def no_fake_now(monkeypatch: pytest.MonkeyPatch) -> None:
    """For tests that deliberately boot a non-test APP_ENV (e.g. production refusals). CI also runs the suite with
    TRIP_FAKE_NOW set, and the clock guard rightly refuses any non-test boot with it first; that refusal is tested in
    test_clock_guard.py, so these tests clear it to reach the check they are about. Assertions are unchanged."""
    monkeypatch.delenv("TRIP_FAKE_NOW", raising=False)


@pytest.fixture
def database(tmp_path) -> Iterator[Database]:
    db = Database(_test_db_url(tmp_path))
    Base.metadata.drop_all(db.engine)
    Base.metadata.create_all(db.engine)
    yield db
    Base.metadata.drop_all(db.engine)
    db.engine.dispose()


def make_settings(url: str, ai: str = "mock") -> Settings:
    # Functional suites (incl. hypothesis property tests) send far more AI requests per minute than a person can;
    # the per-user rate limit and monthly cap are exercised with explicit settings in tests/test_ai_providers.py.
    return Settings(
        app_env="test", database_url=url, auth_mode="dev", ai_provider=ai, ai_user_requests_per_minute=1_000_000
    )


class Api:
    """Test client acting as one dev user; generates a fresh Idempotency-Key per write by default."""

    def __init__(self, client: TestClient, user: str) -> None:
        self.client, self.user = client, user

    def _headers(self, key: str | None) -> dict[str, str]:
        return {"X-Dev-User": self.user, "Idempotency-Key": key or f"test-key-{next(_counter):06d}"}

    def get(self, path: str, **kw: Any):
        return self.client.get(path, headers={"X-Dev-User": self.user}, **kw)

    def post(self, path: str, json: Any = None, key: str | None = None):
        return self.client.post(path, json=json, headers=self._headers(key))

    def patch(self, path: str, json: Any = None, key: str | None = None):
        return self.client.patch(path, json=json, headers=self._headers(key))

    def delete(self, path: str):
        return self.client.delete(path, headers={"X-Dev-User": self.user})


@pytest.fixture
def client(database: Database) -> Iterator[TestClient]:
    app = create_app(make_settings(str(database.engine.url)), database=database)
    with TestClient(app) as c:
        yield c


@pytest.fixture
def api(client: TestClient) -> Api:
    return Api(client, "alice")


@pytest.fixture
def other_api(client: TestClient) -> Api:
    return Api(client, "mallory")


@pytest.fixture
def imported(api: Api) -> dict[str, Any]:
    r = api.post("/v1/trips/import-pilot-fixture")
    assert r.status_code == 201, r.text
    return r.json()


@pytest.fixture
def draft(api: Api, imported: dict[str, Any]) -> dict[str, Any]:
    r = api.post(f"/v1/trips/{imported['id']}/versions", json={"base_version_id": imported["imported_version_id"]})
    assert r.status_code == 201, r.text
    return r.json()


@pytest.fixture
def db(database: Database):
    """Session with the curated pilot place catalog loaded (CR-005)."""
    from app.places.seed import load_fixture

    with database.sessionmaker() as s:
        load_fixture(s)
        yield s


@pytest.fixture
def seeded(database: Database) -> None:
    from app.places.seed import load_fixture

    with database.sessionmaker() as s:
        load_fixture(s)
