"""Phase 3 emulator test of the offline trip package against the real API (no mocks).

Topology (all loopback; start the API with `--host 127.0.0.1`, never 0.0.0.0, because it uses development header
auth): API on 127.0.0.1:8002, fault_proxy.py on 127.0.0.1:8000 (the app's 10.0.2.2:8000),
Metro on localhost:8081 via `adb reverse` (adb's own channel, so JavaScript still loads in airplane mode while the
API is unreachable, as on a real phone with no signal).

    python apps/mobile/e2e/offline_phase3.py --serial emulator-5554 --out .emulator-run/phase3 \
        --control .emulator-run/proxy-control.json

Emulators only: refuses to run against a physical device (it toggles airplane mode and fills storage). Never places
a call. Storage is filled only temporarily and leftovers are removed at start and end.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import traceback
import urllib.error
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parents[2] / "services" / "api"))
from android_driver import Device, DriverError
from app.engine.validators import ACK_RESOLUTIONS

DEV_URL = "exp+ai-trip-companion://expo-development-client/?url=http%3A%2F%2Flocalhost%3A8081"
API = "http://127.0.0.1:8002"
USER = "dev-traveler"
TITLE = "vegas-pilot-2026"
DB_GLOB = "files/SQLite/offline-packages.db*"
PKG = "com.example.aitripcompanion"
results: list[tuple[str, str, str]] = []
state: dict[str, str] = {}


def api(method: str, path: str, body: object | None = None) -> object:
    req = urllib.request.Request(API + path, method=method, data=None if body is None else json.dumps(body).encode(),
                                 headers={"X-Dev-User": USER, "Content-Type": "application/json",
                                          "Idempotency-Key": f"p3-{time.time_ns()}"})  # fmt: skip
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            raw = r.read()
            return json.loads(raw) if raw else None
    except urllib.error.HTTPError as e:
        raise AssertionError(f"{method} {path} -> {e.code}: {e.read()[:300]!r}") from e


def setup_trip() -> None:
    """Published pilot trip with Hoover Dam linked to the catalog, all clocks confirmed, plus a private reservation."""
    api("DELETE", "/v1/me")
    trip = api("POST", "/v1/trips/import-pilot-fixture")
    tid = trip["id"]  # type: ignore[index]
    draft = api("POST", f"/v1/trips/{tid}/versions", {"base_version_id": trip["imported_version_id"]})  # type: ignore[index]
    vid = draft["id"]  # type: ignore[index]
    hoover = api("GET", "/v1/places/search?q=Hoover%20Dam")["suggestions"][0]["place_id"]  # type: ignore[index]
    v = api("GET", f"/v1/trips/{tid}/versions/{vid}")
    key = next(s["stop_key"] for d in v["content"]["days"] for s in d["stops"] if s["place_name"] == "Hoover Dam")  # type: ignore[index]
    api("POST", f"/v1/trips/{tid}/versions/{vid}/ops",
        {"ops": [{"op": "resolve_place", "stop_key": key, "place_id": hoover}], "expected_revision": v["revision"]})  # type: ignore[index]  # fmt: skip
    for b in api("GET", f"/v1/trips/{tid}/bookings"):  # type: ignore[union-attr]
        zone = "America/Phoenix" if b["kind"] == "tour" else "America/Los_Angeles"
        api("POST", f"/v1/trips/{tid}/bookings/{b['id']}/timezone",
            {"iana_zone": zone, "expected_revision": b["revision"], "confirm": True})  # fmt: skip
    for _ in range(2):
        report = api("GET", f"/v1/trips/{tid}/versions/{vid}/validation")
        by_code: dict[str, list[str]] = {}
        for i in report["issues"]:  # type: ignore[index]
            if i["ackable"] and not i["acknowledged"]:
                by_code.setdefault(i["code"], []).append(i["fingerprint"])
        for code, fps in by_code.items():
            api("POST", f"/v1/trips/{tid}/versions/{vid}/acknowledgements",
                {"fingerprints": fps, "resolution": min(ACK_RESOLUTIONS[code])})  # fmt: skip
    v = api("GET", f"/v1/trips/{tid}/versions/{vid}")
    api("POST", f"/v1/trips/{tid}/versions/{vid}/publish",
        {"approve": True, "expected_revision": v["revision"], "content_sha256": v["content_sha256"]})  # type: ignore[index]  # fmt: skip
    add_reservation(tid, "Synthetic Canyon Lodge", "ZXCVBN98761234")
    state["trip_id"] = tid


def add_reservation(tid: str, name: str, conf: str | None = None) -> None:
    body = {"property_name": name, "locality": "Kanab", "region_code": "UT", "check_in_date": "2026-10-24",
            "check_out_date": "2026-10-25"}  # fmt: skip
    if conf:
        body["confirmation_number"] = conf
    api("POST", f"/v1/trips/{tid}/reservations", body)


def check(name: str):
    def deco(fn):
        def run(d: Device) -> bool:
            d.note(f"== {name}")
            try:
                fn(d)
                results.append((name, "PASS", ""))
                return True
            except Exception as e:  # noqa: BLE001 - record, screenshot and continue
                d.screenshot(f"FAIL-{name.replace(' ', '_')[:30]}")
                results.append((name, "FAIL", f"{type(e).__name__}: {e}"))
                d.note(traceback.format_exc())
                return False

        return run

    return deco


def start_app(d: Device) -> None:
    d.force_stop()
    d.launch(DEV_URL)
    d.wait_for("Your trips|Runtime version", timeout=120)
    d.dismiss_dev_menu()
    d.wait_for("Your trips", timeout=60)


def open_trip_online(d: Device) -> None:
    start_app(d)
    d.wait_for("^Open trip$", timeout=60)
    for attempt in range(3):  # a tap during a re-render (list reconciliation) can be lost; retry, never skip
        d.tap("^Open trip$", scroll=False)
        try:
            d.wait_for("Day 1 ·", timeout=15)
            return
        except DriverError:
            d.note(f"trip did not open after tap {attempt + 1}; retrying")
    d.wait_for("Day 1 ·", timeout=30)


def scroll_to(d: Device, pattern: str, max_swipes: int = 30) -> None:
    for _ in range(max_swipes):
        if d.find(pattern):
            return
        d.scroll()
    d.wait_for(pattern, timeout=3)


def panel_action(d: Device, label: str, expect: str, timeout: float = 90) -> None:
    scroll_to(d, "^Offline copy$")
    scroll_to(d, label)
    d.tap(label, scroll=False)
    # The panel renders its progress/result text just above its buttons: wait in place, then look upwards.
    end = time.time() + timeout
    while time.time() < end:
        if d.find(expect):
            return
        if d.find("Downloading part|Checking this device"):
            time.sleep(1)
            continue
        d.scroll(down=False)
    d.wait_for(expect, timeout=3)


def open_offline_copy(d: Device) -> None:
    d.scroll_to_top()
    scroll_to(d, "Open offline copy")
    d.tap("Open offline copy", scroll=False)
    d.wait_for("No live conditions", timeout=30)


def offline_text(d: Device) -> str:
    """All text of the offline screen, scrolling top to bottom."""
    d.scroll_to_top()
    seen: list[str] = []
    for _ in range(90):  # long copies (e.g. many recorded checks) need more pages
        seen.append(d.screen_text())
        if "Maps: No licensed offline map provider" in seen[-1]:
            break
        d.scroll()
    return "\n".join(seen)


def db_part_counts(d: Device) -> dict[str, int]:
    """Pull the app's real SQLite database (and WAL) and count stored parts per package."""
    import sqlite3
    import subprocess
    import tempfile

    from android_driver import ADB

    tmp = Path(tempfile.mkdtemp())
    for suffix in ("", "-wal"):
        data = subprocess.run([ADB, "-s", d.serial, "exec-out", "run-as", PKG, "cat", f"files/SQLite/offline-packages.db{suffix}"],
                              capture_output=True, check=False, timeout=60).stdout  # fmt: skip
        if data:
            (tmp / f"o.db{suffix}").write_bytes(data)
    con = sqlite3.connect(tmp / "o.db")
    try:
        return dict(con.execute("SELECT package_id, COUNT(*) FROM offline_parts_v2 GROUP BY package_id").fetchall())
    finally:
        con.close()


def db_plaintext_hits(d: Device, needle: str) -> int:
    out = d.shell(f"run-as {PKG} sh -c 'cat {DB_GLOB} 2>/dev/null | grep -c \"{needle}\"'", check=False)
    return int(out.strip() or 0)


@check("1 download trip online (itinerary, places, bookings)")
def t_download(d: Device) -> None:
    open_trip_online(d)
    panel_action(d, "^Download trip for offline use$", "Offline copy saved and integrity-checked")
    d.screenshot("downloaded")
    for needle in ("Synthetic Canyon Lodge", "Hoover Dam", "****1234", TITLE):
        hits = db_plaintext_hits(d, needle)
        d.note(f"plaintext hits in offline DB for {needle!r}: {hits}")
        assert hits == 0, f"{needle!r} stored in clear"


@check("2-3 airplane mode, force-close, reopen: offline copy listed")
def t_offline_reopen(d: Device) -> None:
    d.set_network(False)
    start_app(d)
    d.wait_for("Saved on this device", timeout=60)
    d.wait_for("Cannot reach the trip server", timeout=30)
    d.screenshot("offline-reopened-list")


@check("4-5 navigate all days, read places and bookings offline")
def t_offline_read(d: Device) -> None:
    d.tap(f"Open offline copy: {TITLE}", scroll=False)
    d.wait_for("No live conditions", timeout=30)
    d.screenshot("offline-copy-top")
    text = offline_text(d)
    for n in range(1, 8):
        assert f"Day {n} ·" in text, f"Day {n} missing"
    for must in ("Hoover Dam", "Synthetic Canyon Lodge", "Confirmation ****1234", "Travel time between stops: Unknown",
                 "Coordinates: not available", "Your bookings (private)", "America/Los_Angeles", "Checks",
                 "Recorded when this copy was saved"):  # fmt: skip
        assert must in text, f"missing: {must}"
    assert "ZXCVBN" not in text
    d.screenshot("offline-copy-bottom")


@check("6 SOS visible offline, no claim of contact")
def t_offline_sos(d: Device) -> None:
    d.scroll_to_top()
    d.tap("^Emergency help$", scroll=False)
    d.wait_for("Emergency assistance", timeout=20)
    d.wait_for("does not automatically contact 911")
    d.screenshot("offline-sos")
    d.back()


@check("8 restore connectivity and refresh safely")
def t_refresh(d: Device) -> None:
    d.set_network(True)
    open_trip_online(d)
    panel_action(d, "^Refresh offline copy$", "already up to date")
    d.screenshot("refresh-up-to-date")
    add_reservation(state["trip_id"], "Synthetic Riverside Motel")
    panel_action(d, "^Refresh offline copy$", "Offline copy saved and integrity-checked")
    counts = db_part_counts(d)
    d.note(f"stored parts per package after replacement: {counts}")
    assert len(counts) == 1 and list(counts.values()) == [3], f"old package parts left behind: {counts}"
    open_offline_copy(d)
    assert "Synthetic Riverside Motel" in offline_text(d)
    d.screenshot("refresh-new-content")
    d.back()


@check("9a interrupted download keeps the working copy, then resumes")
def t_interrupted(d: Device) -> None:
    add_reservation(state["trip_id"], "Synthetic Interrupted Inn")
    Path(state["control"]).write_text(json.dumps({"drop_path_contains": "/offline-package/parts/places", "remaining": 1}))
    open_trip_online(d)
    panel_action(d, "^Refresh offline copy$", "Any parts already checked were kept")
    d.screenshot("interrupted")
    open_offline_copy(d)
    text = offline_text(d)
    assert "Synthetic Riverside Motel" in text and "Synthetic Interrupted Inn" not in text, "partial package shown"
    d.back()
    panel_action(d, "^Refresh offline copy$", "resumed 1 part")
    d.screenshot("resumed")
    open_offline_copy(d)
    assert "Synthetic Interrupted Inn" in offline_text(d)
    d.back()


@check("9b insufficient storage refuses download and keeps the copy")
def t_storage(d: Device) -> None:
    add_reservation(state["trip_id"], "Synthetic Storage Test")
    open_trip_online(d)  # the app is running before storage is filled (a dev client cannot even start on a full disk)
    free_kb = int(d.shell("df -k /data | tail -1").split()[3])
    d.note(f"free {free_kb} KB before filling")
    try:
        # Fill as the shell user, then the rest as the app's own UID: Android reports more "available" space than any
        # app can write (a device-dependent system reserve), so only filling as the app reproduces a full phone.
        d.shell(f"fallocate -l {max(0, free_kb - 30 * 1024)}K /data/local/tmp/fill.bin", timeout=120)
        d.shell(f"run-as {PKG} fallocate -l 512M files/fill.bin", check=False, timeout=120)
        d.note("after fill: " + d.shell("df -k /data | tail -1").strip())
        # Whichever check fires first (reported-space pre-check or SQLite failing to write), the user is told and
        # the existing copy is kept.
        panel_action(d, "^Refresh offline copy$", "Not enough free space")
        d.screenshot("insufficient-storage")
    finally:
        d.shell(f"run-as {PKG} rm -f files/fill.bin", check=False)
        d.shell("rm -f /data/local/tmp/fill.bin", check=False)
    open_trip_online(d)
    open_offline_copy(d)
    text = offline_text(d)
    assert "Synthetic Interrupted Inn" in text and "Synthetic Storage Test" not in text
    d.back()


@check("10a remove offline copy deletes it from the device")
def t_remove(d: Device) -> None:
    open_trip_online(d)
    open_offline_copy(d)
    scroll_to(d, "^Remove offline copy$")
    d.tap("^Remove offline copy$", scroll=False)
    d.wait_for("Remove offline copy\\?", timeout=10)
    d.tap("^Remove$", scroll=False)
    d.wait_for("Your trips", timeout=30)
    time.sleep(2)
    assert d.absent("Saved on this device"), "offline copy still listed"
    assert db_plaintext_hits(d, TITLE) == 0
    d.screenshot("removed")


@check("10b delete all my data removes offline copies and the key")
def t_delete_all(d: Device) -> None:
    open_trip_online(d)
    panel_action(d, "^Download trip for offline use$", "Offline copy saved and integrity-checked")
    start_app(d)
    d.wait_for("Saved on this device", timeout=30)
    scroll_to(d, "^Delete all my data$")
    d.tap("^Delete all my data$", scroll=False)
    d.wait_for("Delete all my data\\?", timeout=10)
    d.tap("^Delete everything$", scroll=False)
    d.wait_for("No trips yet", timeout=60)
    time.sleep(2)
    assert d.absent("Saved on this device")
    d.screenshot("deleted-all")
    for needle in ("Synthetic", "Hoover", TITLE):
        assert db_plaintext_hits(d, needle) == 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--serial", default="emulator-5554")
    ap.add_argument("--out", default=".emulator-run/phase3")
    ap.add_argument("--control", default=".emulator-run/proxy-control.json")
    a = ap.parse_args()
    state["control"] = a.control
    Path(a.control).write_text("{}")
    d = Device(a.serial, Path(a.out))
    if "1" not in (d.shell("getprop ro.kernel.qemu", check=False).strip(), d.shell("getprop ro.boot.qemu", check=False).strip()):
        print(f"{a.serial} is not an emulator; refusing to toggle airplane mode or fill its storage")
        return 2
    d.shell(f"run-as {PKG} rm -f files/fill.bin", check=False)  # leftovers of an interrupted earlier run
    d.shell("rm -f /data/local/tmp/fill.bin", check=False)
    d.set_network(True)
    setup_trip()
    d.note(f"trip {state['trip_id']} published with a linked place and a private reservation")
    d.logcat_start()
    order = [t_download, t_offline_reopen, t_offline_read, t_offline_sos, t_refresh, t_interrupted, t_storage,
             t_remove, t_delete_all]  # fmt: skip
    try:
        for t in order:
            ok = t(d)
            if not ok and t in (t_download, t_offline_reopen):
                d.set_network(True)
                break  # later steps depend on these
    except DriverError:
        pass
    finally:
        d.set_network(True)
        d.shell(f"run-as {PKG} rm -f files/fill.bin", check=False)
        d.shell("rm -f /data/local/tmp/fill.bin", check=False)
        Path(a.control).write_text("{}")
    d.logcat_save()
    d.save_log()
    report = "\n".join(f"{s:4}  {n}{('  -- ' + e) if e else ''}" for n, s, e in results)
    (d.out / "results.txt").write_text(report + "\n", encoding="utf-8")
    print(report)
    return 0 if results and all(s == "PASS" for _, s, _ in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
