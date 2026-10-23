"""Offline acceptance on the INSTALLED release-variant test build (JavaScript embedded: no Metro, no dev client).

Written after the 2026-10-22 failure ("cannot start a transaction within a transaction" when opening the offline
copy with the backend stopped). Runs in phases because the operator stops the backend between them, so each phase
proves what the app does with what is actually on the device:

    online     backend + fault proxy up: import/open the pilot trip, download or refresh the offline copy
    launch     backend up: start the app and let the trip list load (as the user did before the backend stopped)
    exact      run AFTER the operator stops backend and proxy, WITHOUT restarting the app: the exact failing journey
               Trips -> Open trip -> Open offline copy, with rapid repeat taps; --expect none|ok
    offline    backend, proxy and Metro DOWN, airplane mode, force-stop, reopen; all 7 days, places, bookings,
               and repeated open/close cycles
    interrupt  backend + proxy up: a refresh whose places part is dropped mid-download (the working copy stays)
    resume     backend + proxy up: the interrupted refresh resumes and activates

    python apps/mobile/e2e/offline_acceptance.py --phase offline --serial emulator-5554 --out .emulator-run/acc/x

Never deletes the app's data, never clears storage, never reinstalls; emulators only (it toggles airplane mode).
Records database state as counts and hashes only: no booking text is written to the reports.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from android_driver import ADB, Device, DriverError  # noqa: E402
import offline_phase3 as p3  # noqa: E402

PKG = p3.PKG
TITLE = p3.TITLE
EXPECT: dict = {"reservation": "", "forbid": []}
results: list[tuple[str, str, str]] = []
check = p3.check
p3.results = results  # one results list for both modules' checks


def start_release_app(d: Device) -> None:
    d.force_stop()
    d.launch()  # launcher intent: the release build runs its embedded bundle
    d.wait_for("Your trips", timeout=90)


def db_state(d: Device) -> dict[str, object]:
    """Counts, states and sizes of the app's offline database (never row contents)."""
    tmp = Path(tempfile.mkdtemp())
    files: dict[str, int] = {}
    for suffix in ("", "-wal", "-shm"):
        data = subprocess.run([ADB, "-s", d.serial, "exec-out", "run-as", PKG, "cat", f"files/SQLite/offline-packages.db{suffix}"],
                              capture_output=True, check=False, timeout=60).stdout  # fmt: skip
        if data and not data.startswith(b"cat:") and not data.startswith(b"run-as:"):
            (tmp / f"o.db{suffix}").write_bytes(data)
            files[f"offline-packages.db{suffix}"] = len(data)
    out: dict[str, object] = {"files": files}
    if "offline-packages.db" in files:
        con = sqlite3.connect(tmp / "o.db")
        try:
            out["integrity"] = con.execute("PRAGMA integrity_check").fetchone()[0]
            out["packages"] = con.execute("SELECT state, COUNT(*) FROM offline_packages_v2 GROUP BY state").fetchall()
            out["parts_per_package"] = sorted(c for (c,) in con.execute(
                "SELECT COUNT(*) FROM offline_parts_v2 GROUP BY package_id").fetchall())  # fmt: skip
            out["active_package_ids_sha256"] = [hashlib.sha256(p.encode()).hexdigest()[:12] for (p,) in con.execute(
                "SELECT package_id FROM offline_packages_v2 WHERE state='active' ORDER BY package_id").fetchall()]  # fmt: skip
        finally:
            con.close()
    keys = d.shell(f"run-as {PKG} sh -c 'ls shared_prefs 2>/dev/null'", check=False).split()
    out["secure_store_prefs_files"] = sorted(keys)
    return out


def app_version(d: Device) -> dict[str, str]:
    dump = d.shell(f"dumpsys package {PKG}", check=False)
    pick = lambda k: next((ln.split("=", 1)[1].strip() for ln in dump.splitlines() if ln.strip().startswith(k + "=")), "")  # noqa: E731
    return {k: pick(k) for k in ("versionName", "versionCode", "firstInstallTime", "lastUpdateTime")} | {"debuggable": str("DEBUGGABLE" in dump)}


def offline_errors(d: Device) -> str:
    text = d.screen_text()
    for bad in ("could not be opened", "transaction", "cannot rollback", "integrity check"):
        if bad.lower() in text.lower():
            return bad
    return ""


def read_all(d: Device) -> str:
    """All text of the offline screen, top to bottom. Each UI dump of this long screen takes ~30-45 s on the emulator,
    so pages are advanced by large, slow (non-fling) swipes that still overlap, to keep the number of dumps down."""
    d.scroll_to_top()
    seen: list[str] = []
    for _ in range(80):
        seen.append(d.screen_text())
        if "Maps: No licensed offline map provider" in seen[-1]:
            return "\n".join(seen)
        d.shell("input swipe 540 2050 540 450 1200")
        time.sleep(0.8)
    raise DriverError("did not reach the end of the offline copy")


def read_offline_copy(d: Device) -> None:
    d.wait_for("No live conditions", timeout=180)
    bad = offline_errors(d)
    assert not bad, f"offline screen shows an error: {bad!r}"
    text = read_all(d)
    for forbidden in EXPECT.get("forbid", []):
        assert forbidden not in text, f"must not be in this copy: {forbidden}"
    for n in range(1, 8):
        assert f"Day {n} ·" in text, f"Day {n} missing"
    musts = ["Your bookings (private)", "Saved places", "Travel time between stops: Unknown", "🔒"]
    if EXPECT["reservation"]:  # a trip with a private reservation also shows it, with its number masked
        musts += [EXPECT["reservation"], "Confirmation ****"]
    musts += EXPECT.get("texts", [])
    for must in musts:
        assert must in text, f"missing: {must}"
    d.note(f"offline copy shows {text.count('🔒')} fixed-time booking lines (counted across scroll pages)")
    assert "ZXCVBN" not in text, "unmasked confirmation number shown"


# --- phases ---------------------------------------------------------------------------------------------------------
def phase_online(d: Device) -> None:
    @check("1-3 backend up: open the pilot trip and download/refresh its offline copy")
    def t(d: Device) -> None:
        trips = p3.api("GET", "/v1/trips")
        items = trips if isinstance(trips, list) else trips.get("items", [])  # type: ignore[union-attr]
        if not any(t.get("title") == TITLE for t in items):
            setup_trip_without_wipe()
        start_release_app(d)
        d.wait_for("^Open trip$", timeout=60)
        d.tap("^Open trip$", scroll=False)
        d.wait_for("Day 1 ·", timeout=30)
        label = "^Refresh offline copy$" if d.find("Refresh offline copy") or _has_copy(d) else "^Download trip for offline use$"
        p3.panel_action(d, label, "Offline copy saved and integrity-checked|already up to date")
        d.screenshot("online-copy-saved")

    t(d)


def setup_trip_without_wipe() -> None:
    """p3.setup_trip (publish, linked place, private reservation) minus its DELETE /v1/me: never wipes the account."""
    real = p3.api

    def api(method: str, path: str, body: object | None = None) -> object:
        return None if (method, path) == ("DELETE", "/v1/me") else real(method, path, body)

    p3.api = api
    try:
        p3.setup_trip()
    finally:
        p3.api = real


def _has_copy(d: Device) -> bool:
    p3.scroll_to(d, "^Offline copy$")
    return bool(d.find("Refresh offline copy"))


def phase_offline(d: Device, cycles: int) -> None:
    @check("4-6 backend+Metro down, airplane mode, force-stop and reopen")
    def t_reopen(d: Device) -> None:
        d.set_network(False)
        start_release_app(d)
        d.wait_for("Saved on this device", timeout=60)
        d.screenshot("offline-trips-list")

    @check("8-9 navigate all 7 days, read places and bookings offline")
    def t_read(d: Device) -> None:
        start_release_app(d)
        d.tap(f"Open offline copy: {TITLE}", scroll=True)
        read_offline_copy(d)
        d.screenshot("offline-bottom-bookings")
        d.scroll_to_top()
        d.screenshot("offline-top")

    @check(f"10 open and close the offline copy {cycles} times (force-stop and relaunch every 3rd)")
    def t_cycles(d: Device) -> None:
        start_release_app(d)
        for i in range(cycles):
            if i and i % 3 == 0:
                start_release_app(d)
            d.scroll_to_top()
            d.tap(f"Open offline copy: {TITLE}", scroll=True)
            d.wait_for("Saved on this device · last confirmed", timeout=180)
            assert not offline_errors(d), f"cycle {i + 1}: error shown"
            d.note(f"cycle {i + 1}: opened")
            d.back()
            d.wait_for("Your trips", timeout=20)
        d.screenshot("cycles-done")

    for t in (t_reopen, t_read, t_cycles):
        if not t(d) and t is t_reopen:
            break


def phase_launch(d: Device) -> None:
    @check("launch with the backend up; the trip list loads")
    def t(d: Device) -> None:
        d.set_network(True)
        start_release_app(d)
        d.wait_for("^Open trip$", timeout=60)
        d.screenshot("launched-online")

    t(d)


def phase_exact(d: Device, expect: str) -> None:
    ok_text = "No live conditions" if expect == "ok" else "No offline copy of this trip is saved on this device"

    @check(f"7 EXACT failing journey, backend stopped, app not restarted: Open trip -> Open offline copy x3 ({expect})")
    def t(d: Device) -> None:
        assert d.find("Your trips"), "start from the trip list"
        n = d.find("^Open trip$")
        assert n, "trip list was not loaded while the backend was up"
        d.shell(f"input tap {n.center[0]} {n.center[1]}")
        d.shell(f"input tap {n.center[0]} {n.center[1]}")  # two stacked overviews read the device store at once
        t0 = time.time()
        # The API client has no request timeout: where the network drops (rather than refuses) connections to a
        # stopped server, the trip screen waits for the OS TCP timeout before offering the offline copy.
        btn = d.wait_for("^Open offline copy$", timeout=300)
        d.note(f"'Open offline copy' offered {time.time() - t0:.0f}s after opening the trip")
        d.screenshot("overview-backend-stopped")
        for _ in range(3):  # what a user does when nothing seems to happen
            d.shell(f"input tap {btn.center[0]} {btn.center[1]}")
        d.wait_for(ok_text, timeout=180)
        d.screenshot("exact-journey-result")
        bad = offline_errors(d)
        assert not bad, f"offline screen shows an error: {bad!r}"
        if expect == "ok":  # the copy itself, not an error or the empty state (the full read is in --phase offline)
            assert d.find("Saved on this device · last confirmed") and d.find("^Day 1 ·"), "offline copy not shown"
        for i in range(6):  # walk back through every stacked screen: none may show an error
            d.back()
            bad = offline_errors(d)
            if bad:
                d.screenshot(f"stacked-{i + 1}-error")
            assert not bad, f"stacked screen {i + 1} shows an error: {bad!r}"
            if d.find("Your trips"):
                break
        d.screenshot("back-at-trips")

    t(d)


def phase_interrupt(d: Device, control: str) -> None:
    @check("11a interrupted refresh keeps the working copy")
    def t(d: Device) -> None:
        tid = next(t["id"] for t in _trips() if t.get("title") == TITLE)
        p3.add_reservation(tid, "Synthetic Interrupted Inn")
        Path(control).write_text(json.dumps({"drop_path_contains": "/offline-package/parts/places", "remaining": 1}))
        d.set_network(True)
        start_release_app(d)
        d.tap("^Open trip$", scroll=False)
        d.wait_for("Day 1 ·", timeout=30)
        p3.panel_action(d, "^Refresh offline copy$", "Any parts already checked were kept")
        d.screenshot("interrupted")

    t(d)


def phase_resume(d: Device) -> None:
    @check("11c resumed refresh activates the new copy")
    def t(d: Device) -> None:
        d.set_network(True)
        start_release_app(d)
        d.tap("^Open trip$", scroll=False)
        d.wait_for("Day 1 ·", timeout=30)
        p3.panel_action(d, "^Refresh offline copy$", "resumed 1 part|Offline copy saved and integrity-checked")
        d.screenshot("resumed")

    t(d)


def _trips() -> list[dict]:
    r = p3.api("GET", "/v1/trips")
    return r if isinstance(r, list) else r.get("items", [])  # type: ignore[union-attr,return-value]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--phase", required=True, choices=["online", "launch", "exact", "offline", "interrupt", "resume", "state"])
    ap.add_argument("--expect", choices=["none", "ok"], default="ok")
    ap.add_argument("--forbid", action="append", default=[], help="text that must NOT be in the offline copy")
    ap.add_argument("--expect-text", action="append", default=[], help="text that MUST be in the offline copy")
    ap.add_argument("--serial", default="emulator-5554")
    ap.add_argument("--out", required=True)
    ap.add_argument("--control", default=".emulator-run/proxy-control.json")
    ap.add_argument("--cycles", type=int, default=10)
    ap.add_argument("--expect-reservation", default=EXPECT["reservation"])
    a = ap.parse_args()
    d = Device(a.serial, Path(a.out))
    if "1" not in (d.shell("getprop ro.kernel.qemu", check=False).strip(), d.shell("getprop ro.boot.qemu", check=False).strip()):
        print(f"{a.serial} is not an emulator; refusing to toggle airplane mode")
        return 2
    EXPECT["reservation"] = a.expect_reservation
    EXPECT["forbid"] = a.forbid
    EXPECT["texts"] = a.expect_text
    before = {"app": app_version(d), "db": db_state(d)}
    (d.out / "state-before.json").write_text(json.dumps(before, indent=2), encoding="utf-8")
    d.note(f"before: {json.dumps(before)}")
    if a.phase == "state":
        return 0
    d.logcat_start()
    try:
        if a.phase == "online":
            phase_online(d)
        elif a.phase == "launch":
            phase_launch(d)
        elif a.phase == "exact":
            phase_exact(d, a.expect)
        elif a.phase == "offline":
            phase_offline(d, a.cycles)
        elif a.phase == "interrupt":
            phase_interrupt(d, a.control)
        else:
            phase_resume(d)
    except DriverError:
        pass
    finally:
        Path(a.control).write_text("{}")
    after = {"app": app_version(d), "db": db_state(d)}
    (d.out / "state-after.json").write_text(json.dumps(after, indent=2), encoding="utf-8")
    d.note(f"after: {json.dumps(after)}")
    d.logcat_save()
    d.save_log()
    report = "\n".join(f"{s:4}  {n}{('  -- ' + e) if e else ''}" for n, s, e in results)
    (d.out / "results.txt").write_text(report + "\n", encoding="utf-8")
    print(report)
    return 0 if results and all(s == "PASS" for _, s, _ in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
