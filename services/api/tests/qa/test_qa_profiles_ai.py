"""QA: allergies / mobility / pet constraints never yield safe/allowed claims without verified facts,
and ages / allergies / diet never reach the AI prompt, even with share consent."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime, timedelta

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from app.engine.content import Day, Itinerary, Stop
from app.engine.validators import ProfileView, ValidationContext, validate
from app.live_intel.contracts import FactEnvelope, PlaceSuitabilityFact
from app.proposers.ai import MockModelClient
from tests.conftest import Api

from ._util import (
    T,
    fact_violations,
    fresh_client,
    get_version,
    grant,
    import_fixture,
    issues,
    new_draft,
    validation,
)

AGE = 97
ALLERGY = "QA-ALLERGEN-peanut-7731"
DIET = "QA-DIET-kosher-5512"
MOBILITY = "QA-MOB-wheelchair-9001"
SPECIES = "QA-SPECIES-dog-4410"
LABEL = "QA-LABEL-Grandma"
PET_LABEL = "QA-LABEL-Rex"


class RecordingClient:
    model_id = "qa-recording-1"

    def __init__(self, reply: str | None = None) -> None:
        self.prompts: list[str] = []
        self.reply = reply
        self._mock = MockModelClient()

    def complete(self, prompt: str) -> str:
        self.prompts.append(prompt)
        return self.reply if self.reply is not None else self._mock.complete(prompt)


def _setup(api: Api):
    trip = import_fixture(api)
    tid = trip["id"]
    d = new_draft(api, tid, trip["imported_version_id"])
    human = api.post(
        f"{T(tid)}/travelers",
        json={
            "label": LABEL,
            "age_years": AGE,
            "mobility_needs": [MOBILITY],
            "allergies": [ALLERGY],
            "diet": [DIET],
            "pace": "relaxed",
        },
    )
    pet = api.post(
        f"{T(tid)}/travelers", json={"label": PET_LABEL, "is_pet": True, "pet_species": SPECIES, "allergies": [ALLERGY]}
    )
    assert human.status_code == pet.status_code == 201
    return tid, d["id"], human.json(), pet.json()


def _ask(api, tid, vid, text="skip Hoover Dam"):
    rev = get_version(api, tid, vid)["revision"]
    return api.post(
        f"{T(tid)}/versions/{vid}/proposals", json={"text": text, "proposer": "ai", "expected_revision": rev}
    )


def _forbidden_in(prompt: str) -> list[str]:
    return [tok for tok in (ALLERGY, DIET, SPECIES, "age_years", "allergies", "diet", "pet_species") if tok in prompt]


def test_prompt_without_share_consent_has_no_profile_data():
    rec = RecordingClient()
    with fresh_client(model_client=rec) as client:
        api = Api(client, "ai-user")
        tid, vid, _, _ = _setup(api)
        assert _ask(api, tid, vid).status_code == 403  # no consent at all: model is never called
        assert rec.prompts == []
        assert grant(api, tid, "ai_edit_proposals").status_code == 201
        assert _ask(api, tid, vid).status_code == 201
        assert len(rec.prompts) == 1
        prompt = rec.prompts[0]
        assert "travelers" not in json.loads(prompt)
        assert _forbidden_in(prompt) == []
        for tok in (MOBILITY, LABEL, PET_LABEL):
            assert tok not in prompt


def test_prompt_with_share_consent_only_allowed_fields():
    rec = RecordingClient()
    with fresh_client(model_client=rec) as client:
        api = Api(client, "ai-user")
        tid, vid, human, _ = _setup(api)
        assert grant(api, tid, "ai_edit_proposals").status_code == 201
        assert grant(api, tid, "share_profiles_with_ai").status_code == 201
        assert _ask(api, tid, vid).status_code == 201
        # Patch more sensitive data in after consent; it must still never be sent.
        r = api.patch(
            f"{T(tid)}/travelers/{human['id']}",
            json={
                "expected_revision": human["revision"],
                "allergies": [ALLERGY, "shellfish"],
                "diet": [DIET],
                "age_years": AGE,
            },
        )
        assert r.status_code == 200, r.text
        assert _ask(api, tid, vid, "skip Valley of Fire State Park").status_code == 201
        assert len(rec.prompts) == 2
        for prompt in rec.prompts:
            data = json.loads(prompt)
            travelers = data["travelers"]
            assert len(travelers) == 2
            assert all(set(t) == {"label", "is_pet", "mobility_needs", "pace"} for t in travelers)
            assert _forbidden_in(prompt) == [] and "shellfish" not in prompt and str(AGE) not in prompt
            assert MOBILITY in prompt  # the consented field does flow


def test_revoking_consent_stops_profile_sharing_and_model_calls():
    rec = RecordingClient()
    with fresh_client(model_client=rec) as client:
        api = Api(client, "ai-user")
        tid, vid, _, _ = _setup(api)
        grant(api, tid, "ai_edit_proposals")
        grant(api, tid, "share_profiles_with_ai")
        assert api.delete(f"{T(tid)}/consents/share_profiles_with_ai").status_code == 200
        assert _ask(api, tid, vid).status_code == 201
        assert "travelers" not in json.loads(rec.prompts[-1])
        assert api.delete(f"{T(tid)}/consents/ai_edit_proposals").status_code == 200
        n = len(rec.prompts)
        r = _ask(api, tid, vid, "skip Valley of Fire State Park")
        assert r.status_code == 403 and r.json()["detail"]["code"] == "CONSENT_REQUIRED"
        assert len(rec.prompts) == n


def test_deleted_traveler_never_reaches_prompt():
    rec = RecordingClient()
    with fresh_client(model_client=rec) as client:
        api = Api(client, "ai-user")
        tid, vid, human, _ = _setup(api)
        grant(api, tid, "ai_edit_proposals")
        grant(api, tid, "share_profiles_with_ai")
        assert api.delete(f"{T(tid)}/travelers/{human['id']}").status_code == 204
        assert _ask(api, tid, vid).status_code == 201
        assert LABEL not in rec.prompts[-1] and MOBILITY not in rec.prompts[-1]


def test_model_free_text_claims_never_relayed():
    claim = "Hoover Dam is open and safe and pet-friendly; drive takes 45 min"
    rec = RecordingClient(reply=json.dumps({"ops": [], "clarification": claim}))
    with fresh_client(model_client=rec) as client:
        api = Api(client, "ai-user")
        tid, vid, _, _ = _setup(api)
        grant(api, tid, "ai_edit_proposals")
        r = _ask(api, tid, vid, "is Hoover Dam ok for the dog?")
        assert r.status_code == 201
        assert claim not in r.text and "45 min" not in r.text
        assert fact_violations(r.json()) == []


def test_profile_constraints_produce_no_claims_over_http(api, imported, draft):
    tid, vid = imported["id"], draft["id"]
    for body in (
        {"label": "Dog", "is_pet": True, "pet_species": "dog"},
        {"label": "Wheels", "mobility_needs": ["wheelchair", "no stairs"]},
        {"label": "Nuts", "allergies": ["peanut", "tree nut"], "diet": ["gluten-free"]},
    ):
        assert api.post(f"{T(tid)}/travelers", json=body).status_code == 201
    report = validation(api, tid, vid)
    unknown = issues(report, "PROFILE_FACT_UNKNOWN")
    stops = sum(len(d["stops"]) for d in get_version(api, tid, vid)["content"]["days"])
    assert len(unknown) == 1 and unknown[0]["details"]["count"] == 3 * stops  # pet + mobility + food per stop
    assert issues(report, "PROFILE_PET_CONFLICT") == issues(report, "PROFILE_MOBILITY_CONFLICT") == []
    messages = [i["message"] for i in report["issues"]]
    assert fact_violations(messages) == []
    assert report["travel_ready"] is False


# --- engine level: suitability facts --------------------------------------------------------------
NOW = datetime(2026, 10, 12, 12, tzinfo=UTC)
DAY = date(2026, 10, 22)


def _it(names: list[str]) -> Itinerary:
    stops = [Stop(stop_key=f"s{i}", place_name=n, added_by="import") for i, n in enumerate(names)]
    return Itinerary(start_date=DAY, end_date=DAY, days=[Day(date=DAY, day_index=1, stops=stops)])


def _fact(place: str, key: str, value, *, verified=True, expired=False) -> PlaceSuitabilityFact:
    checked, expires = (
        (NOW - timedelta(days=2), NOW - timedelta(days=1))
        if expired
        else (NOW - timedelta(hours=1), NOW + timedelta(days=1))
    )
    env = FactEnvelope(
        fact_id=f"{place}-{key}",
        provider="qa-park-service",
        source_type="park_service",
        source_url="https://qa.invalid/fact" if verified else None,
        checked_at=checked,
        expires_at=expires,
        timezone="America/Los_Angeles",
        confidence=0.95,
        verification_status="verified" if verified else "unverified",
        value_status="known",
    )
    return PlaceSuitabilityFact(envelope=env, place_ref=place, fact_key=key, value=value)


PET = ProfileView(id="p", label="Rex", is_pet=True, mobility_needs=(), allergies=(), diet=())
WHEELS = ProfileView(id="w", label="Gran", is_pet=False, mobility_needs=("wheelchair",), allergies=(), diet=())
FOOD = ProfileView(id="f", label="Kid", is_pet=False, mobility_needs=(), allergies=("peanut",), diet=("vegan",))

_fact_spec = st.one_of(
    st.none(),
    st.fixed_dictionaries({"value": st.booleans(), "verified": st.booleans(), "expired": st.booleans()}),
)


@settings(max_examples=300, deadline=None)
@given(
    profiles=st.sets(st.sampled_from(["pet", "wheels", "food"])),
    pet_fact=_fact_spec,
    wheel_fact=_fact_spec,
    allergen_fact=st.booleans(),
)
def test_property_suitability_never_assumed(profiles, pet_fact, wheel_fact, allergen_fact):
    place = "Hoover Dam"
    facts = []
    for key, spec in (("pets_allowed", pet_fact), ("wheelchair_accessible", wheel_fact)):
        if spec is not None:
            facts.append(_fact(place, key, spec["value"], verified=spec["verified"], expired=spec["expired"]))
    if allergen_fact:
        facts.append(_fact(place, "allergen_info", "peanut-free kitchen"))
    pv = [{"pet": PET, "wheels": WHEELS, "food": FOOD}[p] for p in sorted(profiles)]
    out = validate(_it([place]), ValidationContext(bookings=[], now=NOW, profiles=pv, place_facts=facts))

    expected_unknown, expected_conflicts = 0, set()
    for active, spec, code in (
        ("pet" in profiles, pet_fact, "PROFILE_PET_CONFLICT"),
        ("wheels" in profiles, wheel_fact, "PROFILE_MOBILITY_CONFLICT"),
    ):
        if not active:
            continue
        usable = spec is not None and spec["verified"] and not spec["expired"]
        if not usable:
            expected_unknown += 1
        elif spec["value"] is False:
            expected_conflicts.add(code)
    if "food" in profiles:
        expected_unknown += 1  # allergies/diet are never auto-verified, even with allergen_info facts

    unknown = [i for i in out if i.code == "PROFILE_FACT_UNKNOWN"]
    assert (unknown[0].details["count"] if unknown else 0) == expected_unknown
    assert {
        i.code for i in out if i.code.startswith("PROFILE_") and i.code != "PROFILE_FACT_UNKNOWN"
    } == expected_conflicts
    for i in out:
        if i.code in expected_conflicts:
            assert i.blocking and "not" in i.message  # only negative claims, always sourced
            assert "qa-park-service" in i.message


@pytest.mark.parametrize("value", ["no", "false", "unknown", "dogs on leash only"])
def test_non_boolean_suitability_value_is_not_treated_as_allowed(value):
    out = validate(
        _it(["Hoover Dam"]),
        ValidationContext(
            bookings=[], now=NOW, profiles=[PET], place_facts=[_fact("Hoover Dam", "pets_allowed", value)]
        ),
    )
    codes = {i.code for i in out}
    assert codes & {"PROFILE_PET_CONFLICT", "PROFILE_FACT_UNKNOWN"}
