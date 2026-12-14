"""GET /v1/session: the server-verified identity (owner + server instance) offline copies are bound to."""

from __future__ import annotations

from app.config import Settings
from app.models import User
from tests.conftest import Api

SESSION_KEYS = {"owner_id", "server_instance_id", "auth_mode"}


def test_session_shape_and_no_store_headers(api):
    r = api.get("/v1/session")
    assert r.status_code == 200, r.text
    assert set(r.json()) == SESSION_KEYS
    assert r.json()["auth_mode"] == "dev"
    assert r.headers["Cache-Control"] == "no-store"
    assert r.headers["Pragma"] == "no-cache"


def test_owner_id_is_the_verified_header_user(api):
    assert api.get("/v1/session").json()["owner_id"] == "alice"


def test_server_instance_id_matches_trip_status(api, imported):
    status = api.get(f"/v1/trips/{imported['id']}/status")
    assert status.status_code == 200, status.text
    assert api.get("/v1/session").json()["server_instance_id"] == status.json()["server_instance_id"]


def test_server_instance_id_is_non_empty_and_stable(api):
    first = api.get("/v1/session").json()["server_instance_id"]
    assert isinstance(first, str) and first
    assert api.get("/v1/session").json()["server_instance_id"] == first


def test_unauthenticated_without_header(client):
    r = client.get("/v1/session")
    assert r.status_code == 401
    assert r.json()["detail"]["code"] == "UNAUTHENTICATED"
    assert "owner_id" not in r.text and "server_instance_id" not in r.text


def test_auth_unavailable_when_dev_auth_disabled(client):
    client.app.state.settings = Settings(
        app_env="production", database_url="sqlite://", auth_mode="dev", edit_proposer_ai="mock"
    )
    r = client.get("/v1/session", headers={"X-Dev-User": "alice"})
    assert r.status_code == 503
    assert r.json()["detail"]["code"] == "AUTH_UNAVAILABLE"
    assert "owner_id" not in r.text and "server_instance_id" not in r.text


def test_session_does_not_create_users(client, database):
    r = Api(client, "nobody").get("/v1/session")
    assert r.status_code == 200, r.text
    with database.sessionmaker() as s:
        assert s.get(User, "nobody") is None


def test_two_users_get_own_owner_id_and_same_instance(api, other_api):
    a = api.get("/v1/session").json()
    b = other_api.get("/v1/session").json()
    assert a["owner_id"] == "alice" and b["owner_id"] == "mallory"
    assert a["server_instance_id"] == b["server_instance_id"]


def test_rejects_invalid_dev_user_header(client):
    r = client.get("/v1/session", headers={"X-Dev-User": "alice@example.com"})
    assert r.status_code == 422
