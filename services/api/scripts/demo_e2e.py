"""End-to-end itinerary workflow against a REAL running API (no mocks). Prints a Markdown transcript.

Usage (server must be running, e.g. `uvicorn app.main:app --port 8000` with APP_ENV=development):
  python scripts/demo_e2e.py run    --base http://127.0.0.1:8000 --state demo_state.json
  # stop and restart the server process, then:
  python scripts/demo_e2e.py verify --base http://127.0.0.1:8000 --state demo_state.json

Every write uses explicit, user-equivalent actions. The demo never changes a fixed time (booking) and only
publishes after the explicit approval call. It uses the development identity header only.
"""

from __future__ import annotations

import argparse
import json
import sys
import uuid
from pathlib import Path
from typing import Any

import httpx

USER = "e2e-demo-traveler"
LINES: list[str] = []


def say(text: str = "") -> None:
    LINES.append(text)
    print(text)


class Client:
    def __init__(self, base: str) -> None:
        self.http = httpx.Client(base_url=base, timeout=30, headers={"X-Dev-User": USER})

    def call(self, method: str, path: str, body: Any = None, *, expect: int | tuple[int, ...] = 200) -> Any:
        headers = {"Idempotency-Key": f"e2e-{uuid.uuid4()}"} if method in ("POST", "PATCH") else {}
        r = self.http.request(method, path, json=body, headers=headers)
        ok = r.status_code in ((expect,) if isinstance(expect, int) else expect)
        say(f"- `{method} {path}` → **{r.status_code}**{'' if ok else '  ❌ UNEXPECTED'}")
        if not ok:
            say(f"  - body: `{r.text[:400]}`")
            raise SystemExit(1)
        return r.json() if r.content else None


def day(version: dict[str, Any], n: int) -> dict[str, Any]:
    return next(d for d in version["content"]["days"] if d["day_index"] == n)


def run(c: Client, state_path: Path) -> None:
    say("## 1. Load the Vegas trip")
    health = c.call("GET", "/health")
    say(
        f"  - health: routing_provider=`{health['routing_provider']}`, ai_proposer=`{health['ai_proposer']}`, "
        f"auth=`{health['auth']}`"
    )
    trip = c.call("POST", "/v1/trips/import-pilot-fixture", expect=201)
    tid, v1 = trip["id"], trip["imported_version_id"]
    raw = c.call("GET", f"/v1/trips/{tid}/raw-imports")[0]
    say(f"  - trip `{tid}`; original import sha256 `{raw['payload_sha256'][:16]}…`, intact={raw['intact']}")

    say("\n## 2. Inspect a day (Day 7, 2026-10-27)")
    imported = c.call("GET", f"/v1/trips/{tid}/versions/{v1}")
    d7 = day(imported, 7)
    bookings = {b["id"]: b for b in c.call("GET", f"/v1/trips/{tid}/bookings")}
    say(f"  - weekday label in import: `{d7['source_weekday_label']}` (calendar: Tuesday)")
    say(f"  - stops: {', '.join(s['place_name'] for s in d7['stops'])}")
    for bid in d7["booking_ids"]:
        b = bookings[bid]
        say(
            f"  - fixed time: `{b['raw_text']}` → time {b['planned_local_time']} ({b['time_qualifier']}), "
            f"zone `{b['planned_tz']}` ({b['tz_status']}), status `{b['status']}`"
        )

    say("\n## 3. Create a draft and request an edit (preview only)")
    draft = c.call("POST", f"/v1/trips/{tid}/versions", {"base_version_id": v1}, expect=201)
    vid = draft["id"]
    p = c.call(
        "POST",
        f"/v1/trips/{tid}/versions/{vid}/proposals",
        {"text": "skip Horseshoe Bend", "proposer": "rule", "expected_revision": 1},
        expect=201,
    )
    say(f"  - proposal status `{p['status']}`, ops `{json.dumps(p['ops'])}`")
    say("  - preview diff:")
    for line in p["preview"]["diff"]["lines"]:
        say(f"    > {line}")
    still = c.call("GET", f"/v1/trips/{tid}/versions/{vid}")
    say(
        f"  - draft unchanged by preview: revision={still['revision']}, Horseshoe Bend present="
        f"{any(s['place_name'] == 'Horseshoe Bend' for s in day(still, 7)['stops'])}"
    )

    say("\n## 4. Attempts to modify fixed times are rejected")
    flight = next(b for b in bookings.values() if b["raw_text"].startswith("22:00"))
    c.call(
        "POST",
        f"/v1/trips/{tid}/versions/{vid}/ops",
        {"expected_revision": 1, "ops": [{"op": "remove_booking", "booking_id": flight["id"]}]},
        expect=422,
    )
    say("  - a manual op that targets a booking is rejected by the closed edit-op schema")
    nl = c.call(
        "POST",
        f"/v1/trips/{tid}/versions/{vid}/proposals",
        {"text": "move 22:00 flight to day 6", "proposer": "rule", "expected_revision": 1},
        expect=201,
    )
    say(f"  - natural-language attempt → parse_status `{nl['parse_status']}`, ops {nl['ops']}, status `{nl['status']}`")
    c.call(
        "POST",
        f"/v1/trips/{tid}/versions/{vid}/ops",
        {
            "expected_revision": 1,
            "ops": [
                {"op": "move_stop", "stop_key": day(still, 7)["stops"][0]["stop_key"], "to_day_date": "2026-10-26"}
            ],
        },
    )
    after_move = c.call("GET", f"/v1/trips/{tid}/versions/{vid}")
    say(
        f"  - a valid soft-stop edit is allowed (revision now {after_move['revision']}); fixed times still on day 7: "
        f"{all(bid in day(after_move, 7)['booking_ids'] for bid in d7['booking_ids'])}"
    )

    say("\n## 5. Apply the previewed proposal (stale) and re-request")
    c.call(
        "POST", f"/v1/trips/{tid}/proposals/{p['id']}/apply", {"expected_revision": after_move["revision"]}, expect=409
    )
    say("  - the old proposal is refused as stale because the draft changed after it was made")
    # Undo the move so the demo publishes the requested change only.
    c.call(
        "POST",
        f"/v1/trips/{tid}/versions/{vid}/ops",
        {
            "expected_revision": after_move["revision"],
            "ops": [
                {
                    "op": "move_stop",
                    "stop_key": day(still, 7)["stops"][0]["stop_key"],
                    "to_day_date": "2026-10-27",
                    "after_stop_key": "^",
                }
            ],
        },
    )
    cur = c.call("GET", f"/v1/trips/{tid}/versions/{vid}")
    p2 = c.call(
        "POST",
        f"/v1/trips/{tid}/versions/{vid}/proposals",
        {"text": "skip Horseshoe Bend", "proposer": "rule", "expected_revision": cur["revision"]},
        expect=201,
    )
    applied = c.call("POST", f"/v1/trips/{tid}/proposals/{p2['id']}/apply", {"expected_revision": cur["revision"]})
    say(f"  - applied to draft: status `{applied['version']['status']}` (still a draft, not published)")

    say("\n## 6. Try to publish before the user resolves blockers")
    v = c.call("GET", f"/v1/trips/{tid}/versions/{vid}")
    blocked = c.http.post(
        f"/v1/trips/{tid}/versions/{vid}/publish",
        json={"approve": True, "expected_revision": v["revision"], "content_sha256": v["content_sha256"]},
        headers={"Idempotency-Key": f"e2e-{uuid.uuid4()}"},
    )
    codes = sorted({b["code"] for b in blocked.json()["detail"]["blockers"]})
    say(f"- `POST /publish` → **{blocked.status_code}** VALIDATION_BLOCKED; blocker codes: {', '.join(codes)}")
    assert blocked.status_code == 409

    say("\n## 7. The traveler resolves what only they can confirm")
    say(
        "  - DEMO INPUT, not a fact: the zones below are entered as a user would; the Antelope tour clock is set to "
        "America/Phoenix only to exercise the Arizona/Navajo advisory."
    )
    for b in c.call("GET", f"/v1/trips/{tid}/bookings"):
        zone = "America/Phoenix" if b["kind"] == "tour" else "America/Los_Angeles"
        c.call(
            "POST",
            f"/v1/trips/{tid}/bookings/{b['id']}/timezone",
            {"iana_zone": zone, "expected_revision": b["revision"], "confirm": True},
        )
    again = c.call(
        "POST",
        f"/v1/trips/{tid}/bookings/{flight['id']}/timezone",
        {"iana_zone": "America/Denver", "expected_revision": 2, "confirm": True},
        expect=409,
    )
    say(f"  - re-confirming an already-confirmed clock is refused: `{again['detail']['code'] if again else ''}`")
    val = c.call("GET", f"/v1/trips/{tid}/versions/{vid}/validation")
    resolution = {"WEEKDAY_MISMATCH": "calendar_date_confirmed", "TZ_ARIZONA_DST_ADVISORY": "operator_clock_confirmed"}
    for code in sorted({i["code"] for i in val["issues"] if i["ackable"] and i["blocking"] and not i["acknowledged"]}):
        fps = [i["fingerprint"] for i in val["issues"] if i["code"] == code]
        c.call(
            "POST",
            f"/v1/trips/{tid}/versions/{vid}/acknowledgements",
            {"fingerprints": fps, "resolution": resolution.get(code, "acknowledged")},
        )
        say(f"    - acknowledged {code} ×{len(fps)}")
    val = c.call("GET", f"/v1/trips/{tid}/versions/{vid}/validation")
    say(
        f"  - publishable={val['publishable']}, travel_ready={val['travel_ready']} "
        f"({val['travel_ready_blocker_count']} unverified items keep it from Travel-Ready)"
    )

    say("\n## 8. Explicit approval")
    v = c.call("GET", f"/v1/trips/{tid}/versions/{vid}")
    pub = c.call(
        "POST",
        f"/v1/trips/{tid}/versions/{vid}/publish",
        {"approve": True, "expected_revision": v["revision"], "content_sha256": v["content_sha256"]},
    )
    say(
        f"  - published status: `{pub['version']['status']}`; approved_by `{pub['version']['approval']['approved_by']}`"
    )
    state = {
        "trip_id": tid,
        "version_id": vid,
        "content_sha256": v["content_sha256"],
        "bookings": {
            b["id"]: [b["planned_local_time"], b["day_date"], b["planned_tz"]]
            for b in c.call("GET", f"/v1/trips/{tid}/bookings")
        },
    }
    state_path.write_text(json.dumps(state, indent=2), encoding="utf-8")
    say(f"  - state saved to `{state_path.name}` for the post-restart check")


def verify(c: Client, state_path: Path) -> None:
    s = json.loads(state_path.read_text(encoding="utf-8"))
    tid, vid = s["trip_id"], s["version_id"]
    say("## 9. After a full server restart: reload and confirm persistence")
    trip = c.call("GET", f"/v1/trips/{tid}")
    v = c.call("GET", f"/v1/trips/{tid}/versions/{vid}")
    raw = c.call("GET", f"/v1/trips/{tid}/raw-imports")[0]
    checks = {
        "published version is still the plan of record": trip["published_version_id"] == vid,
        "status is Published – Unverified": v["status"] == "published_unverified",
        "content hash unchanged": v["content_sha256"] == s["content_sha256"],
        "Horseshoe Bend removed": all(st["place_name"] != "Horseshoe Bend" for st in day(v, 7)["stops"]),
        "fixed times unchanged": {
            b["id"]: [b["planned_local_time"], b["day_date"], b["planned_tz"]] for b in trip["bookings"]
        }
        == s["bookings"],
        "original import intact": raw["intact"],
        "approval recorded with bookings snapshot": bool(v["approval"]["bookings_snapshot"]),
        "not stale since approval": v["stale_since_approval"] is False,
    }
    for name, ok in checks.items():
        say(f"  - {'✅' if ok else '❌'} {name}")
    history = c.call("GET", f"/v1/trips/{tid}/versions")
    summary = ", ".join("v{} {}".format(h["version_number"], h["status"]) for h in history)
    say(f"  - history: {summary}")
    diff = c.call("GET", f"/v1/trips/{tid}/versions/{vid}/diff")
    for line in diff["lines"]:
        say(f"    > {line}")
    if not all(checks.values()):
        raise SystemExit(1)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("mode", choices=["run", "verify"])
    ap.add_argument("--base", default="http://127.0.0.1:8000")
    ap.add_argument("--state", default="demo_state.json")
    ap.add_argument("--transcript")
    a = ap.parse_args()
    c = Client(a.base)
    (run if a.mode == "run" else verify)(c, Path(a.state))
    if a.transcript:
        with open(a.transcript, "a", encoding="utf-8") as f:
            f.write("\n".join(LINES) + "\n\n")


if __name__ == "__main__":
    sys.exit(main())
