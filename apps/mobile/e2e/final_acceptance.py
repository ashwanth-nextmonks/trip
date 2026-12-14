"""WP-OFFLINE-GAPS-FINAL native Android acceptance: D1/D2 on the rebuilt release-variant test APK and the additional
authorization scenarios N1-N5, on an ISOLATED emulator against ISOLATED servers only.

Topology (all loopback, all started by the operator, none of them the owner's):
    app -> 10.0.2.2:8012 fault_proxy.py -> server A 127.0.0.1:8013 (scratch SQLite A)
                                        -> server B 127.0.0.1:8014 (scratch SQLite B, another server instance id)
The proxy's control file switches the upstream and injects delays and statuses (see fault_proxy.py).

    python apps/mobile/e2e/final_acceptance.py --serial emulator-5556 --out docs/acceptance/offline-gaps/final \
        --control C:/co-pilot/scratch-final/control.json --step <name>

Synthetic data only (qa-owner-a / qa-owner-b, the pilot fixture). Emulators only. Database state is recorded as
counts, owners and whether the clear end date is empty; no row contents, tokens or keys.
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
import offline_gaps_acceptance as g
import offline_phase3 as p3
from android_driver import ADB, Device, DriverError

PKG = p3.PKG
TITLE = p3.TITLE
A, B = g.A, g.B
LOCKED = g.LOCKED
SERVER_A, SERVER_B = "http://127.0.0.1:8013", "http://127.0.0.1:8014"
DEAD = "http://127.0.0.1:9"  # nothing listens: the proxy answers no response at all (connection closed)
DECOY_HOST = "10.0.2.2:8091"  # decoy Metro started by the operator (logs every connection)


class Ctx:
    out: Path
    control: Path
    state: dict
    results: dict


C = Ctx()


def save() -> None:
    (C.out / "state.json").write_text(json.dumps(C.state, indent=2), encoding="utf-8")
    (C.out / "results.json").write_text(json.dumps(C.results, indent=2), encoding="utf-8")


def record(step: str, status: str, evidence: list[str], notes: str) -> None:
    C.results[step] = {"status": status, "evidence": evidence, "notes": notes, "at": time.strftime("%Y-%m-%dT%H:%M:%S")}
    save()


def control(**kw: object) -> None:
    C.control.write_text(json.dumps(kw), encoding="utf-8")
    time.sleep(0.5)


def api_as(user: str, method: str, path: str, body: object | None = None, server: str = SERVER_A) -> object:
    p3.API, p3.USER = server, user
    return p3.api(method, path, body)


def publish_pilot(user: str, server: str = SERVER_A, wipe: bool = False) -> str:
    """Import + publish the pilot fixture for `user` (same recipe as offline_phase3.setup_trip, optionally no wipe)."""
    p3.API, p3.USER = server, user
    if wipe:
        p3.setup_trip()
        return p3.state["trip_id"]
    real = p3.api
    p3.api = lambda m, path, body=None: None if (m, path) == ("DELETE", "/v1/me") else real(m, path, body)  # type: ignore[assignment]
    try:
        p3.setup_trip()
    finally:
        p3.api = real  # type: ignore[assignment]
    return p3.state["trip_id"]


def shot(d: Device, name: str, ev: list[str]) -> None:
    ev.append(d.screenshot(name).name)


def pull_db(d: Device) -> Path:
    tmp = Path(tempfile.mkdtemp())
    for suffix in ("", "-wal", "-shm"):
        data = subprocess.run([ADB, "-s", d.serial, "exec-out", "run-as", PKG, "cat", f"files/SQLite/offline-packages.db{suffix}"],
                              capture_output=True, check=False, timeout=60).stdout  # fmt: skip
        if data and not data.startswith(b"cat:") and not data.startswith(b"run-as:"):
            (tmp / f"o.db{suffix}").write_bytes(data)
    return tmp / "o.db"


def rows(d: Device) -> list[dict]:
    """Per package: trip (by our label), state, owner, instance (A/B/other/None), end date empty or not."""
    db = pull_db(d)
    if not db.exists():
        return []
    names = {v: k for k, v in C.state.get("trips", {}).items()}
    inst = {C.state.get("instance_a"): "A", C.state.get("instance_b"): "B"}
    con = sqlite3.connect(db)
    try:
        out = []
        for trip_id, state, owner, url, instance, end in con.execute(
            "SELECT trip_id, state, owner_id, api_base_url, server_instance_id, trip_end_date FROM offline_packages_v2 ORDER BY trip_id"
        ):
            out.append({"trip": names.get(trip_id, "?"), "state": state, "owner": owner, "url_known": url is not None,
                        "instance": None if instance is None else inst.get(instance, "other"),
                        "clear_end_date": "empty" if end == "" else "SET"})  # fmt: skip
        return out
    finally:
        con.close()


def raw_trip_date_hits(d: Device) -> int:
    """Occurrences of the pilot trip's dates (2026-10-21..27) in the raw bytes of offline-packages.db, -wal and -shm."""
    raw = subprocess.run([ADB, "-s", d.serial, "exec-out", "run-as", PKG, "sh", "-c", "cat files/SQLite/offline-packages.db*"],
                         capture_output=True, check=False, timeout=60).stdout  # fmt: skip
    return sum(raw.count(f"2026-10-2{n}".encode()) for n in range(1, 8))


def snapshot(d: Device) -> dict:
    s = g.db_state(d)
    s["rows"] = rows(d)
    s["raw_trip_date_hits"] = raw_trip_date_hits(d)
    return s


def set_decoy_metro_host(d: Device) -> None:
    """Point React Native's packager host at the decoy (never at the owner's Metro on :8081). A build with developer
    support on would fetch its bundle from here; the decoy logs every connection."""
    xml = (f"<?xml version='1.0' encoding='utf-8' standalone='yes' ?>\n<map>\n"
           f'    <string name="debug_http_host">{DECOY_HOST}</string>\n</map>\n')  # fmt: skip
    local = Path(tempfile.mkdtemp()) / "prefs.xml"
    local.write_text(xml, encoding="utf-8")
    d.adb("push", str(local), "/data/local/tmp/trip_prefs.xml")
    d.shell("chmod 644 /data/local/tmp/trip_prefs.xml")
    d.shell(f"run-as {PKG} mkdir -p shared_prefs")
    d.shell(f"run-as {PKG} cp /data/local/tmp/trip_prefs.xml shared_prefs/{PKG}_preferences.xml")
    d.shell("rm /data/local/tmp/trip_prefs.xml")
    got = d.shell(f"run-as {PKG} cat shared_prefs/{PKG}_preferences.xml")
    assert DECOY_HOST in got, got


def install(d: Device, apk: str, fresh: bool) -> str:
    if fresh:
        d.adb("uninstall", PKG, check=False)
    d.adb("install", "-r", apk, timeout=300)
    info = d.shell(f"dumpsys package {PKG} | grep -E 'versionName|userId=|lastUpdateTime|firstInstallTime|flags=' | head -8")
    return " ".join(info.split())


def start_app(d: Device, wait: str = "Your trips") -> None:
    d.force_stop()
    d.launch()
    d.wait_for(wait, timeout=90)


def status_now(d: Device) -> str:
    return g.account_status(d)


def wait_status(d: Device, want: str, timeout: float = 60) -> tuple[str, float]:
    t0 = time.time()
    st = ""
    while time.time() - t0 < timeout:
        st = status_now(d)
        if want in st:
            return st, time.time() - t0
        time.sleep(2)
    raise DriverError(f"status never showed {want!r}; last {st!r}")


def open_trip(d: Device, label: str) -> None:
    tid = C.state["trips"][label]
    d.launch(f"tripcompanion://trip/{tid}")
    d.wait_for("Day 1 ·", timeout=60)


def download(d: Device, label: str) -> None:
    open_trip(d, label)
    p3.panel_action(d, "^(Download trip for offline use|Refresh offline copy)$", "Offline copy saved and integrity-checked|already up to date")
    d.back()


# --- N5: previous-version APK, legacy copy, upgrade ---------------------------------------------------------------
def step_n5_old(d: Device) -> None:
    """OLD APK (9ced6fd, schema v2): fresh install, A downloads two trips. Leaves the app force-stopped."""
    ev: list[str] = []
    info = install(d, C.state["old_apk"], fresh=True)
    set_decoy_metro_host(d)
    C.state["trips"] = {"A1": publish_pilot(A, wipe=True), "A2": publish_pilot(A)}
    api_as(B, "DELETE", "/v1/me")
    C.state["instance_a"] = api_as(A, "GET", "/v1/session")["server_instance_id"]  # type: ignore[index]
    C.state["instance_b"] = api_as(A, "GET", "/v1/session", server=SERVER_B)["server_instance_id"]  # type: ignore[index]
    start_app(d)
    if "Signed in as qa-owner-a" not in status_now(d):
        g.sign_in_dev(d, A, expect="Signed in as qa-owner-a")
    download(d, "A1")
    download(d, "A2")
    shot(d, "n5-old-two-copies", ev)
    d.force_stop()
    snap = snapshot(d)
    assert snap["user_version"] == 2 and snap["offline_packages_v2"] == 2, snap
    assert all(r["clear_end_date"] == "SET" for r in snap["rows"]), snap["rows"]  # the old schema stores it
    assert snap["raw_trip_date_hits"] > 0, snap  # positive control for the raw-byte probe
    C.state["n5_old"] = snap
    record("N5-old", "PASS", ev, f"OLD APK installed ({info}); A downloaded A1 and A2; db={json.dumps(snap)}")


def step_n5_legacy_fixture(d: Device) -> None:
    """Representative legacy copy: A2's row gets the NULL identity that builds before WP-OFFLINE wrote (app stopped)."""
    d.force_stop()
    db = pull_db(d)
    con = sqlite3.connect(db)
    try:
        con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        n = con.execute("UPDATE offline_packages_v2 SET api_base_url = NULL, owner_id = NULL, server_instance_id = NULL WHERE trip_id = ?",
                        (C.state["trips"]["A2"],)).rowcount  # fmt: skip
        con.commit()
        con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    finally:
        con.close()
    assert n == 1
    d.adb("push", str(db), "/data/local/tmp/o.db")
    d.shell("chmod 644 /data/local/tmp/o.db")
    d.shell(f"run-as {PKG} sh -c 'cp /data/local/tmp/o.db files/SQLite/offline-packages.db && rm -f files/SQLite/offline-packages.db-wal files/SQLite/offline-packages.db-shm'")
    d.shell("rm /data/local/tmp/o.db")
    snap = snapshot(d)
    assert snap["integrity"] == "ok", snap
    C.state["n5_fixture"] = snap
    record("N5-fixture", "PASS", [], f"A2 made a legacy copy (identity NULL) with the app stopped; db={json.dumps(snap)}")


def step_n5_upgrade(d: Device) -> None:
    ev: list[str] = []
    info = install(d, C.state["new_apk"], fresh=False)
    start_app(d)
    time.sleep(4)
    snap = snapshot(d)
    assert snap["user_version"] == 3 and snap["integrity"] == "ok", snap
    assert snap["offline_packages_v2"] == 2 and snap["offline_parts_v2"] == 6, snap  # no silent loss
    assert snap["securestore_entries"]["offline_trip_keys"] == 2, snap
    assert all(r["clear_end_date"] == "empty" for r in snap["rows"]), snap["rows"]
    assert snap["raw_trip_date_hits"] == 0, snap  # also not left in the file, WAL or free pages
    by = {r["trip"]: r for r in snap["rows"]}
    assert by["A1"]["owner"] == A and by["A1"]["instance"] == "A", by
    assert by["A2"]["owner"] is None and by["A2"]["instance"] is None, by  # no ownership assigned by the upgrade
    st = status_now(d)
    d.scroll_to_top()
    text = g.full_text(d)
    assert f"Open offline copy: {TITLE}" in text, "A1 not readable after upgrade"
    assert LOCKED in text, "legacy A2 not shown locked"
    shot(d, "n5-upgraded-a1-readable-a2-locked", ev)
    record("N5-upgrade", "PASS", ev, f"NEW APK installed over OLD ({info}); status {st!r}; db={json.dumps(snap)}; "
           "A1 readable, legacy A2 locked and unassigned, every clear end date blanked")  # fmt: skip


def step_n5_recover(d: Device) -> None:
    """Legacy A2 becomes readable only through the approved server-verified package match, pressed explicitly."""
    ev: list[str] = []
    start_app(d)
    g.ensure_verified(d)
    d.scroll_to_top()
    p3.scroll_to(d, "^Check if this copy is mine$")
    n = d.find("^Check if this copy is mine$")
    assert n is not None
    shot(d, "n5-legacy-recovery-offer", ev)
    d.shell(f"input tap {n.center[0]} {n.center[1]}")
    time.sleep(6)
    d.scroll_to_top()
    snap = snapshot(d)
    by = {r["trip"]: r for r in snap["rows"]}
    shot(d, "n5-legacy-recovered", ev)
    assert by["A2"]["owner"] == A and by["A2"]["instance"] == "A", by
    record("N5-recover", "PASS", ev, f"explicit server-verified recovery bound A2 to A; db={json.dumps(snap)}")


# --- D1 / fresh install ---------------------------------------------------------------------------------------------
def step_d1(d: Device) -> None:
    """Fresh install of the NEW APK; launch while the decoy Metro answers; the bundle must be the embedded one."""
    ev: list[str] = []
    info = install(d, C.state["new_apk"], fresh=True)
    set_decoy_metro_host(d)
    d.logcat_start()
    t = time.strftime("%H:%M:%S")
    start_app(d)
    time.sleep(8)
    log = d.adb("logcat", "-d", "-v", "time", timeout=120, check=False)
    pid = d.shell(f"pidof {PKG}", check=False).strip()
    app_lines = [ln for ln in log.splitlines() if pid and f"({pid.rjust(5)})" in ln or (pid and f"( {pid})" in ln)]
    packager = [ln for ln in log.splitlines() if "Packager" in ln or "DevServer" in ln or "8091" in ln or "8081" in ln]
    snap = snapshot(d)
    assert snap["user_version"] == 3, snap
    shot(d, "d1-fresh-install-launched", ev)
    C.state["d1_launch_at"] = t
    (C.out / "d1-logcat-packager-lines.txt").write_text("\n".join(packager) + "\n", encoding="utf-8")
    record("D1-launch", "PASS" if not packager else "CHECK", ev,
           f"fresh install ({info}); launched at {t} with the decoy Metro answering at {DECOY_HOST}; "
           f"logcat packager/devserver lines: {len(packager)}; app pid {pid}; app log lines {len(app_lines)}; db={json.dumps(snap)}")  # fmt: skip


def step_d1_no_metro(d: Device) -> None:
    """Run after the operator stopped the decoy Metro: cold start still works."""
    ev: list[str] = []
    start_app(d)
    shot(d, "d1-cold-start-metro-down", ev)
    record("D1-metro-down", "PASS", ev, "decoy Metro stopped; cold start reached 'Your trips'")


# --- D2 -------------------------------------------------------------------------------------------------------------
def step_d2_setup(d: Device) -> None:
    ev: list[str] = []
    control()
    C.state["trips"] = {"A1": publish_pilot(A, wipe=True)}
    api_as(B, "DELETE", "/v1/me")
    start_app(d)
    g.sign_in_dev(d, A, expect="Signed in as qa-owner-a")
    download(d, "A1")
    shot(d, "d2-verified-downloaded", ev)
    snap = snapshot(d)
    assert snap["offline_packages_v2"] == 1 and all(r["clear_end_date"] == "empty" for r in snap["rows"]), snap
    assert all(v == 0 for v in snap["plaintext_hits"].values()), snap
    record("D2-setup", "PASS", ev, f"verified A downloaded A1; db={json.dumps(snap)}")


def cold_start_status(d: Device, settle: float) -> tuple[str, str]:
    start_app(d)
    first = status_now(d)
    time.sleep(settle)
    return first, status_now(d)


def readable(d: Device) -> bool:
    d.scroll_to_top()
    text = g.full_text(d)
    return f"Open offline copy: {TITLE}" in text


def step_d2_online(d: Device) -> None:
    ev: list[str] = []
    control()
    d.set_network(True)
    start_app(d)
    st, secs = wait_status(d, "Signed in as qa-owner-a", timeout=45)
    time.sleep(5)
    st2 = status_now(d)
    assert "Signed in as qa-owner-a" in st2 and "saved sign-in" not in st2, st2
    shot(d, "d2-online-cold-start-verified", ev)
    open_trip(d, "A1")
    p3.scroll_to(d, "^Offline copy$")
    p3.scroll_to(d, "Refresh offline copy")
    disabled_hint = d.find("Sign in to download offline copies")
    shot(d, "d2-online-refresh-enabled", ev)
    d.back()
    assert disabled_hint is None, "refresh still disabled after an online cold start"
    record("D2-online", "PASS", ev, f"online cold start: {st!r} after {secs:.0f}s, still {st2!r} 5s later; refresh enabled")


def step_d2_backend_down(d: Device) -> None:
    ev: list[str] = []
    control(upstream=DEAD)
    first, later = cold_start_status(d, 15)
    shot(d, "d2-backend-down", ev)
    ok = readable(d)
    control()
    assert "Using your saved sign-in (qa-owner-a); not confirmed" in later, later
    assert ok
    record("D2-backend-down", "PASS", ev, f"proxy upstream dead: first {first!r}, after 15s {later!r}; copy readable")


def step_d2_network_down(d: Device) -> None:
    ev: list[str] = []
    d.set_network(False)
    first, later = cold_start_status(d, 10)
    shot(d, "d2-network-down", ev)
    ok = readable(d)
    d.set_network(True)
    assert "Using your saved sign-in (qa-owner-a); not confirmed" in later, later
    assert ok
    record("D2-network-down", "PASS", ev, f"airplane mode: first {first!r}, after 10s {later!r}; copy readable")


def slow_sequence(d: Device, delay: float, watch: float) -> list[tuple[int, str]]:
    control(rules=[{"path": "/v1/session", "delay": delay}])
    start_app(d)
    seq: list[tuple[int, str]] = []
    t0 = time.time()
    while time.time() - t0 < watch:
        seq.append((round(time.time() - t0), status_now(d)))
        if "Signed in as" in seq[-1][1]:
            break
        time.sleep(3)
    return seq


def step_d2_slow(d: Device) -> None:
    """The verify times out after 10 s (VERIFY_TIMEOUT_MS) and a timeout is not a rejection: a 25 s answer leaves the
    saved sign-in in place (copy readable, nothing locked); a 5 s answer verifies."""
    ev: list[str] = []
    slow = slow_sequence(d, 25, 45)
    ok = readable(d)
    shot(d, "d2-slow-25s-saved-sign-in", ev)
    assert all("Using your saved sign-in (qa-owner-a); not confirmed" in st for _, st in slow) and ok, (slow, ok)
    # No UI dumps while it starts: uiautomator load on the emulator alone can push a 5 s answer past the 10 s budget.
    control(rules=[{"path": "/v1/session", "delay": 5}])
    d.force_stop()
    d.launch()
    time.sleep(30)
    fast = [(30, status_now(d))]
    shot(d, "d2-slow-5s-verified", ev)
    control()
    assert "Signed in as qa-owner-a" in fast[-1][1], fast
    record("D2-slow", "PASS", ev, f"/v1/session answered after 25 s (beyond the 10 s verify timeout): {slow}, copy readable; "
           f"after 5 s: {fast}")


def step_d2_reject(d: Device, status: int, code: str) -> None:
    ev: list[str] = []
    # An authoritative rejection: the server refuses this credential on every route (a /v1/session-only rule would
    # leave /v1/trips answering A's own server list to A, which is not what a revoked session looks like).
    control(rules=[{"path": "/v1/", "match": "prefix", "status": status, "body": {"detail": {"code": code, "message": "synthetic"}}}])
    start_app(d)
    time.sleep(8)
    st = status_now(d)
    shot(d, f"d2-{status}-{code}", ev)
    d.scroll_to_top()
    text = g.full_text(d)
    g.assert_no_private_a(text, f"list after {status} {code}")
    control()
    snap = snapshot(d)
    assert "Session ended" in st, st
    assert snap["offline_packages_v2"] == 1 and snap["securestore_entries"]["offline_trip_keys"] == 1, snap
    # recovery only through an explicit sign-in
    start_app(d)
    st_after = status_now(d)
    g.ensure_verified(d)
    ok = readable(d)
    assert "Session ended" in st_after and ok, (st_after, ok)
    record(f"D2-{status}-{code}", "PASS", ev, f"/v1/session {status} {code}: {st!r}; copy+key kept {json.dumps(snap)}; "
           f"cold start after the server recovered still {st_after!r}; explicit Sign in -> readable")  # fmt: skip


def step_d2_401(d: Device) -> None:
    step_d2_reject(d, 401, "UNAUTHENTICATED")


def step_d2_403(d: Device) -> None:
    step_d2_reject(d, 403, "SESSION_REVOKED")


def step_d2_403_permission(d: Device) -> None:
    ev: list[str] = []
    control(rules=[{"path": "/v1/session", "status": 403, "body": {"detail": {"code": "FORBIDDEN", "message": "synthetic"}}}])
    start_app(d)
    time.sleep(8)
    st = status_now(d)
    ok = readable(d)
    shot(d, "d2-403-permission", ev)
    control()
    assert "Session ended" not in st and ok, (st, ok)
    record("D2-403-FORBIDDEN", "PASS", ev, f"/v1/session 403 FORBIDDEN (permission, not an auth rejection): {st!r}; copy readable")


# --- N1: offline account switching --------------------------------------------------------------------------------
def step_n1(d: Device) -> None:
    ev: list[str] = []
    control()
    start_app(d)
    g.ensure_verified(d)
    d.scroll_to_top()
    g.open_offline_copy_from_list(d)
    g.read_copy(d)  # A's copy on screen (decrypted) before going offline
    d.set_network(False)
    # leave the copy screen on the back stack and switch to B from the account screen
    d.launch("tripcompanion://account")
    time.sleep(3)
    g.sign_in_dev(d, B)
    time.sleep(4)
    st = status_now(d)
    shot(d, "n1-offline-switched-to-b", ev)
    texts = [d.screen_text()]
    for _ in range(4):  # navigation history: nothing of A's copy comes back
        d.back()
        time.sleep(1.5)
        if d.find("Your trips|Locked offline copy|No live conditions"):
            texts.append(g.full_text(d) if d.find("Your trips") else d.screen_text())
    d.launch()
    time.sleep(2)
    texts.append(g.full_text(d))
    tid = C.state["trips"]["A1"]
    for route in (f"tripcompanion://trip/{tid}/offline", f"tripcompanion://trip/{tid}"):
        d.launch(route)
        time.sleep(5)
        texts.append(d.screen_text())
        shot(d, "n1-deeplink-" + route.rsplit("/", 1)[-1][:8], ev)
    for t in texts:
        g.assert_no_private_a(t, "N1 as B", also_owner=True)
    assert all("No live conditions" not in t for t in texts)
    snap = snapshot(d)
    assert snap["offline_packages_v2"] == 1 and snap["securestore_entries"]["offline_trip_keys"] == 1, snap
    # reconnect: A regains access only by signing in
    d.set_network(True)
    start_app(d)
    g.sign_in_dev(d, A, expect="Signed in as qa-owner-a")
    ok = readable(d)
    shot(d, "n1-a-regained", ev)
    assert ok
    record("N1", "PASS", ev, f"offline switch to B: {st!r}; back stack x4, relaunch and 2 deep links show nothing of A; "
           f"copy+key kept {json.dumps(snap)}; online sign-in as A -> readable")  # fmt: skip


# --- N2: different server instance ---------------------------------------------------------------------------------
def step_n2(d: Device) -> None:
    ev: list[str] = []
    control(upstream=SERVER_B)
    start_app(d)
    time.sleep(6)
    st = status_now(d)
    if "Signed in as qa-owner-a" not in st:
        g.ensure_verified(d)
        st = status_now(d)
    d.scroll_to_top()
    time.sleep(4)
    text = g.full_text(d)
    shot(d, "n2-server-b-locked", ev)
    snap = snapshot(d)
    g.assert_no_private_a(text, "list on server B")
    assert LOCKED in text and f"Open offline copy: {TITLE}" not in text, "copy not locked on server B"
    assert snap["offline_packages_v2"] == 1 and snap["securestore_entries"]["offline_trip_keys"] == 1, snap
    assert {r["instance"] for r in snap["rows"]} == {"A"}, snap
    control()
    start_app(d)
    time.sleep(6)
    g.ensure_verified(d)
    ok = readable(d)
    shot(d, "n2-back-on-server-a", ev)
    assert ok
    record("N2", "PASS", ev, f"same URL, server B (instance B): {st!r}; generic locked card, nothing removed {json.dumps(snap)}; back on A -> readable")


# --- N3: confirmed deletion after Keep ----------------------------------------------------------------------------
def step_n3(d: Device) -> None:
    ev: list[str] = []
    tid = C.state["trips"]["A1"]
    control(rules=[{"path": "/v1/trips", "method": "GET", "status": 200, "body": []},
                   {"path": f"/v1/trips/{tid}/status", "status": 503, "body": {"detail": {"code": "INTERNAL", "message": "synthetic"}}}])  # fmt: skip
    start_app(d)
    g.ensure_verified(d)
    d.scroll_to_top()
    d.wait_for("^Keep on this device$|Keep .* on this device", timeout=60)
    shot(d, "n3-uncertain-question", ev)
    d.tap("^Keep on this device$", scroll=False)
    time.sleep(3)
    keep = snapshot(d)
    assert keep["offline_packages_v2"] == 1 and keep["offline_keep_decisions"] == 1, keep
    start_app(d)  # the kept copy stays across a cold start while the server stays uncertain
    time.sleep(5)
    assert readable(d)
    control()
    api_as(A, "DELETE", f"/v1/trips/{tid}")
    status = api_as(A, "GET", f"/v1/trips/{tid}/status")
    start_app(d)
    end = time.time() + 60
    after = snapshot(d)
    while after["offline_packages_v2"] and time.time() < end:
        time.sleep(4)
        after = snapshot(d)
    d.scroll_to_top()
    shot(d, "n3-after-confirmed-deletion", ev)
    assert after["offline_packages_v2"] == 0 and after["securestore_entries"]["offline_trip_keys"] == 0, after
    record("N3", "PASS", ev, f"list empty + status 503 -> asked; Keep -> kept {json.dumps(keep)}; owner deleted the trip "
           f"(status {status}); authoritative server -> copy and key removed {json.dumps(after)}")  # fmt: skip


# --- N4: account-specific deletion ---------------------------------------------------------------------------------
def step_n4(d: Device) -> None:
    ev: list[str] = []
    control()
    C.state["trips"]["A1"] = publish_pilot(A)
    C.state["trips"]["B1"] = publish_pilot(B, wipe=True)
    start_app(d)
    g.ensure_verified(d)
    download(d, "A1")
    g.sign_in_dev(d, B, expect="Signed in as qa-owner-b")
    download(d, "B1")
    before = snapshot(d)
    assert before["offline_packages_v2"] == 2 and before["securestore_entries"]["offline_trip_keys"] == 2, before
    d.scroll_to_top()
    p3.scroll_to(d, "^Delete all my data$")
    d.tap("^Delete all my data$", scroll=False)
    d.wait_for("Delete all my data\\?", timeout=15)
    confirm = d.screen_text()
    g.assert_no_private_a(confirm, "delete-my-data confirmation", also_owner=True)
    shot(d, "n4-confirm", ev)
    d.tap("^(Delete everything|DELETE EVERYTHING)$", scroll=False)
    time.sleep(6)
    after = snapshot(d)
    shot(d, "n4-after", ev)
    assert after["offline_packages_v2"] == 1 and after["securestore_entries"]["offline_trip_keys"] == 1, after
    assert {r["owner"] for r in after["rows"]} == {A}, after
    server_b = api_as(B, "GET", "/v1/trips")
    assert server_b == [], server_b
    g.sign_in_dev(d, A, expect="Signed in as qa-owner-a")
    ok = readable(d)
    assert ok
    record("N4", "PASS", ev, f"before {json.dumps(before)}; B 'Delete all my data' -> server B-trips {server_b}; after "
           f"{json.dumps(after)} (A's copy and key kept); A signs in -> readable")  # fmt: skip


# --- Section 7: TalkBack ---------------------------------------------------------------------------------------------
def step_talkback(d: Device) -> None:
    """As B with A's copy locked: every content-desc/text with TalkBack on, the remove dialog, the account panel, and
    accessibility announcement events during a cold start and an account switch. Labels: no private content of A."""
    ev: list[str] = []
    notes: dict = {}
    g.talkback(d, False)
    control()
    start_app(d)
    if "Signed in as qa-owner-b" not in status_now(d):
        g.sign_in_dev(d, B, expect="Signed in as qa-owner-b")
    d.scroll_to_top()
    p3.scroll_to(d, LOCKED)
    g.talkback(d, True)
    lab_list = g.labels(d) + [n.text for n in d.nodes() if n.text]
    shot(d, "tb-locked-card", ev)
    g.talkback(d, False)
    p3.scroll_to(d, "Remove locked offline copy")
    d.tap("Remove locked offline copy", scroll=False)
    d.wait_for(r"Remove locked offline copy\?", timeout=15)
    g.talkback(d, True)
    lab_dialog = g.labels(d) + [n.text for n in d.nodes() if n.text]
    shot(d, "tb-remove-dialog", ev)
    g.talkback(d, False)
    d.tap("^Cancel$", scroll=False)
    p3.scroll_to(d, "^Account$")
    g.talkback(d, True)
    lab_account = g.labels(d) + [n.text for n in d.nodes() if n.text]
    shot(d, "tb-account-panel", ev)
    for name, labs in (("list", lab_list), ("dialog", lab_dialog), ("account", lab_account)):
        g.assert_no_private_a(chr(10).join(labs), f"TalkBack {name} labels as B", also_owner=True)
    notes["labels"] = {"list": sorted(set(lab_list)), "dialog": sorted(set(lab_dialog)), "account": sorted(set(lab_account))}
    # announcements: cold start as B (locked), then (TalkBack off for typing) a switch back to A, captured with it on
    cold = g.capture_events(d, lambda: (d.force_stop(), d.launch()), 20)
    g.talkback(d, False)
    start_app(d)
    g.talkback(d, True)
    events_text = chr(10).join(cold)
    g.assert_no_private_a(events_text, "announcements on a cold start as B", also_owner=True)
    notes["announcement_events_cold_start_as_b"] = cold
    g.talkback(d, False)
    record("TalkBack", "PARTIAL", ev, json.dumps(notes)[:6000])


# --- WP-OFFLINE-FINAL-CLOSURE: the ORIGINAL D2 fault (only GET /v1/session rejected) on the final APK ---------------
# Run with --out docs/acceptance/offline-gaps/closure --proxy-log <fault_proxy stdout file>. The proxy (since this WP)
# logs "proxy ARRIVE <time> METHOD PATH" per request and "proxy ANSWERED <time> STATUS METHOD PATH" per answer.
UNREACHABLE_METRO = "127.0.0.1:9"  # nothing listens there on the device: a dev-support build could load no JS from it
ONLINE_CARD = re.compile(r"(?m)^Open trip$")  # the online trip card's button (the offline section has none)
PROXY_LOG: Path | None = None
SUFFIX = ""  # --suffix: lets (e)/(f) run again after (c) without overwriting the (b) run's records


def set_unreachable_metro_host(d: Device) -> None:
    """Like set_decoy_metro_host, but pointing debug_http_host at an unreachable port (no Metro is ever used)."""
    xml = (f"<?xml version='1.0' encoding='utf-8' standalone='yes' ?>\n<map>\n"
           f'    <string name="debug_http_host">{UNREACHABLE_METRO}</string>\n</map>\n')  # fmt: skip
    local = Path(tempfile.mkdtemp()) / "prefs.xml"
    local.write_text(xml, encoding="utf-8")
    d.adb("push", str(local), "/data/local/tmp/trip_prefs.xml")
    d.shell("chmod 644 /data/local/tmp/trip_prefs.xml")
    d.shell(f"run-as {PKG} mkdir -p shared_prefs")
    d.shell(f"run-as {PKG} cp /data/local/tmp/trip_prefs.xml shared_prefs/{PKG}_preferences.xml")
    d.shell("rm /data/local/tmp/trip_prefs.xml")
    got = d.shell(f"run-as {PKG} cat shared_prefs/{PKG}_preferences.xml")
    assert UNREACHABLE_METRO in got, got


def proxy_mark() -> int:
    if PROXY_LOG is None or not PROXY_LOG.exists():
        return 0
    return len(PROXY_LOG.read_text(encoding="utf-8", errors="replace").splitlines())


def proxy_since(mark: int) -> list[str]:
    if PROXY_LOG is None or not PROXY_LOG.exists():
        return []
    return PROXY_LOG.read_text(encoding="utf-8", errors="replace").splitlines()[mark:]


def _events(lines: list[str], kind: str) -> list[tuple[str, ...]]:
    out = []
    # Before the proxy serialised its output, two threads could merge lines ("GET /v1/tripsproxy ARRIVE ..."): split.
    for ln in (part for raw in lines for part in re.split(r"(?<=\S)(?=proxy (?:ARRIVE|ANSWERED|RULE|DELAY|DROP|REFUSED|[A-Z]+ /))", raw)):
        f = ln.split()
        if len(f) >= 5 and f[0] == "proxy" and f[1] == kind:
            out.append(tuple(f[2:]))  # ARRIVE: (time, method, path); ANSWERED: (time, status, method, path)
    return out


def requests_after_rejection(lines: list[str], status: int) -> dict:
    """The first `status` answer to GET /v1/session in `lines` is the rejection; every request that ARRIVED after it
    is listed. Only GET /v1/session is allowed there. In-flight answers (ANSWERED after it, other paths) are listed too."""
    rej = next((a for a in _events(lines, "ANSWERED") if a[1] == str(status) and a[2] == "GET" and a[3].split("?")[0] == "/v1/session"), None)
    if rej is None:
        return {"rejection_at": None, "arrived_after": [], "private_after": [], "answered_after_non_session": []}
    t = rej[0]
    arrived = [" ".join(a) for a in _events(lines, "ARRIVE") if a[0] > t]
    private = [a for a in arrived if a.split()[1:3] != ["GET", "/v1/session"]]
    answered = [" ".join(a) for a in _events(lines, "ANSWERED") if a[0] > t and a[3].split("?")[0] != "/v1/session"]
    return {"rejection_at": t, "arrived_after": arrived, "private_after": private, "answered_after_non_session": answered}


def write_proxy_excerpt(name: str, lines: list[str]) -> str:
    p = C.out / f"proxy-{name}.log"
    p.write_text("\n".join(ln for ln in lines if ln.startswith("proxy ")) + "\n", encoding="utf-8")
    return p.name


def save_logcat(d: Device, name: str) -> str:
    """The app's own log lines (its uid), else every ReactNativeJS line; the buffer is cleared at each step start."""
    m = re.search(r"uid:(\d+)", d.shell(f"cmd package list packages -U {PKG}", check=False))  # API 37 dumpsys has no userId=
    out = d.adb("logcat", "-d", "-v", "time", f"--uid={m.group(1)}", timeout=120, check=False) if m else ""
    how = f"uid {m.group(1)}" if m else "none"
    if not out.strip():
        out = "\n".join(ln for ln in d.adb("logcat", "-d", "-v", "time", timeout=120, check=False).splitlines() if "ReactNativeJS" in ln)
        how = "ReactNativeJS tag"
    p = C.out / f"logcat-{name}.txt"
    p.write_text(f"# filter: {how}\n{out}\n", encoding="utf-8")
    return p.name


def save_db(name: str, snap: dict) -> str:
    p = C.out / f"db-{name}.json"
    p.write_text(json.dumps(snap, indent=2), encoding="utf-8")
    return p.name


def bg_fg(d: Device, away: float = 3) -> None:
    """Home, then back to the running task (AppState background -> active: the app's foreground verify)."""
    d.shell("input keyevent KEYCODE_HOME")
    time.sleep(away)
    d.launch()


def pull_to_refresh(d: Device) -> None:
    d.scroll_to_top()
    d.shell("input swipe 540 500 540 1700 500")
    d.note("pull to refresh")


def online_list_state(text: str) -> dict:
    return {"online_card": bool(ONLINE_CARD.search(text)), "title": TITLE in text, "locked_card": LOCKED in text,
            "readable_copy": f"Open offline copy: {TITLE}" in text,
            "not_confirmed_error": "Your sign-in is not confirmed" in text}  # fmt: skip


def assert_locked_screen(text: str, where: str) -> None:
    g.assert_no_private_a(text, where)
    assert not ONLINE_CARD.search(text), f"{where}: an online trip card is visible"


def reject_rule(status: int, code: str) -> dict:
    return {"path": "/v1/session", "match": "exact", "status": status, "body": {"detail": {"code": code, "message": "synthetic"}}}


def step_closure_install(d: Device) -> None:
    ev: list[str] = []
    info = install(d, C.state["new_apk"], fresh=True)
    set_unreachable_metro_host(d)
    d.adb("logcat", "-G", "16M", check=False)
    control()
    start_app(d)
    shot(d, "closure-fresh-install", ev)
    record("closure-install", "PASS", ev, f"fresh install ({info}); debug_http_host={UNREACHABLE_METRO}; reached 'Your trips'")


def step_closure_a(d: Device) -> None:
    """(a) Verified A, pilot trip published and downloaded; the online list shows the trip title."""
    ev: list[str] = []
    step_d2_setup(d)
    g.C.state["trip_a"] = C.state["trips"]["A1"]
    start_app(d)
    st = status_now(d)
    text = g.full_text(d)
    vis = online_list_state(text)
    shot(d, "closure-a-online-list-visible", ev)
    snap = snapshot(d)
    ev.append(save_db("a", snap))
    assert "Signed in as qa-owner-a" in st, st
    assert vis["online_card"] and vis["title"] and vis["readable_copy"], vis
    assert snap["offline_packages_v2"] == 1 and snap["securestore_entries"]["offline_trip_keys"] == 1, snap
    record("closure-a", "PASS", ev, f"status {st!r}; list {vis}; trip {C.state['trips']['A1']}; db={json.dumps(snap)}")


def session_only_rejection(d: Device, status: int, code: str, tag: str) -> None:
    """(b)/(c) ORIGINAL D2 fault: only GET /v1/session is rejected; /v1/trips and every other route stay 200."""
    ev: list[str] = []
    obs: dict = {}
    control()
    start_app(d)
    g.ensure_verified(d)
    before = online_list_state(g.full_text(d))
    shot(d, f"{tag}-before-verified-list", ev)
    assert before["online_card"] and before["title"], before
    mark = proxy_mark()
    control(rules=[reject_rule(status, code)])
    d.note(f"rule: ONLY GET /v1/session -> {status} {code}; every other route forwarded to server A")
    # trigger 1: background -> foreground (the AppState verify)
    bg_fg(d)
    time.sleep(8)
    obs["after_foreground_status"] = status_now(d)
    t1 = g.full_text(d)
    obs["after_foreground_list"] = online_list_state(t1)
    shot(d, f"{tag}-after-foreground", ev)
    # trigger 2: pull to refresh (twice)
    texts = [t1]
    for i in range(2):
        pull_to_refresh(d)
        time.sleep(6)
        texts.append(d.screen_text())
    shot(d, f"{tag}-after-pull-to-refresh", ev)
    t2 = g.full_text(d)
    texts.append(t2)
    obs["after_pull_list"] = online_list_state(t2)
    # trigger 3: cold start
    start_app(d)
    time.sleep(8)
    obs["after_cold_start_status"] = status_now(d)
    t3 = g.full_text(d)
    texts.append(t3)
    obs["after_cold_start_list"] = online_list_state(t3)
    shot(d, f"{tag}-after-cold-start", ev)
    # deep links and back navigation
    tid = C.state["trips"]["A1"]
    for route in (f"tripcompanion://trip/{tid}", f"tripcompanion://trip/{tid}/offline"):
        d.launch(route)
        time.sleep(6)
        t = d.screen_text()
        texts.append(t)
        obs.setdefault("deep_links", {})[route.replace(tid, "<id>")] = t[:400]
        shot(d, f"{tag}-deeplink-{'offline' if route.endswith('offline') else 'trip'}", ev)
        for _ in range(2):
            d.back()
            time.sleep(2)
            texts.append(d.screen_text())
    d.launch()
    time.sleep(3)
    texts.append(g.full_text(d))
    shot(d, f"{tag}-after-back-navigation", ev)
    lines = proxy_since(mark)
    ev.append(write_proxy_excerpt(tag, lines))
    obs["proxy"] = requests_after_rejection(lines, status)
    snap = snapshot(d)
    ev.append(save_db(tag, snap))
    obs["db"] = snap
    C.state[f"{tag}_obs"] = obs
    save()
    for i, t in enumerate(texts):
        assert_locked_screen(t, f"{tag} screen {i}")
    for k in ("after_foreground_status", "after_cold_start_status"):
        assert "Session ended" in obs[k], (k, obs[k])
    assert obs["after_cold_start_list"]["locked_card"], obs["after_cold_start_list"]
    assert obs["proxy"]["rejection_at"], "no rejection answered to GET /v1/session"
    assert not obs["proxy"]["private_after"], obs["proxy"]
    assert snap["offline_packages_v2"] == 1 and snap["offline_parts_v2"] == 3, snap
    assert snap["securestore_entries"]["offline_trip_keys"] == 1, snap
    record(f"closure-{tag}", "PASS", ev, json.dumps({k: v for k, v in obs.items() if k != "db"})[:6000] + f"; db={json.dumps(snap)}")


def step_closure_b(d: Device) -> None:
    session_only_rejection(d, 401, "UNAUTHENTICATED", "b-401")


def step_closure_c(d: Device) -> None:
    session_only_rejection(d, 403, "SESSION_REVOKED", "c-403")


def step_closure_d(d: Device) -> None:
    """(d) With the session-only rejection still active: pull to refresh, Retry and background/foreground several
    times. Stays locked; no private request reaches the proxy."""
    ev: list[str] = []
    seq: list[dict] = []
    status = int(C.state.get("d_status", 401))
    control(rules=[reject_rule(status, "UNAUTHENTICATED" if status == 401 else "SESSION_REVOKED")])
    mark = proxy_mark()
    texts = []
    for i in range(3):
        pull_to_refresh(d)
        time.sleep(5)
        texts.append(d.screen_text())
        retry = d.find("^Retry loading trips$")
        if retry:
            d.shell(f"input tap {retry.center[0]} {retry.center[1]}")
            d.note("tap 'Retry loading trips'")
            time.sleep(5)
            texts.append(d.screen_text())
        bg_fg(d)
        time.sleep(6)
        t = g.full_text(d)
        texts.append(t)
        seq.append({"round": i + 1, "retry_button": retry is not None, "status": status_now(d), "list": online_list_state(t)})
        if i == 0:
            shot(d, "d-retries-round1", ev)
    shot(d, "d-retries-after-3-rounds", ev)
    lines = proxy_since(mark)
    ev.append(write_proxy_excerpt("d-retries", lines))
    arrived = [" ".join(a) for a in _events(lines, "ARRIVE")]
    private = [a for a in arrived if a.split()[1:3] != ["GET", "/v1/session"]]
    for i, t in enumerate(texts):
        assert_locked_screen(t, f"d screen {i}")
    assert all("Session ended" in s["status"] for s in seq), seq
    assert not private, private
    record("closure-d-retries", "PASS", ev, json.dumps({"rounds": seq, "arrived": arrived, "private": private})[:6000])


def step_closure_e(d: Device) -> None:
    """(e) The server answers /v1/session 200 again; cold start and foreground WITHOUT Sign in: still locked."""
    ev: list[str] = []
    control()
    mark = proxy_mark()
    start_app(d)
    time.sleep(10)
    st1 = status_now(d)
    t1 = g.full_text(d)
    shot(d, "e" + SUFFIX + "-cold-start-session-200-still-locked", ev)
    bg_fg(d)
    time.sleep(8)
    st2 = status_now(d)
    t2 = g.full_text(d)
    shot(d, "e" + SUFFIX + "-foreground-session-200-still-locked", ev)
    lines = proxy_since(mark)
    ev.append(write_proxy_excerpt("e" + SUFFIX, lines))
    answered = [" ".join(a) for a in _events(lines, "ANSWERED")]
    session_200 = [a for a in answered if a.split()[1:4] == ["200", "GET", "/v1/session"]]
    private = [" ".join(a) for a in _events(lines, "ARRIVE") if list(a[1:3]) != ["GET", "/v1/session"]]
    snap = snapshot(d)
    ev.append(save_db("e" + SUFFIX, snap))
    for t in (t1, t2):
        assert_locked_screen(t, "e")
        assert LOCKED in t
    assert "Session ended" in st1 and "Session ended" in st2, (st1, st2)
    assert session_200, f"no background /v1/session 200 observed: {answered}"
    assert not private, private
    record("closure-e" + SUFFIX, "PASS", ev, f"cold start {st1!r}; foreground {st2!r}; /v1/session 200s {session_200}; "
           f"private requests {private}; db={json.dumps(snap)}")  # fmt: skip


def step_closure_f(d: Device) -> None:
    """(f) Explicit Sign in (development user qa-owner-a) restores the list and the copy."""
    ev: list[str] = []
    control()
    mark = proxy_mark()
    before = status_now(d)
    g.ensure_verified(d)
    st = status_now(d)
    time.sleep(4)
    text = g.full_text(d)
    vis = online_list_state(text)
    shot(d, "f" + SUFFIX + "-signed-in-list-restored", ev)
    g.open_offline_copy_from_list(d)
    g.read_copy(d)
    shot(d, "f" + SUFFIX + "-offline-copy-readable", ev)
    d.back()
    lines = proxy_since(mark)
    ev.append(write_proxy_excerpt("f" + SUFFIX, lines))
    snap = snapshot(d)
    ev.append(save_db("f" + SUFFIX, snap))
    assert "Session ended" in before, before
    assert "Signed in as qa-owner-a." in st, st
    assert vis["online_card"] and vis["title"] and vis["readable_copy"], vis
    record("closure-f" + SUFFIX, "PASS", ev, f"before {before!r}; after Sign in {st!r}; list {vis}; offline copy read (Days 1-7, "
           f"masked bookings); proxy {[ln for ln in lines if 'ARRIVE' in ln][:12]}; db={json.dumps(snap)}")  # fmt: skip


def inflight(d: Device, how: str) -> None:
    """(d, in-flight) GET /v1/trips is delayed 8 s at the proxy and sent while the identity is still established; the
    /v1/session rejection lands while it is in flight. Its late 200 must not repopulate the list."""
    ev: list[str] = []
    control()
    start_app(d)
    g.ensure_verified(d)
    d.scroll_to_top()
    mark = proxy_mark()
    control(rules=[reject_rule(401, "UNAUTHENTICATED"), {"path": "/v1/trips", "match": "exact", "method": "GET", "delay": 8}])
    if how == "cold":
        d.force_stop()
        d.launch()  # boot -> offline_trusted -> list load (delayed) + boot verify (401)
    else:
        d.shell("input swipe 540 500 540 1700 500")  # pull: GET /v1/trips (delayed)
        d.note("pull to refresh (GET /v1/trips delayed 8 s)")
        time.sleep(1.5)
        bg_fg(d, away=1.5)  # foreground verify -> 401 while the list request is in flight
    time.sleep(20)
    st = status_now(d)
    t = g.full_text(d)
    shot(d, f"d-inflight-{how}", ev)
    lines = proxy_since(mark)
    ev.append(write_proxy_excerpt(f"d-inflight-{how}", lines))
    rej = requests_after_rejection(lines, 401)
    trips_arrive = [" ".join(a) for a in _events(lines, "ARRIVE") if a[1:3] == ("GET", "/v1/trips")]
    trips_answer = [" ".join(a) for a in _events(lines, "ANSWERED") if a[2:4] == ("GET", "/v1/trips")]
    control()
    assert_locked_screen(t, f"in-flight {how}")
    assert "Session ended" in st, st
    assert not rej["private_after"], rej
    late = rej["rejection_at"] and any(a.split()[0] > rej["rejection_at"] and a.split()[1] == "200" for a in trips_answer)
    # recover for the next step
    g.ensure_verified(d)
    record(f"closure-d-inflight-{how}", "PASS" if late else "PASS-NO-OVERLAP", ev,
           json.dumps({"status": st, "list": online_list_state(t), "trips_arrived": trips_arrive, "trips_answered": trips_answer,
                       "rejection": rej, "late_200_after_rejection": bool(late)}))  # fmt: skip


def step_closure_d_inflight_cold(d: Device) -> None:
    inflight(d, "cold")


def step_closure_d_inflight_pull(d: Device) -> None:
    inflight(d, "pull")


# --- WP-PROVIDERS-INTEGRATION: native acceptance of the integrated branch (AI provider + OIDC seams) -----------------
# Run with --out docs/acceptance/providers-integration --proxy-log <fault_proxy stdout>, one --step at a time. The
# operator restarts the isolated API (127.0.0.1:8013) with AI_PROVIDER=disabled / mock before prov_ai_disabled /
# prov_ai_mock. Every prov step saves a uiautomator dump (<NN>-<name>.xml) next to each screenshot.
AI_OFF_TEXT = "AI assistant is turned off on this server. The rule-based editor still works."
MOCK_AI_LINE = "AI assistant: the built-in test assistant"
FORBIDDEN_PORTS = {8081: "Metro", 8000: "owner API"}


def pshot(d: Device, name: str, ev: list[str]) -> str:
    """Screenshot plus the uiautomator XML of the same screen (same number and name)."""
    png = d.screenshot(name)
    ev.append(png.name)
    xml = ""
    for _ in range(4):
        d.shell("rm -f /sdcard/ui.xml", check=False)
        d.shell("uiautomator dump /sdcard/ui.xml 2>&1", check=False, timeout=45)
        xml = d.shell("cat /sdcard/ui.xml", check=False)
        if xml.strip().startswith("<?xml"):
            break
        time.sleep(2)
    p = png.with_suffix(".xml")
    p.write_text(xml, encoding="utf-8")
    ev.append(p.name)
    return xml


def app_uid(d: Device) -> str | None:
    m = re.search(r"uid:(\d+)", d.shell(f"cmd package list packages -U {PKG}", check=False))
    return m.group(1) if m else None


def app_sockets(d: Device) -> list[dict]:
    """The app uid's TCP sockets from the guest's /proc/net/tcp{,6}: remote port and address (hex as in /proc)."""
    uid = app_uid(d)
    out = []
    for f in ("tcp", "tcp6"):
        for ln in d.shell(f"cat /proc/net/{f}", check=False).splitlines()[1:]:
            c = ln.split()
            if len(c) > 7 and c[7] == uid:
                addr, port = c[2].rsplit(":", 1)
                out.append({"file": f, "remote": addr, "remote_port": int(port, 16), "state": c[3]})
    return out


def forbidden(sockets: list[dict]) -> list[dict]:
    return [s for s in sockets if s["remote_port"] in FORBIDDEN_PORTS]


def proxy_arrivals(lines: list[str]) -> list[str]:
    return [" ".join(a) for a in _events(lines, "ARRIVE")]


def read_offline_copy(d: Device) -> None:
    d.scroll_to_top()
    g.open_offline_copy_from_list(d)
    g.read_copy(d)


def step_prov_old_install(d: Device) -> None:
    """main's accepted APK (517c64f): clean install, explicit dev sign-in as A, pilot trip downloaded, readable offline."""
    ev: list[str] = []
    info = install(d, C.state["old_apk"], fresh=True)
    set_unreachable_metro_host(d)
    d.adb("logcat", "-G", "16M", check=False)
    control()
    C.state["trips"] = {"A1": publish_pilot(A, wipe=True)}
    g.C.state["trip_a"] = C.state["trips"]["A1"]
    api_as(B, "DELETE", "/v1/me")
    C.state["instance_a"] = api_as(A, "GET", "/v1/session")["server_instance_id"]  # type: ignore[index]
    save()
    start_app(d)
    g.sign_in_dev(d, A, expect="Signed in as qa-owner-a")
    download(d, "A1")
    st = status_now(d)
    pshot(d, "old-apk-verified-downloaded", ev)
    d.set_network(False)
    start_app(d)
    st_off = status_now(d)
    read_offline_copy(d)
    pshot(d, "old-apk-offline-copy-readable", ev)
    d.back()
    d.set_network(True)
    snap = snapshot(d)
    ev.append(save_db("old-apk", snap))
    C.state["old_snapshot"] = snap
    save()
    assert "Signed in as qa-owner-a" in st, st
    assert snap["offline_packages_v2"] == 1 and snap["offline_parts_v2"] == 3, snap
    assert snap["securestore_entries"]["offline_trip_keys"] == 1 and snap["securestore_entries"]["offline_binding"] == 1, snap
    record("prov-old-install", "PASS", ev, f"OLD APK ({info}); status {st!r}; offline cold start {st_off!r}, copy read "
           f"(Days 1-7, masked bookings); db={json.dumps(snap)}")  # fmt: skip


def step_prov_upgrade(d: Device) -> None:
    """`adb install -r` of the NEW APK over the old one: package, parts, key and binding survive; readable offline."""
    ev: list[str] = []
    d.force_stop()
    before = snapshot(d)
    info_before = d.shell(f"dumpsys package {PKG} | grep -E 'versionCode|lastUpdateTime|firstInstallTime' | head -4")
    info = install(d, C.state["new_apk"], fresh=False)  # -r; a different signing key fails here (UPDATE_INCOMPATIBLE)
    prefs = d.shell(f"run-as {PKG} cat shared_prefs/{PKG}_preferences.xml", check=False)
    d.set_network(False)
    start_app(d)
    time.sleep(4)
    st_off = status_now(d)
    read_offline_copy(d)
    pshot(d, "upgraded-offline-copy-readable", ev)
    d.back()
    after = snapshot(d)
    ev.append(save_db("upgrade-after", after))
    d.set_network(True)
    start_app(d)
    try:
        st_on, secs = wait_status(d, "Signed in as qa-owner-a", timeout=45)
    except DriverError:
        st_on, secs = status_now(d), -1.0
    pshot(d, "upgraded-online-cold-start", ev)
    keys = ("offline_packages_v2", "offline_parts_v2", "sealed_bytes", "user_version")
    same = {k: (before.get(k), after.get(k)) for k in keys}
    assert UNREACHABLE_METRO in prefs, prefs
    assert all(a == b for a, b in same.values()), same
    assert after["securestore_entries"]["offline_trip_keys"] == 1 and after["securestore_entries"]["offline_binding"] == 1, after
    assert "Using your saved sign-in (qa-owner-a)" in st_off, st_off
    assert "Signed in as qa-owner-a" in st_on, st_on
    record("prov-upgrade", "PASS", ev, f"before: {' '.join(info_before.split())}; after install -r: {info}; db before/after {same}; "
           f"keys/binding {after['securestore_entries']}; offline cold start {st_off!r}, copy read; online cold start "
           f"{st_on!r} after {secs:.0f}s; debug_http_host kept")  # fmt: skip


def step_prov_s1_session(d: Device) -> None:
    """1. The development test identity establishes a valid session: GET /v1/session 200 through the proxy, binding stored."""
    ev: list[str] = []
    control()
    mark = proxy_mark()
    start_app(d)
    st, secs = wait_status(d, "Signed in as qa-owner-a", timeout=45)
    text = g.full_text(d)
    pshot(d, "s1-session-verified", ev)
    lines = proxy_since(mark)
    answered = [" ".join(a) for a in _events(lines, "ANSWERED")]
    sess = [a for a in answered if a.split()[1:4] == ["200", "GET", "/v1/session"]]
    server = api_as(A, "GET", "/v1/session")
    snap = snapshot(d)
    ev.append(save_db("s1", snap))
    (C.out / "s1-server-session-as-a.json").write_text(json.dumps(server, indent=2), encoding="utf-8")
    ev.append("s1-server-session-as-a.json")
    assert sess, answered
    assert server["owner_id"] == A and server["auth_mode"] == "dev" and server["server_instance_id"] == C.state["instance_a"], server  # type: ignore[index]
    assert snap["securestore_entries"]["offline_binding"] == 1 and snap["securestore_entries"]["signed_out_marker"] == 0, snap
    assert ONLINE_CARD.search(text) and TITLE in text, "online list not shown"
    record("prov-s1-session", "PASS", ev, f"{st!r} after {secs:.0f}s; proxy {sess}; server /v1/session as A {server}; "
           f"binding entries {snap['securestore_entries']}; online card with the trip visible")  # fmt: skip


def step_prov_s2_offline(d: Device) -> None:
    """2. Network down (airplane): cold start, the downloaded trip is readable; nothing reaches the proxy."""
    ev: list[str] = []
    mark = proxy_mark()
    d.set_network(False)
    start_app(d)
    time.sleep(10)
    st = status_now(d)
    read_offline_copy(d)
    pshot(d, "s2-offline-copy-readable", ev)
    d.back()
    arrived = proxy_arrivals(proxy_since(mark))
    d.set_network(True)
    assert "Using your saved sign-in (qa-owner-a)" in st, st
    assert not arrived, arrived
    record("prov-s2-offline", "PASS", ev, f"airplane mode: {st!r}; copy read (Days 1-7, private bookings, masked confirmation); "
           f"proxy arrivals during the step: {arrived}")  # fmt: skip


def step_prov_s3_no_metro(d: Device) -> None:
    """3. Cold restart without Metro: debug_http_host unreachable, offline copy readable, no socket to :8081/:8000."""
    ev: list[str] = []
    prefs = d.shell(f"run-as {PKG} cat shared_prefs/{PKG}_preferences.xml", check=False)
    d.adb("logcat", "-c", check=False)
    d.set_network(False)
    start_app(d)
    time.sleep(6)
    socks_off = app_sockets(d)
    read_offline_copy(d)
    pshot(d, "s3-cold-start-no-metro-offline-readable", ev)
    d.back()
    d.set_network(True)
    start_app(d)
    time.sleep(10)
    socks_on = app_sockets(d)
    st = status_now(d)
    pshot(d, "s3-cold-start-no-metro-online", ev)
    log = d.adb("logcat", "-d", "-v", "time", timeout=120, check=False)
    # Only evidence from THIS emulator (emulator-5556) and THIS app: the owner's Metro on the host's :8081 keeps running
    # and is never queried or touched. Bridgeless ReactHost always logs the fixed line "Calling
    # DevSupportManagerBase.onNewReactContextCreated" (also with developer support off), so that lifecycle line is not
    # packager evidence; bundle loading from a dev server is (BundleDownloader, "Loading from", packager status, :8081).
    lifecycle = re.compile(r"Calling DevSupportManagerBase\.onNewReactContextCreated")
    packager = [
        ln for ln in log.splitlines()
        if re.search(r"BundleDownloader|Loading from|PackagerStatus|packager-status|DevServerHelper|:8081\b", ln)
        and not lifecycle.search(ln)
    ]  # fmt: skip
    reverse = d.adb("reverse", "--list", check=False).strip()  # adb -s emulator-5556: this emulator's reverse rules only
    (C.out / "s3-logcat-packager-lines.txt").write_text("\n".join(packager) + "\n", encoding="utf-8")
    (C.out / "s3-app-sockets.json").write_text(
        json.dumps({"offline": socks_off, "online": socks_on, "adb_reverse": reverse}, indent=2), encoding="utf-8"
    )
    ev += ["s3-logcat-packager-lines.txt", "s3-app-sockets.json"]
    bad = forbidden(socks_off + socks_on)
    assert UNREACHABLE_METRO in prefs, prefs
    assert not packager, packager[:5]
    assert "8081" not in reverse and "8000" not in reverse, reverse
    assert not bad, bad
    assert {s["remote_port"] for s in socks_on} <= {8012}, socks_on
    record("prov-s3-no-metro", "PASS", ev, f"debug_http_host={UNREACHABLE_METRO}; offline cold start readable; online cold start "
           f"{st!r}; app sockets offline {socks_off}, online {socks_on}; adb reverse (emulator-5556) {reverse!r}; "
           f"logcat bundle-loading lines 0")  # fmt: skip


def step_prov_s4_signout(d: Device) -> None:
    """4. Sign-out locks the package: generic locked card, no decrypted content; copy and key kept."""
    ev: list[str] = []
    control()
    start_app(d)
    g.ensure_verified(d)
    g.tap_account_button(d, "^Sign out$")
    st, _ = wait_status(d, "Signed out.", timeout=30)
    text = g.full_text(d)
    pshot(d, "s4-signed-out-locked-list", ev)
    tid = C.state["trips"]["A1"]
    d.launch(f"tripcompanion://trip/{tid}/offline")
    time.sleep(5)
    deep = d.screen_text()
    pshot(d, "s4-signed-out-deeplink-offline", ev)
    d.back()
    snap = snapshot(d)
    ev.append(save_db("s4", snap))
    g.assert_no_private_a(text, "list after sign-out")
    g.assert_no_private_a(deep, "offline deep link after sign-out")
    assert LOCKED in text and f"Open offline copy: {TITLE}" not in text, "copy not shown locked"
    assert "No live conditions" not in deep, "offline copy decrypted"
    assert snap["offline_packages_v2"] == 1 and snap["securestore_entries"]["offline_trip_keys"] == 1, snap
    record("prov-s4-signout", "PASS", ev, f"{st!r}; list shows only the generic locked card; deep link /offline shows "
           f"{deep[:200]!r}; copy+key kept {json.dumps(snap)}")  # fmt: skip


def step_prov_s5_other_account(d: Device) -> None:
    """5. qa-owner-b via the development account panel cannot see A's private content."""
    ev: list[str] = []
    control()
    start_app(d)
    g.sign_in_dev(d, B, expect="Signed in as qa-owner-b")
    time.sleep(3)
    text = g.full_text(d)
    pshot(d, "s5-b-list-locked", ev)
    tid = C.state["trips"]["A1"]
    texts = [text]
    for route in (f"tripcompanion://trip/{tid}", f"tripcompanion://trip/{tid}/offline"):
        d.launch(route)
        time.sleep(6)
        texts.append(d.screen_text())
        pshot(d, "s5-b-deeplink-" + ("offline" if route.endswith("offline") else "trip"), ev)
        d.back()
    b_trips = api_as(B, "GET", "/v1/trips")
    try:
        b_get_a = api_as(B, "GET", f"/v1/trips/{tid}")
        b_get_a_result = f"200 {str(b_get_a)[:80]}"
    except AssertionError as e:
        b_get_a_result = str(e)[:160]
    snap = snapshot(d)
    ev.append(save_db("s5", snap))
    for i, t in enumerate(texts):
        g.assert_no_private_a(t, f"as B screen {i}", also_owner=True)
        assert "No live conditions" not in t, "A's copy decrypted for B"
    assert LOCKED in text and not ONLINE_CARD.search(text), "B sees an online trip card or no locked card"
    assert b_trips == [], b_trips
    assert b_get_a_result.startswith("GET") and ("404" in b_get_a_result or "403" in b_get_a_result), b_get_a_result
    assert snap["offline_packages_v2"] == 1 and snap["securestore_entries"]["offline_trip_keys"] == 1, snap
    record("prov-s5-other-account", "PASS", ev, f"Signed in as qa-owner-b; list: generic locked card only, no A title/dates/"
           f"id/bookings/owner; deep links locked; server: B's trips {b_trips}, B GET A's trip -> {b_get_a_result}; db={json.dumps(snap)}")  # fmt: skip


def step_prov_s6_back_to_a(d: Device) -> None:
    """6. Signing back in as qa-owner-a restores legitimate access."""
    ev: list[str] = []
    control()
    start_app(d)
    g.sign_in_dev(d, A, expect="Signed in as qa-owner-a")
    time.sleep(3)
    text = g.full_text(d)
    pshot(d, "s6-a-back-list", ev)
    read_offline_copy(d)
    pshot(d, "s6-a-copy-readable", ev)
    d.back()
    assert f"Open offline copy: {TITLE}" in text and ONLINE_CARD.search(text), "A's list not restored"
    record("prov-s6-back-to-a", "PASS", ev, "Signed in as qa-owner-a; online card and readable offline copy; copy read (Days 1-7)")


def step_prov_s7_reject(d: Device) -> None:
    """7. Authoritative rejection (proxy: GET /v1/session -> 401 UNAUTHENTICATED) locks but preserves copy and key;
    the private online data is locked (no private request after the rejection). Recovery by explicit sign-in."""
    ev: list[str] = []
    session_only_rejection(d, 401, "UNAUTHENTICATED", "s7-401")
    control()
    start_app(d)
    st_before = status_now(d)
    g.ensure_verified(d)
    ok = readable(d)
    pshot(d, "s7-recovered-by-explicit-sign-in", ev)
    assert "Session ended" in st_before and ok, (st_before, ok)
    record("prov-s7-reject", "PASS", ev, f"see closure-s7-401 for the locked phase; after the rule was removed a cold start "
           f"still said {st_before!r}; explicit Sign in -> readable")  # fmt: skip


def draft_for_ai(tid: str) -> str:
    trip = api_as(A, "GET", f"/v1/trips/{tid}")
    drafts = trip.get("open_draft_ids") or []  # type: ignore[union-attr]
    if drafts:
        return drafts[-1]
    return api_as(A, "POST", f"/v1/trips/{tid}/versions", {"base_version_id": trip["published_version_id"]})["id"]  # type: ignore[index]


def ai_radio_states(xml: str) -> list[dict]:
    import xml.etree.ElementTree as ET

    out = []
    if xml.strip().startswith("<?xml"):
        for n in ET.fromstring(xml[xml.index("<?xml"):]).iter("node"):
            if "AI assistant" in (n.get("content-desc") or "", n.get("text") or ""):
                out.append({k: n.get(k) for k in ("text", "content-desc", "enabled", "clickable", "checked", "selected")})
    return out


def ai_step(d: Device, mode: str) -> None:
    ev: list[str] = []
    control()
    meta = api_as(A, "GET", "/v1/meta/ai")
    (C.out / f"ai-{mode}-meta.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
    ev.append(f"ai-{mode}-meta.json")
    tid = C.state["trips"]["A1"]
    vid = draft_for_ai(tid)
    C.state["draft_vid"] = vid
    save()
    start_app(d)
    g.ensure_verified(d)
    d.launch(f"tripcompanion://trip/{tid}/draft/{vid}")
    d.wait_for(r"Rule-based \(no AI\)", timeout=60)
    p3.scroll_to(d, r"Rule-based \(no AI\)")
    d.scroll()  # bring the explanatory line below the radios into view
    if not d.find("^AI assistant$"):
        d.scroll(down=False)
    text = d.screen_text()
    xml = pshot(d, f"ai-{mode}-draft-screen", ev)
    radios = ai_radio_states(xml)
    tapped = ""
    if mode == "disabled":
        n = d.find("^AI assistant$")
        if n:
            d.shell(f"input tap {n.center[0]} {n.center[1]}")
            time.sleep(1.5)
            tapped = d.screen_text()
            pshot(d, "ai-disabled-after-tap-ai-option", ev)
    d.back()
    notes = {"meta": meta, "radios": radios, "draft": vid}
    if mode == "disabled":
        assert meta["status"] == "disabled", meta  # type: ignore[index]
        assert AI_OFF_TEXT in text, text
        assert "AI assistant:" not in text, text
        assert any(r["enabled"] == "false" for r in radios if (r["content-desc"] or r["text"]) == "AI assistant"), radios
        assert "needs your permission" not in tapped, "the disabled AI option was selectable"
    else:
        assert meta["status"] == "available" and "built-in test assistant" in (meta["display_name"] or ""), meta  # type: ignore[index]
        assert MOCK_AI_LINE in text, text
        assert AI_OFF_TEXT not in text, text
        assert all(r["enabled"] == "true" for r in radios if (r["content-desc"] or r["text"]) == "AI assistant"), radios
    line = next((ln for ln in text.splitlines() if ln.startswith("AI assistant") and ln != "AI assistant"), "")
    record(f"prov-ai-{mode}", "PASS", ev, f"/v1/meta/ai {json.dumps(meta)}; draft screen line {line!r}; AI radio nodes {radios}" +
           (f"; after tapping the disabled AI option the permission banner is absent" if mode == "disabled" else ""))  # fmt: skip


def step_prov_ai_disabled(d: Device) -> None:
    ai_step(d, "disabled")


def step_prov_ai_mock(d: Device) -> None:
    ai_step(d, "mock")


def step_prov_prod(d: Device) -> None:
    """9. Production build (no OIDC): clean install; no sign-in, no development controls, no private access."""
    ev: list[str] = []
    mark = proxy_mark()
    info = install(d, C.state["prod_apk"], fresh=True)
    d.force_stop()
    d.launch()
    d.wait_for("Your trips|Account", timeout=90)
    time.sleep(12)
    text = g.full_text(d)
    pshot(d, "prod-fresh-install-list", ev)
    p3.scroll_to(d, "^Account$")
    st = status_now(d)
    pshot(d, "prod-account-panel", ev)
    signin_msg = ""
    n = next((x for x in d.nodes() if x.text == "Sign in" or x.desc == "Sign in"), None)
    if n:
        d.shell(f"input tap {n.center[0]} {n.center[1]}")
        time.sleep(4)
        after = d.screen_text()
        signin_msg = "\n".join(ln for ln in after.splitlines() if ln not in text.splitlines())[:400]
        pshot(d, "prod-after-sign-in-tap", ev)
    tid = C.state["trips"]["A1"]
    d.launch(f"tripcompanion://trip/{tid}")
    time.sleep(8)
    deep = d.screen_text()
    pshot(d, "prod-deeplink-trip", ev)
    socks = app_sockets(d)
    arrived = proxy_arrivals(proxy_since(mark))
    snap = g.db_state(d)
    ev.append(save_db("prod", snap))
    for t in (text, deep):
        g.assert_no_private_a(t, "production build", also_owner=True)
        for dev_only in ("Development user id", "Sign in as this development user", "Simulate rejection", "Expire session"):
            assert dev_only not in t, f"development control in a production build: {dev_only}"
    assert "Signed out." in st, st
    assert "Signed in as" not in text + deep, "a production build is signed in"
    assert not arrived, f"the production build reached the test proxy: {arrived}"
    assert {s["remote_port"] for s in socks} <= {8443}, socks
    record("prov-prod", "PASS", ev, f"clean install ({info}); status {st!r}; Sign in tap -> {signin_msg!r}; deep link to A's trip "
           f"-> {deep[:200]!r}; proxy arrivals {arrived}; app sockets {socks}; secure store {snap['securestore_entries']}")  # fmt: skip


STEPS_PROV = {
    "prov_old_install": step_prov_old_install, "prov_upgrade": step_prov_upgrade, "prov_s1_session": step_prov_s1_session,
    "prov_s2_offline": step_prov_s2_offline, "prov_s3_no_metro": step_prov_s3_no_metro,
    "prov_s4_signout": step_prov_s4_signout, "prov_s5_other_account": step_prov_s5_other_account,
    "prov_s6_back_to_a": step_prov_s6_back_to_a, "prov_s7_reject": step_prov_s7_reject,
    "prov_ai_disabled": step_prov_ai_disabled, "prov_ai_mock": step_prov_ai_mock, "prov_prod": step_prov_prod,
}  # fmt: skip


STEPS_CLOSURE = {
    "closure_install": step_closure_install, "closure_a": step_closure_a, "closure_b": step_closure_b,
    "closure_c": step_closure_c, "closure_d": step_closure_d, "closure_e": step_closure_e, "closure_f": step_closure_f,
    "closure_d_inflight_cold": step_closure_d_inflight_cold, "closure_d_inflight_pull": step_closure_d_inflight_pull,
}  # fmt: skip


STEPS = {
    "n5_old": step_n5_old, "n5_legacy_fixture": step_n5_legacy_fixture, "n5_upgrade": step_n5_upgrade,
    "n5_recover": step_n5_recover, "d1": step_d1, "d1_no_metro": step_d1_no_metro, "d2_setup": step_d2_setup,
    "d2_online": step_d2_online, "d2_backend_down": step_d2_backend_down, "d2_network_down": step_d2_network_down,
    "d2_slow": step_d2_slow, "d2_401": step_d2_401, "d2_403": step_d2_403, "d2_403_permission": step_d2_403_permission,
    "n1": step_n1, "n2": step_n2, "n3": step_n3, "n4": step_n4, "talkback": step_talkback,
}  # fmt: skip


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--serial", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--control", required=True)
    ap.add_argument("--step", required=True, choices=[*STEPS, *STEPS_CLOSURE, *STEPS_PROV, "db"])
    ap.add_argument("--proxy-log", help="fault_proxy.py stdout file (closure steps read request order from it)")
    ap.add_argument("--suffix", default="", help="closure_e/closure_f: suffix for records and files (e.g. -c403)")
    ap.add_argument("--old-apk")
    ap.add_argument("--new-apk")
    ap.add_argument("--prod-apk", help="prov_prod: the production-variant APK (no OIDC, no development sign-in)")
    a = ap.parse_args()
    if a.serial == "emulator-5554" or not a.serial.startswith("emulator-"):
        raise SystemExit("isolated emulators only (never emulator-5554)")
    C.out, C.control = Path(a.out), Path(a.control)
    C.out.mkdir(parents=True, exist_ok=True)
    C.state = json.loads((C.out / "state.json").read_text(encoding="utf-8")) if (C.out / "state.json").exists() else {}
    C.results = json.loads((C.out / "results.json").read_text(encoding="utf-8")) if (C.out / "results.json").exists() else {}
    if a.old_apk:
        C.state["old_apk"] = a.old_apk
    if a.new_apk:
        C.state["new_apk"] = a.new_apk
    if a.prod_apk:
        C.state["prod_apk"] = a.prod_apk
    g.C.out, g.C.state, g.C.results, g.C.control = C.out, {"trip_a": C.state.get("trips", {}).get("A1", "")}, {}, C.control
    global PROXY_LOG, SUFFIX
    PROXY_LOG = Path(a.proxy_log) if a.proxy_log else None
    SUFFIX = a.suffix
    d = Device(a.serial, C.out)
    steps_log = C.out / "steps.log"
    shots = sorted(C.out.glob("[0-9][0-9]-*.png"))
    d.step = int(shots[-1].name[:2]) if shots else 0
    try:
        if a.step == "db":
            print(json.dumps(snapshot(d), indent=2))
            return 0
        per_step = PROXY_LOG is not None  # closure runs: app logcat and proxy lines for every step
        if per_step:
            d.adb("logcat", "-c", check=False)
            step_mark = proxy_mark()
            d.note(f"step {a.step}{SUFFIX} start; proxy log line {step_mark}")
        try:
            {**STEPS, **STEPS_CLOSURE, **STEPS_PROV}[a.step](d)
        finally:
            if per_step:
                d.note(f"logcat saved: {save_logcat(d, a.step + SUFFIX)}; proxy saved: "
                       f"{write_proxy_excerpt('step-' + a.step + SUFFIX, proxy_since(step_mark))}")
        g.C.state["trip_a"] = C.state.get("trips", {}).get("A1", "")
        print(f"STEP {a.step}: PASS")
        return 0
    except Exception as e:  # noqa: BLE001
        d.screenshot(f"FAIL-{a.step}")
        d.note(traceback.format_exc())
        C.results.setdefault("driver_attempts", []).append({"step": a.step, "error": f"{type(e).__name__}: {e}"[:600], "at": time.strftime("%H:%M:%S")})
        save()
        print(f"STEP {a.step}: FAIL {type(e).__name__}: {e}")
        return 1
    finally:
        with steps_log.open("a", encoding="utf-8") as f:
            f.write("\n".join(d.log) + "\n")


if __name__ == "__main__":
    sys.exit(main())
