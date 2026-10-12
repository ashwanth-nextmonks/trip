from __future__ import annotations

import json

import pytest

from app.config import FIXTURE_PATH
from app.engine.normalize import normalize
from app.engine.ops import OpError, apply_ops, parse_ops
from app.proposers import ai, rule_parser

RAW = FIXTURE_PATH.read_bytes()
IT = normalize(json.loads(RAW), "trip-1").itinerary


def key(name):
    return next(s.stop_key for d in IT.days for s in d.stops if s.place_name == name)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("skip Horseshoe Bend", [{"op": "remove_stop", "stop_key": key("Horseshoe Bend")}]),
        ("remove hoover dam from day 2", [{"op": "remove_stop", "stop_key": key("Hoover Dam")}]),
        (
            "add Synthetic Viewpoint to day 2 after Hoover Dam",
            [
                {
                    "op": "add_stop",
                    "day_date": "2026-10-22",
                    "place_name": "Synthetic Viewpoint",
                    "after_stop_key": key("Hoover Dam"),
                }
            ],
        ),
        (
            "move Coral Pink Sand Dunes to day 5",
            [
                {
                    "op": "move_stop",
                    "stop_key": key("Coral Pink Sand Dunes"),
                    "to_day_date": "2026-10-25",
                    "after_stop_key": None,
                }
            ],
        ),
        (
            "set Riverside Walk time ~10:15",
            [
                {
                    "op": "set_time",
                    "stop_key": key("Riverside Walk"),
                    "planned_local_time": "10:15",
                    "time_qualifier": "approx",
                }
            ],
        ),
        (
            "note day 3: pick up equipment first",
            [{"op": "set_note", "day_date": "2026-10-23", "text": "pick up equipment first"}],
        ),
        ("overnight day 1: Las Vegas", [{"op": "set_overnight", "day_date": "2026-10-21", "label": "Las Vegas"}]),
    ],
)
def test_parser_golden(text, expected):
    r = rule_parser.parse(IT, text)
    assert r.status == "parsed", r.messages
    assert r.ops == expected
    apply_ops(IT, parse_ops(r.ops), "rule_parser")  # every parsed op is applicable


def test_move_relative_produces_reorder():
    r = rule_parser.parse(IT, "move Valley of Fire State Park before Hoover Dam")
    assert r.ops[0]["op"] == "reorder_day"
    out = apply_ops(IT, parse_ops(r.ops), "rule_parser")
    assert [s.place_name for s in out.days[1].stops] == [
        "Seven Magic Mountains",
        "Valley of Fire State Park",
        "Hoover Dam",
        "St. George",
    ]


@pytest.mark.parametrize(
    ("text", "status"),
    [
        ("make the trip more fun", "unparsed"),
        ("skip St. George", "ambiguous"),  # day 2 and day 5
        ("skip Vegas", "ambiguous"),  # Las Vegas Strip, Las Vegas, Las Vegas airport
        ("skip Grand Canyon", "not_found"),
        ("add Diner to day 9", "not_found"),
        ("skip Horseshoe Bend; teleport to Paris", "unparsed"),  # all-or-nothing
    ],
)
def test_parser_never_guesses(text, status):
    r = rule_parser.parse(IT, text)
    assert r.status == status and r.ops == []


def test_parser_cannot_target_bookings():
    # Bookings are not stops; their labels never match a stop name.
    r = rule_parser.parse(IT, "remove 22:00 flight")
    assert r.ops == []


# --- AI boundary --------------------------------------------------------------------------------
def test_mock_ai_maps_conversational_request():
    p = ai.propose(ai.MockModelClient(), IT, "Let's skip Horseshoe Bend.", None)
    assert p.ops == [{"op": "remove_stop", "stop_key": key("Horseshoe Bend")}]


def test_mock_ai_unclear_request_returns_clarification_not_ops():
    p = ai.propose(ai.MockModelClient(), IT, "make it more relaxing", None)
    assert p.ops == [] and p.clarification


def test_prompt_excludes_profiles_without_consent_and_sensitive_fields_always():
    prompt = json.loads(ai.build_prompt(IT, "x", None))
    assert "travelers" not in prompt
    prof = ai.ProfileSummary(label="Kid", is_pet=False, mobility_needs=("stroller",), pace="relaxed")
    prompt = json.loads(ai.build_prompt(IT, "x", [prof]))
    assert set(prompt["travelers"][0]) == {"label", "is_pet", "mobility_needs", "pace"}  # no age/allergy/diet


class ScriptedModel:
    model_id = "scripted"

    def __init__(self, output: str) -> None:
        self.output = output

    def complete(self, prompt: str) -> str:
        return self.output


@pytest.mark.parametrize(
    "output",
    [
        "Sure! I removed it.",  # not JSON
        json.dumps({"ops": [], "approved": True}),  # extra top-level key
        json.dumps([{"op": "remove_stop", "stop_key": "x"}]),  # not an object
    ],
)
def test_malformed_model_output_rejected(output):
    with pytest.raises(ValueError):
        ai.propose(ScriptedModel(output), IT, "x", None)


@pytest.mark.parametrize(
    "ops",
    [
        [{"op": "add_stop", "day_date": "2026-10-23", "place_name": "Narrows", "drive_minutes": 30}],
        [{"op": "add_stop", "day_date": "2026-10-23", "place_name": "Narrows", "open_hours": "8-5"}],
        [{"op": "set_booking", "booking_id": "x", "time": "07:00"}],
        [{"op": "publish"}],
    ],
)
def test_model_ops_with_facts_or_privileged_actions_fail_schema(ops):
    p = ai.propose(ScriptedModel(json.dumps({"ops": ops})), IT, "x", None)
    with pytest.raises(ValueError):
        parse_ops(p.ops)


def test_model_cannot_use_manual_only_ops():
    p = ai.propose(
        ScriptedModel(
            json.dumps({"ops": [{"op": "set_time", "stop_key": key("Riverside Walk"), "planned_local_time": "06:00"}]})
        ),
        IT,
        "x",
        None,
    )
    with pytest.raises(OpError) as err:
        apply_ops(IT, parse_ops(p.ops), "mock_ai")
    assert err.value.code == "PROPOSER_FORBIDDEN_OP"
