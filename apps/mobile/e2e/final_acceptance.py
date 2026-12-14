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
    ap.add_argument("--step", required=True, choices=[*STEPS, "db"])
    ap.add_argument("--old-apk")
    ap.add_argument("--new-apk")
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
    g.C.out, g.C.state, g.C.results, g.C.control = C.out, {"trip_a": C.state.get("trips", {}).get("A1", "")}, {}, C.control
    d = Device(a.serial, C.out)
    steps_log = C.out / "steps.log"
    shots = sorted(C.out.glob("[0-9][0-9]-*.png"))
    d.step = int(shots[-1].name[:2]) if shots else 0
    try:
        if a.step == "db":
            print(json.dumps(snapshot(d), indent=2))
            return 0
        STEPS[a.step](d)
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
