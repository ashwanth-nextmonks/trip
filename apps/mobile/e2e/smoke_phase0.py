"""Phase 0 emulator smoke test of the EXISTING features against a real local API (no mocks).

Run (API on 127.0.0.1:8000, Metro on localhost:8081 reversed into the emulator, dev build installed):
    python apps/mobile/e2e/smoke_phase0.py --serial emulator-5554 --out .emulator-run/phase0

Never publishes past blockers, never places a call, never changes a fixed time.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import traceback
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from android_driver import Device, DriverError

DEV_URL = "exp+ai-trip-companion://expo-development-client/?url=http%3A%2F%2Flocalhost%3A8081"
API = "http://127.0.0.1:8000"
USER = "dev-traveler"
results: list[tuple[str, str, str]] = []


def check(name: str):
    def deco(fn):
        def run(d: Device) -> None:
            d.note(f"== {name}")
            try:
                fn(d)
                results.append((name, "PASS", ""))
            except Exception as e:  # noqa: BLE001 - record and continue with the next check
                d.screenshot(f"FAIL-{name.replace(' ', '_')[:30]}")
                results.append((name, "FAIL", f"{type(e).__name__}: {e}"))
                d.note(traceback.format_exc())

        run.__name__ = fn.__name__
        return run

    return deco


def api(method: str, path: str, body: object | None = None) -> object:
    req = urllib.request.Request(API + path, method=method, data=None if body is None else json.dumps(body).encode(),
                                 headers={"X-Dev-User": USER, "Content-Type": "application/json",
                                          "Idempotency-Key": f"smoke-{time.time_ns()}"})  # fmt: skip
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read() or b"null")


def home(d: Device) -> None:
    d.force_stop()
    d.launch(DEV_URL)
    d.wait_for("Your trips|Runtime version", timeout=120)
    d.dismiss_dev_menu()
    d.wait_for("Your trips", timeout=60)


@check("dashboard loads from the API")
def t_dashboard(d: Device) -> None:
    home(d)
    if d.find("No trips yet"):
        d.tap("Import pilot itinerary", scroll=False)
        d.wait_for("Day 1 ·", timeout=60)
        home(d)
    d.wait_for("vegas-pilot-2026")
    assert d.absent("Cannot reach the trip server"), "API unreachable"
    d.screenshot("dashboard")


@check("itinerary shows all 7 days with unknowns as unknown")
def t_itinerary(d: Device) -> None:
    for _ in range(3):  # retry a tap lost during a re-render
        d.tap("^Open trip$", exact=False, scroll=False)
        if d.find("Day 1 ·") or not d.find("^Open trip$"):
            break
    d.wait_for("Day 1 ·", timeout=60)
    d.screenshot("itinerary-top")
    seen: set[int] = set()
    text = ""
    all_text = ""
    for _ in range(40):
        text = d.screen_text()
        all_text += text
        for n in range(1, 8):
            if f"Day {n} ·" in text:
                seen.add(n)
        if seen == set(range(1, 8)):
            break
        d.scroll()
    d.screenshot("itinerary-bottom")
    assert seen == set(range(1, 8)), f"days seen: {sorted(seen)}"
    assert "Travel time: Unknown" in all_text, "travel time must be shown as Unknown"
    d.scroll_to_top()


@check("version history opens")
def t_history(d: Device) -> None:
    d.tap("^Version history$", exact=False)
    d.wait_for("Version history", timeout=30)
    d.wait_for("Original import|Version 1", timeout=30)
    d.screenshot("history")
    d.back()


@check("draft change request: preview, apply, approval gate")
def t_draft(d: Device) -> None:
    d.scroll_to_top()
    d.tap("Edit itinerary \\(new draft\\)")
    d.wait_for("Draft · version", timeout=60)
    d.screenshot("draft")
    d.tap("Describe the change you want")
    d.type_text("remove Hoover Dam")
    d.shell("input keyevent KEYCODE_ESCAPE", check=False)
    d.tap("^Preview change$")
    d.wait_for("Proposed change", timeout=60)
    d.screenshot("proposal-preview")
    d.tap("^Apply to draft$")
    d.wait_for("Changes in this draft|Revision 2|Hoover Dam", timeout=60)
    d.screenshot("applied")
    d.wait_for("Revision 2", timeout=30)
    d.scroll_to_top()
    for _ in range(30):  # the diff is rendered inline under "Changes in this draft"; Hoover Dam is now only there
        if d.find("Hoover Dam"):
            break
        d.scroll()
    d.wait_for("Hoover Dam", timeout=5)
    d.screenshot("diff")
    for _ in range(30):
        if d.find("blocking issue"):
            break
        d.scroll()
    d.wait_for("blocking issue\\(s\\) must be fixed", timeout=10)
    d.screenshot("approval-gate-blocked")
    publish = d.find("^Approve and publish$")
    assert publish is not None, "publish button missing"
    d.scroll_to_top()
    d.back()


@check("place search: misspelling and ambiguous hotel")
def t_search(d: Device) -> None:
    home(d)
    d.tap("^Search places$", scroll=False)
    d.wait_for("Place name to search")
    d.tap("Place name to search", scroll=False)
    d.type_text("Hover Dam")
    d.tap("^Search$", scroll=False)
    d.wait_for("Hoover Dam", timeout=30)
    d.wait_for("Name match: close|Name match: partial", timeout=10)
    d.screenshot("search-misspelling")
    d.tap("Place name to search", scroll=False)
    d.shell("input keyevent KEYCODE_MOVE_END")
    for _ in range(12):
        d.shell("input keyevent KEYCODE_DEL")
    d.type_text("Rodeway Inn")
    d.tap("^Search$", scroll=False)
    d.wait_for("Check: locality, street", timeout=30)
    d.screenshot("search-hotel-disambiguation")
    d.back()


@check("assist (API only; no mobile UI exists for it)")
def t_assist(d: Device) -> None:
    trips = api("GET", "/v1/trips")
    trip = trips[0]  # type: ignore[index]
    out = api("POST", f"/v1/trips/{trip['id']}/assist", {"text": "Hover Dam"})
    assert out["kind"] == "search" and out["auto_applied"] is False  # type: ignore[index]
    d.note(f"assist search -> {out['search']['suggestions'][0]['canonical_name']}")  # type: ignore[index]


@check("SOS visible and opens the dialer without calling")
def t_sos(d: Device) -> None:
    home(d)
    d.wait_for("Emergency help")
    d.tap("^Emergency help$", scroll=False)
    d.wait_for("Emergency assistance", timeout=20)
    d.wait_for("does not automatically contact 911")
    d.screenshot("sos")
    d.tap("Open 911 dialer", scroll=False)
    d.wait_for("Call emergency services\\?", timeout=10)
    d.screenshot("sos-confirm")
    d.tap("^Open dialer$", scroll=False)
    time.sleep(3)
    d.screenshot("dialer-prefilled-not-called")
    focus = d.shell("dumpsys window | grep -E 'mCurrentFocus'", check=False)
    d.note(f"focus after dialer: {focus.strip()}")
    assert "dialer" in focus.lower() or "911" in d.screen_text(), "dialer not shown"
    d.back()
    d.back()
    in_call = d.shell("dumpsys telecom | grep -c 'Call id'", check=False).strip()
    d.note(f"telecom call records: {in_call}")


@check("crafted deep link is refused")
def t_deeplink(d: Device) -> None:
    d.force_stop()
    d.launch(DEV_URL)
    d.wait_for("Your trips|Runtime version", timeout=120)
    d.dismiss_dev_menu()
    d.launch("tripcompanion://trip/..%2F..%2Fme%2Fdashboard")
    time.sleep(3)
    d.dismiss_dev_menu()
    d.wait_for("Link not recognised|Unmatched Route", timeout=30)
    d.screenshot("deeplink-refused")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--serial", default="emulator-5554")
    ap.add_argument("--out", default=".emulator-run/phase0")
    a = ap.parse_args()
    d = Device(a.serial, Path(a.out))
    # Clean slate for the dev test identity only (server-side delete of its own data), so every run imports.
    req = urllib.request.Request(API + "/v1/me", method="DELETE", headers={"X-Dev-User": USER})
    urllib.request.urlopen(req, timeout=30).close()
    d.logcat_start()
    for t in (t_dashboard, t_itinerary, t_history, t_draft, t_search, t_assist, t_sos, t_deeplink):
        try:
            t(d)
        except DriverError:
            pass
    d.logcat_save()
    d.save_log()
    report = "\n".join(f"{s:4}  {n}{('  -- ' + e) if e else ''}" for n, s, e in results)
    (d.out / "results.txt").write_text(report + "\n", encoding="utf-8")
    print(report)
    return 0 if all(s == "PASS" for _, s, _ in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
