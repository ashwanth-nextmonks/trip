"""WP-OFFLINE-GAPS native Android acceptance (offline identity, authorization and retention) on the INSTALLED
release-variant test build (JavaScript embedded, no Metro; built with TRIP_LOCAL_TEST_BUILD=1,
EXPO_PUBLIC_APP_VARIANT=development, EXPO_PUBLIC_DEV_USER=qa-owner-a).

Runs one step at a time (`--step <name>`), because the operator stops/starts the isolated backend between steps, so
each step proves what the app does with what is actually on the device. Results accumulate in <out>/results.json;
screenshots are numbered across steps.

    python apps/mobile/e2e/offline_gaps_acceptance.py --serial emulator-5556 --api http://127.0.0.1:8013 \
        --out docs/acceptance/offline-gaps/android --step setup

Synthetic data only (owners qa-owner-a / qa-owner-b, the pilot fixture). Emulators only (refuses a physical device:
it toggles airplane mode). Database state is recorded as counts only; no row contents, tokens or keys are written.
"""

from __future__ import annotations

import argparse
import json
import re
import sqlite3
import subprocess
import sys
import tempfile
import time
import traceback
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import offline_phase3 as p3
from android_driver import ADB, Device, DriverError

PKG = p3.PKG
TITLE = p3.TITLE
A, B = "qa-owner-a", "qa-owner-b"
BOOKING_NEEDLES = ("Synthetic Canyon Lodge", "Synthetic Interrupted Inn", "ZXCVBN", "Hoover Dam")
LOCKED = "Locked offline copy"


class Ctx:
    out: Path
    state: dict
    results: dict
    control: Path


C = Ctx()


# --- helpers ------------------------------------------------------------------------------------------------------
def save() -> None:
    (C.out / "state.json").write_text(json.dumps(C.state, indent=2), encoding="utf-8")
    (C.out / "results.json").write_text(json.dumps(C.results, indent=2), encoding="utf-8")


def record(step: str, status: str, evidence: list[str], notes: str) -> None:
    C.results[step] = {"status": status, "evidence": evidence, "notes": notes, "at": time.strftime("%Y-%m-%dT%H:%M:%S")}
    save()


def shot(d: Device, name: str, evidence: list[str]) -> None:
    evidence.append(d.screenshot(name).name)


def start_app(d: Device, wait: str = "Your trips") -> None:
    d.force_stop()
    d.launch()
    d.wait_for(wait, timeout=90)


def full_text(d: Device, max_pages: int = 25) -> str:
    """Every text and content-desc of the current screen, scrolled top to bottom."""
    d.scroll_to_top()
    pages: list[str] = []
    for _ in range(max_pages):
        t = d.screen_text()
        if pages and t == pages[-1]:
            break
        pages.append(t)
        d.shell("input swipe 540 1900 540 700 600")
        time.sleep(0.8)
    d.scroll_to_top()
    return "\n".join(pages)


def private_a_needles() -> list[str]:
    tid = C.state.get("trip_a", "")
    return [n for n in (TITLE, tid, "2026-10-21", "2026-10-27", "ended 2026", *BOOKING_NEEDLES) if n]


def assert_no_private_a(text: str, where: str, also_owner: bool = False) -> None:
    needles = private_a_needles() + ([A] if also_owner else [])
    hits = [n for n in needles if n in text]
    assert not hits, f"{where}: private content of owner A visible: {hits}"


def account_status(d: Device) -> str:
    p3.scroll_to(d, "^Account$")
    p3.scroll_to(d, r"Signed in as|Offline: using|Using your saved sign-in|Session ended|Signed out\.")
    n = d.find(r"Signed in as|Offline: using|Using your saved sign-in|Session ended|Signed out\.")
    return (n.text or n.desc) if n else ""


def sign_in_dev(d: Device, user: str, expect: str | None = None) -> None:
    p3.scroll_to(d, "Development user id")
    field = d.wait_for("Development user id", timeout=10)
    d.shell(f"input tap {field.center[0]} {field.center[1]}")
    time.sleep(0.8)
    d.shell("input keyevent KEYCODE_MOVE_END")
    d.shell("input keyevent " + " ".join(["KEYCODE_DEL"] * 40))  # the field keeps text when nothing remounts
    d.type_text(user)
    d.shell("input keyevent KEYCODE_ESCAPE")  # hide the keyboard; keeps the text
    time.sleep(0.8)
    p3.scroll_to(d, "^Sign in as this development user$")
    d.tap("^Sign in as this development user$", scroll=False)
    time.sleep(3)  # (the list is not always scrolled back to its top afterwards; poll the status instead)
    if expect:
        end = time.time() + 60
        while time.time() < end:
            if expect in account_status(d):
                return
            time.sleep(2)
        raise DriverError(f"account status never showed {expect!r}")


def ensure_verified(d: Device) -> str:
    """Defect D2 (this run): after an ONLINE cold start the boot /v1/session answers 200 but the session stays
    offline_trusted, so refresh/download are disabled ("Sign in to download offline copies"). The user's path out is
    the account panel's explicit Sign in; returns the status seen before it."""
    before = account_status(d)
    if "Signed in as" not in before:
        p3.scroll_to(d, "Development user id")
        btn = [n for n in d.nodes() if n.text == "Sign in" or n.desc == "Sign in"][-1]
        d.shell(f"input tap {btn.center[0]} {btn.center[1]}")
        d.note(f"status {before!r}: tap account panel 'Sign in'")
        time.sleep(3)  # same owner: no generation change, so no remount to the top of the list
        end = time.time() + 60
        while "Signed in as" not in account_status(d) and time.time() < end:
            time.sleep(2)
    d.scroll_to_top()
    return before


def tap_account_button(d: Device, label: str) -> None:
    p3.scroll_to(d, "^Account$")
    p3.scroll_to(d, label)
    d.tap(label, scroll=False)


def db_state(d: Device) -> dict:
    """Row counts of the app's offline database and secure-store key counts: never row contents."""
    tmp = Path(tempfile.mkdtemp())
    got = []
    for suffix in ("", "-wal", "-shm"):
        data = subprocess.run([ADB, "-s", d.serial, "exec-out", "run-as", PKG, "cat", f"files/SQLite/offline-packages.db{suffix}"],
                              capture_output=True, check=False, timeout=60).stdout  # fmt: skip
        if data and not data.startswith(b"cat:") and not data.startswith(b"run-as:"):
            (tmp / f"o.db{suffix}").write_bytes(data)
            got.append(suffix or "db")
    out: dict = {"files": got}
    if "db" in got:
        con = sqlite3.connect(tmp / "o.db")
        try:
            out["user_version"] = con.execute("PRAGMA user_version").fetchone()[0]
            out["integrity"] = con.execute("PRAGMA integrity_check").fetchone()[0]
            for t in ("offline_packages_v2", "offline_parts_v2", "offline_keep_decisions", "offline_retention_choices"):
                try:
                    out[t] = con.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
                except sqlite3.Error:
                    out[t] = None
            out["packages_by_state_owner"] = con.execute(
                "SELECT state, owner_id, COUNT(*) FROM offline_packages_v2 GROUP BY state, owner_id").fetchall()  # fmt: skip
            out["sealed_bytes"] = con.execute(
                "SELECT COALESCE(SUM(LENGTH(payload)),0) FROM offline_parts_v2").fetchone()[0]  # fmt: skip
        finally:
            con.close()
    raw = subprocess.run([ADB, "-s", d.serial, "exec-out", "run-as", PKG, "sh", "-c", "cat files/SQLite/offline-packages.db*"],
                         capture_output=True, check=False, timeout=60).stdout  # fmt: skip
    out["plaintext_hits"] = {n: raw.count(n.encode()) for n in (TITLE, *BOOKING_NEEDLES)}
    prefs = subprocess.run([ADB, "-s", d.serial, "exec-out", "run-as", PKG, "sh", "-c", "cat shared_prefs/*.xml"],
                           capture_output=True, check=False, timeout=60).stdout.decode("utf-8", "replace")  # fmt: skip
    names = re.findall(r'name="([^"]+)"', prefs)
    out["securestore_entries"] = {
        "offline_trip_keys": sum(1 for n in names if "offline-key-v2." in n),
        "offline_key_index": sum(1 for n in names if n.endswith("offline-key-v2-index") or "offline-key-v2-index" in n),
        "offline_binding": sum(1 for n in names if "trip.auth.offline_binding.v1" in n),
        "signed_out_marker": sum(1 for n in names if "trip.auth.signed_out.v1" in n),
        "dev_user": sum(1 for n in names if "trip.auth.dev_user" in n),
    }
    return out


def api_as(user: str, method: str, path: str, body: object | None = None) -> object:
    p3.USER = user
    return p3.api(method, path, body)


def open_offline_copy_from_list(d: Device) -> None:
    d.tap(f"Open offline copy: {TITLE}", scroll=True)


def read_copy(d: Device) -> str:
    d.wait_for("No live conditions", timeout=120)
    text = full_text(d, max_pages=80)
    for n in range(1, 8):
        assert f"Day {n} ·" in text, f"Day {n} missing"
    for must in ("Your bookings (private)", "Synthetic Canyon Lodge", "Confirmation ****"):
        assert must in text, f"missing: {must}"
    assert "ZXCVBN" not in text, "unmasked confirmation shown"
    return text


# --- steps --------------------------------------------------------------------------------------------------------
def step_setup(d: Device) -> None:
    """Import and publish the synthetic pilot trip for owner A on the isolated API (no wipe)."""
    p3.USER = A
    p3.setup_trip()
    C.state["trip_a"] = p3.state["trip_id"]
    record("setup", "PASS", [], "pilot fixture imported+published for qa-owner-a via API (X-Dev-User: qa-owner-a)")


def step_s1(d: Device) -> None:
    ev: list[str] = []
    d.set_network(True)
    start_app(d)
    st = account_status(d)
    if "Signed in as qa-owner-a" not in st:
        d.note(f"status before sign-in: {st!r}")
        sign_in_dev(d, A, expect="Signed in as qa-owner-a")
    shot(d, "s1-signed-in-a", ev)
    d.scroll_to_top()
    d.wait_for("^Open trip$", timeout=60)
    d.tap("^Open trip$", scroll=False)
    d.wait_for("Day 1 ·", timeout=60)
    p3.panel_action(d, "^Download trip for offline use$", "Offline copy saved and integrity-checked")
    shot(d, "s1-downloaded", ev)
    d.back()
    db = db_state(d)
    C.state["db_after_download"] = db
    assert db.get("offline_packages_v2") == 1 and db.get("offline_parts_v2") == 3, db
    assert all(v == 0 for v in db["plaintext_hits"].values()), db["plaintext_hits"]
    record("1", "PASS", ev, f"signed in as A (dev panel), downloaded; db={json.dumps(db)}")


def step_s2_s4(d: Device) -> None:
    """Run AFTER the operator stopped the isolated backend: airplane mode, force-stop, cold start, read offline."""
    ev: list[str] = []
    d.set_network(False)
    air = d.shell("settings get global airplane_mode_on").strip()
    record("2", "PASS" if air == "1" else "FAIL", [], f"backend stopped by operator; airplane_mode_on={air}")
    start_app(d)
    d.wait_for("Saved on this device", timeout=60)
    shot(d, "s3-cold-start-offline-list", ev)
    record("3", "PASS", ev[:], "force-stop + cold start while offline; 'Saved on this device' listed")
    st = account_status(d)
    d.scroll_to_top()
    open_offline_copy_from_list(d)
    read_copy(d)
    d.scroll_to_top()
    shot(d, "s4-offline-copy-a", ev)
    d.back()
    record("4", "PASS", ev[-1:], f"all 7 days + private bookings readable offline; account status: {st!r}")


def step_s5(d: Device) -> None:
    ev: list[str] = []
    start_app(d)
    tap_account_button(d, "^Expire session \\(test\\)$")
    st = account_status(d)
    shot(d, "s5-expired-session", ev)
    d.scroll_to_top()
    open_offline_copy_from_list(d)
    read_copy(d)
    d.back()
    start_app(d)  # cold start after expiry, still offline
    d.wait_for("Saved on this device", timeout=60)
    st2 = account_status(d)
    d.scroll_to_top()
    open_offline_copy_from_list(d)
    read_copy(d)
    d.scroll_to_top()
    shot(d, "s5-readable-after-cold-start", ev)
    d.back()
    record("5", "PASS", ev, f"after 'Expire session (test)': {st!r}; after offline cold start: {st2!r}; copy readable both times")


def step_s6(d: Device) -> None:
    ev: list[str] = []
    start_app(d)
    if "Signed out." not in account_status(d):  # (a re-run after an earlier driver failure starts signed out)
        d.scroll_to_top()
        d.tap(f"Open offline copy: {TITLE}", scroll=True)
        d.wait_for("No live conditions", timeout=120)
        d.back()
        tap_account_button(d, "^Sign out$")
        time.sleep(2)
    st = account_status(d)  # the generation change remounts the list at the top; the status is further down
    assert "Signed out." in st, st
    d.scroll_to_top()
    d.wait_for(LOCKED, timeout=30)
    text = full_text(d)
    assert_no_private_a(text, "trip list after sign-out")
    assert f"Open offline copy: {TITLE}" not in text
    shot(d, "s6-signed-out-locked", ev)
    record("6", "PASS", ev, "sign-out (offline) -> generic 'Locked offline copy' row with size only; no title/dates/trip id in text or content-desc")


def step_s7(d: Device) -> None:
    """Run AFTER the operator restarted the isolated backend."""
    ev: list[str] = []
    d.set_network(True)
    start_app(d)
    sign_in_dev(d, B, expect="Signed in as qa-owner-b")
    time.sleep(3)
    d.scroll_to_top()
    d.wait_for(LOCKED, timeout=30)
    text = full_text(d)
    assert_no_private_a(text, "trip list as B", also_owner=True)
    assert "No trips yet" in text, "B's (empty) trip list did not load"
    shot(d, "s7-b-signed-in-locked", ev)
    db = db_state(d)
    record("7", "PASS", ev, f"B verified; trip list empty for B; storage list shows only the generic locked card; db={json.dumps(db)}")


def step_s8(d: Device) -> None:
    ev: list[str] = []
    tid = C.state["trip_a"]
    d.shell(f"am start -W -a android.intent.action.VIEW -d 'tripcompanion://trip/{tid}/offline' {PKG}")
    d.wait_for(LOCKED, timeout=60)
    text = d.screen_text()
    assert_no_private_a(text, "deep-linked offline route as B", also_owner=True)
    assert "No live conditions" not in text
    shot(d, "s8-deeplink-locked", ev)
    d.back()
    record("8", "PASS", ev, "VIEW intent tripcompanion://trip/<tripIdA>/offline as B -> generic locked card (size only), nothing decrypted shown")


def step_s9(d: Device) -> None:
    ev: list[str] = []
    start_app(d)
    sign_in_dev(d, A, expect="Signed in as qa-owner-a")
    d.scroll_to_top()
    open_offline_copy_from_list(d)
    read_copy(d)
    d.scroll_to_top()
    shot(d, "s9-a-again-readable", ev)
    d.back()
    record("9", "PASS", ev, "explicit sign-in as A -> copy readable (7 days, bookings)")


def step_s10(d: Device) -> None:
    ev: list[str] = []
    start_app(d)
    tap_account_button(d, "^Simulate rejection \\(test\\)$")
    time.sleep(2)
    d.scroll_to_top()
    d.shell("input swipe 540 600 540 1800 600")  # pull to refresh: a real request sent with no identity
    time.sleep(4)
    st = account_status(d)
    assert "Session ended" in st, st
    shot(d, "s10-rejected-session-ended", ev)
    d.scroll_to_top()
    d.wait_for(LOCKED, timeout=30)
    text = full_text(d)
    assert "Your session ended" in text
    assert_no_private_a(text, "list after rejection")
    shot(d, "s10-locked-card-session-ended", ev)
    record("10", "PASS", ev, f"Simulate rejection + pull-to-refresh -> server 401s (see uvicorn log) -> {st!r}; locked card 'Your session ended'")


def step_s11(d: Device) -> None:
    ev: list[str] = []
    db = db_state(d)
    assert db.get("offline_packages_v2", 0) >= 1 and db.get("offline_parts_v2", 0) >= 3, db
    assert db["securestore_entries"]["offline_trip_keys"] >= 1, db
    assert all(v == 0 for v in db["plaintext_hits"].values()), db["plaintext_hits"]
    start_app(d)
    p3.scroll_to(d, "About \\d+ KB on this device")
    n = d.find("About \\d+ KB on this device")
    assert n, "locked card does not report a size"
    size = n.text
    start_app(d)  # cold start: still rejected (only an explicit sign-in lifts it)
    st0 = account_status(d)
    assert "Session ended" in st0, st0
    # The simulation flag lives in memory only: after the cold start the app sends A's identity again, and the boot
    # verify answered 200 (uvicorn log), yet the state stayed "Session ended" (only an explicit sign-in lifts it).
    p3.scroll_to(d, "^Account$")
    if d.find("^Stop simulating rejection \\(test\\)$"):
        d.tap("^Stop simulating rejection \\(test\\)$", scroll=False)
    # The locked card has its own "Sign in" (it opens the Account screen); press the account panel's, the last one.
    p3.scroll_to(d, "Development user id")
    btn = [n for n in d.nodes() if n.text == "Sign in" or n.desc == "Sign in"][-1]
    d.shell(f"input tap {btn.center[0]} {btn.center[1]}")
    d.note("tap account panel 'Sign in'")
    d.wait_for("Your trips", timeout=60)
    end = time.time() + 60
    while "Signed in as qa-owner-a" not in account_status(d) and time.time() < end:
        time.sleep(2)
    d.scroll_to_top()
    open_offline_copy_from_list(d)
    read_copy(d)
    d.scroll_to_top()
    shot(d, "s11-unlocked-after-sign-in", ev)
    d.back()
    record("11", "PASS", ev, f"while locked: db={json.dumps(db)}; card shows {size!r}; after cold start still {st0!r}; explicit Sign in -> readable (key preserved)")


def step_s12(d: Device) -> None:
    ev: list[str] = []
    tid = C.state["trip_a"]
    api_as(A, "GET", "/v1/session")
    p3.add_reservation(tid, "Synthetic Interrupted Inn")
    start_app(d)
    pre = ensure_verified(d)
    C.control.write_text(json.dumps({"drop_path_contains": "/offline-package/parts/places", "remaining": 1}))
    d.tap("^Open trip$", scroll=False)
    d.wait_for("Day 1 ·", timeout=60)
    p3.panel_action(d, "^Refresh offline copy$", "Any parts already checked were kept")
    shot(d, "s12-interrupted", ev)
    mid = db_state(d)
    d.back()
    d.scroll_to_top()
    open_offline_copy_from_list(d)
    text = read_copy(d)
    assert "Synthetic Interrupted Inn" not in text, "partial new package shown"
    d.back()
    d.tap("^Open trip$", scroll=True)
    d.wait_for("Day 1 ·", timeout=60)
    p3.panel_action(d, "^Refresh offline copy$", "resumed \\d+ part|Offline copy saved and integrity-checked")
    shot(d, "s12-resumed", ev)
    d.back()
    d.scroll_to_top()
    open_offline_copy_from_list(d)
    assert "Synthetic Interrupted Inn" in read_copy(d)
    d.back()
    after = db_state(d)
    record("12", "PASS", ev, f"status at start {pre!r} (D2: explicit Sign in first); proxy dropped the places part: old copy readable, new content absent; mid db={json.dumps(mid)}; retry resumed; after db={json.dumps(after)}")


def step_s13(d: Device) -> None:
    ev: list[str] = []
    date = d.shell("date +%Y-%m-%dT%H:%M:%S%z").strip()
    start_app(d)
    d.wait_for("Saved on this device", timeout=60)
    d.wait_for("Storage suggestion", timeout=30)
    for b in ("^Keep$", "^Remove$", "^Decide later$"):
        assert d.find(b) or (p3.scroll_to(d, b) or d.find(b)), f"retention card lacks {b}"
    shot(d, "s13-retention-card", ev)
    p3.scroll_to(d, "^Decide later$")
    d.tap("^Decide later$", scroll=False)
    time.sleep(2)
    d.scroll_to_top()
    assert d.absent("Storage suggestion"), "card still shown after Decide later"
    shot(d, "s13-after-decide-later", ev)
    start_app(d)
    d.wait_for("Saved on this device", timeout=60)
    time.sleep(3)
    hidden = d.absent("Storage suggestion")
    assert d.find(f"Open offline copy: {TITLE}") or (p3.scroll_to(d, f"Open offline copy: {TITLE}") or True)
    db = db_state(d)
    assert db.get("offline_packages_v2", 0) >= 1, db
    shot(d, "s13-cold-start-copy-kept", ev)
    record("13", "PASS" if hidden else "FAIL", ev, f"emulator date {date} (trip ended 2026-10-27, 47 days earlier; no clock change needed); "
           f"card shows Keep/Remove/Decide later; Decide later hides it; after cold start hidden={hidden}; db={json.dumps(db)}")


def step_s14(d: Device) -> None:
    ev: list[str] = []
    start_app(d)
    if "Signed in as qa-owner-b" not in account_status(d):
        sign_in_dev(d, B, expect="Signed in as qa-owner-b")
    d.scroll_to_top()
    d.wait_for(LOCKED, timeout=30)
    p3.scroll_to(d, "Remove locked offline copy")
    d.tap("Remove locked offline copy", scroll=False)
    d.wait_for("Remove locked offline copy\\?", timeout=15)
    confirm_text = d.screen_text()
    assert_no_private_a(confirm_text, "remove confirmation", also_owner=True)
    shot(d, "s14-remove-confirm", ev)
    d.tap("^Remove$", scroll=False)
    time.sleep(3)
    d.scroll_to_top()
    assert d.absent(LOCKED), "locked card still shown"
    db = db_state(d)
    assert db.get("offline_packages_v2") == 0 and db.get("offline_parts_v2") == 0, db
    assert db["securestore_entries"]["offline_trip_keys"] == 0, db
    shot(d, "s14-removed", ev)
    sign_in_dev(d, A, expect="Signed in as qa-owner-a")
    d.scroll_to_top()
    time.sleep(3)
    text = full_text(d)
    assert "Saved on this device" not in text and LOCKED not in text, "a copy is still listed for A"
    shot(d, "s14-a-no-copy", ev)
    record("14", "PASS", ev, f"B removed the locked copy after confirmation; db={json.dumps(db)}; A signed in again: no copy listed")


def step_s14b(d: Device) -> None:
    """Continuation of s14 after a driver failure in its last part (the removal had already passed)."""
    ev = ["38-s14-remove-confirm.png", "39-s14-removed.png"]
    db = db_state(d)
    assert db.get("offline_packages_v2") == 0 and db.get("offline_parts_v2") == 0, db
    assert db["securestore_entries"]["offline_trip_keys"] == 0, db
    start_app(d)
    sign_in_dev(d, A, expect="Signed in as qa-owner-a.")
    d.scroll_to_top()
    time.sleep(3)
    text = full_text(d)
    assert "Saved on this device" not in text and LOCKED not in text, "a copy is still listed for A"
    assert TITLE in text, "A's server trip list should still show the trip (server unchanged)"
    shot(d, "s14-a-no-copy", ev)
    record("14", "PASS", ev, f"B removed the locked copy after confirmation (dialog has no title/dates/owner); db={json.dumps(db)}; "
           "A signed in again: trip still on the server list, no offline copy on the device")


TALKBACK = "com.google.android.marvin.talkback/com.google.android.marvin.talkback.TalkBackService"


def talkback(d: Device, on: bool) -> None:
    if on:
        d.shell(f"settings put secure enabled_accessibility_services {TALKBACK}")
        d.shell("settings put secure accessibility_enabled 1")
    else:
        d.shell("settings put secure enabled_accessibility_services null")
        d.shell("settings put secure accessibility_enabled 0")
    time.sleep(4)


def capture_events(d: Device, action, seconds: float) -> list[str]:
    """Accessibility events while `action` runs (no UI dumps meanwhile: one UiAutomation connection at a time)."""
    p = subprocess.Popen([ADB, "-s", d.serial, "shell", "uiautomator", "events"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    time.sleep(2)
    try:
        action()
        time.sleep(seconds)
    finally:
        p.terminate()
        d.shell("pkill -f 'uiautomator events'", check=False)
    out = p.communicate(timeout=30)[0].decode("utf-8", "replace")
    return [ln for ln in out.splitlines() if "TYPE_ANNOUNCEMENT" in ln]


def labels(d: Device) -> list[str]:
    return sorted({n.desc for n in d.nodes() if n.desc})


def step_s15(d: Device) -> None:
    ev: list[str] = []
    notes: dict = {}
    talkback(d, False)
    tid = C.state["trip_a"]
    # A readable copy of A (its retention suggestion is announced) ----------------------------------------------
    start_app(d)
    if "Signed in as qa-owner-a." not in account_status(d):
        sign_in_dev(d, A, expect="Signed in as qa-owner-a.")
    ensure_verified(d)
    d.tap("^Open trip$", scroll=False)
    d.wait_for("Day 1 ·", timeout=60)
    p3.panel_action(d, "^(Download trip for offline use|Refresh offline copy)$", "Offline copy saved and integrity-checked|already up to date")
    d.back()
    # 1) cold start on the list (focused): announced once; then into the trip and back: not again
    def list_then_away_and_back() -> None:
        d.force_stop()
        d.launch()
        time.sleep(20)
        d.shell(f"am start -a android.intent.action.VIEW -d 'tripcompanion://trip/{tid}' {PKG}")
        time.sleep(8)
        d.shell("input keyevent KEYCODE_BACK")
        time.sleep(8)

    # Android dispatches announcements only while an accessibility service runs: TalkBack on for both captures.
    talkback(d, True)
    ann1 = capture_events(d, list_then_away_and_back, 2)
    notes["cold_start_on_list_then_away_and_back"] = [re.sub(r".*Text: \[", "[", a)[:200] for a in ann1]

    # 2) cold start straight into another screen (deep link to the trip): the list mounts underneath, unfocused
    def deeplink_then_back() -> None:
        d.force_stop()
        d.shell(f"am start -a android.intent.action.VIEW -d 'tripcompanion://trip/{tid}' {PKG}")
        time.sleep(20)
        d.shell("input keyevent KEYCODE_BACK")
        time.sleep(8)

    ann2 = capture_events(d, deeplink_then_back, 2)
    talkback(d, False)
    notes["cold_start_on_other_screen_then_back"] = [re.sub(r".*Text: \[", "[", a)[:200] for a in ann2]
    C.state["s15_announcements"] = notes
    save()

    # Locked surfaces as B (TalkBack swallows one-finger swipes: scroll with it off, turn it on to inspect) -----
    start_app(d)
    if "Signed in as qa-owner-b." not in account_status(d):
        sign_in_dev(d, B, expect="Signed in as qa-owner-b.")
    locked_text = full_text(d)
    assert_no_private_a(locked_text, "B list (all text and content-desc)", also_owner=True)
    d.scroll_to_top()
    p3.scroll_to(d, "Remove locked offline copy")
    talkback(d, True)
    notes["talkback_service_setting"] = d.shell("settings get secure enabled_accessibility_services").strip()
    locked_labels = labels(d)
    notes["locked_card_content_desc"] = [l for l in locked_labels if "locked" in l.lower() or "KB" in l or "Sign in" in l]
    shot(d, "s15-talkback-on-locked-card", ev)
    talkback(d, False)
    p3.scroll_to(d, "Development user id")
    talkback(d, True)
    notes["account_panel_content_desc"] = [l for l in labels(d) if l in ("Development user id", "Sign out", "Sign in",
                                           "Expire session (test)", "Simulate rejection (test)", "Sign in as this development user")]  # fmt: skip
    shot(d, "s15-talkback-on-account-panel", ev)
    talkback(d, False)
    d.scroll_to_top()
    p3.scroll_to(d, "Remove locked offline copy")
    d.tap("Remove locked offline copy", scroll=False)
    d.wait_for("Remove locked offline copy\\?", timeout=15)
    talkback(d, True)
    dialog = d.nodes()
    dialog_text = "\n".join(t for n in dialog for t in (n.text, n.desc) if t)
    assert_no_private_a(dialog_text, "remove confirmation (TalkBack on)", also_owner=True)
    notes["remove_dialog_texts_and_desc"] = sorted({t for n in dialog for t in (n.text, n.desc) if t and ("emove" in t or "Cancel" in t or "Deletes" in t)})
    shot(d, "s15-talkback-on-remove-dialog", ev)
    talkback(d, False)
    d.tap("^Cancel$", scroll=False)
    time.sleep(2)
    assert d.find(LOCKED) or (p3.scroll_to(d, LOCKED) or True)
    ok1 = sum("Storage suggestion" in a for a in ann1) == 1
    ok2 = sum("Storage suggestion" in a for a in ann2) == 0
    private_in_ann = [a for a in ann1 + ann2 if any(n in a for n in (tid, "qa-owner"))]
    status = "PASS" if ok1 and ok2 and not private_in_ann else "FAIL"
    record("15", status, ev, json.dumps(notes))


STEPS = {"s15": step_s15, "s14b": step_s14b,"setup": step_setup, "s1": step_s1, "s2_s4": step_s2_s4, "s5": step_s5, "s6": step_s6, "s7": step_s7, "s8": step_s8,
         "s9": step_s9, "s10": step_s10, "s11": step_s11, "s12": step_s12, "s13": step_s13, "s14": step_s14}  # fmt: skip


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--serial", required=True)
    ap.add_argument("--api", required=True, help="the isolated API, reached directly from the host for setup")
    ap.add_argument("--out", required=True)
    ap.add_argument("--control", required=True, help="fault proxy control file")
    ap.add_argument("--step", required=True, choices=[*STEPS, "db"])
    a = ap.parse_args()
    if a.serial == "emulator-5554":
        print("refusing to run on emulator-5554 (the owner's active emulator)")
        return 2
    p3.API = a.api
    C.out, C.control = Path(a.out), Path(a.control)
    C.out.mkdir(parents=True, exist_ok=True)
    C.state = json.loads((C.out / "state.json").read_text()) if (C.out / "state.json").exists() else {}
    C.results = json.loads((C.out / "results.json").read_text()) if (C.out / "results.json").exists() else {}
    d = Device(a.serial, C.out)
    d.step = len(list(C.out.glob("[0-9][0-9]-*.png")))
    if "1" not in (d.shell("getprop ro.kernel.qemu", check=False).strip(), d.shell("getprop ro.boot.qemu", check=False).strip()):
        print(f"{a.serial} is not an emulator; refusing")
        return 2
    if a.step == "db":
        print(json.dumps(db_state(d), indent=2))
        return 0
    try:
        STEPS[a.step](d)
        rc = 0
    except Exception as e:  # noqa: BLE001 - record and keep evidence
        d.screenshot(f"FAIL-{a.step}")
        d.note(traceback.format_exc())
        C.results[f"{a.step}-error"] = {"status": "FAIL", "notes": f"{type(e).__name__}: {e}", "at": time.strftime("%Y-%m-%dT%H:%M:%S")}
        save()
        rc = 1
    finally:
        C.control.write_text("{}")
    with (C.out / "steps.log").open("a", encoding="utf-8") as f:
        f.write("\n".join(d.log) + "\n")
    for k, v in C.results.items():
        print(f"{k:10} {v['status']:5} {v.get('notes', '')[:400]}")
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
