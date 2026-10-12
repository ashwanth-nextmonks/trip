from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app)


def test_health():
    assert client.get("/health").json()["status"] == "ok"


def test_import_immutable_and_weekday_warning():
    r = client.get("/v1/trips/pilot")
    assert r.status_code == 200
    assert len(r.json()["days"]) == 7
    assert r.json()["days"][-1]["screenshot_weekday"] == "Monday"
    issues = client.get("/v1/trips/pilot/validation").json()["issues"]
    assert any(x["date"] == "2026-10-27" and x["actual"] == "Tuesday" for x in issues)


def test_preview_never_changes_original_and_cannot_commit_unverified():
    original = client.get("/v1/trips/pilot").json()
    p = client.post(
        "/v1/trips/pilot/replan/preview",
        json={
            "date": "2026-10-27",
            "instruction": "skip Horseshoe Bend",
            "proposed_places": ["Lower Antelope Canyon", "Las Vegas airport"],
        },
    )
    assert p.status_code == 200
    assert "22:00 flight (user-provided)" in p.json()["protected_events"]
    assert p.json()["feasibility"] == "unverified"
    assert (
        client.post(
            "/v1/trips/pilot/replan/" + p.json()["proposal_id"] + "/decision", json={"approved": True}
        ).status_code
        == 409
    )
    assert client.get("/v1/trips/pilot").json() == original


def test_emergency_never_claims_dispatch():
    data = client.get("/v1/emergency/us").json()
    assert data["automatic_dispatch"] is False
    assert data["last_known_location"] is None
    assert data["text_to_911"] == "availability_unknown"
