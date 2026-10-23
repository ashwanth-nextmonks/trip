"""Minimal Android UI driver over adb + uiautomator (stdlib only). Used by the emulator smoke and offline tests.

Elements are found by visible text or accessibility label (React Native maps accessibilityLabel to
content-desc). Every step can save a screenshot; logcat is captured per run. Never places calls: the SOS check
stops at the dialer's pre-filled number and backs out.
"""

from __future__ import annotations

import os
import re
import subprocess
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path

ADB = os.environ.get("ADB") or str(Path(os.environ.get("LOCALAPPDATA", "")) / "Android/Sdk/platform-tools/adb.exe")
PACKAGE = "com.example.aitripcompanion"


class DriverError(AssertionError):
    pass


@dataclass
class Node:
    text: str
    desc: str
    clickable: bool
    bounds: tuple[int, int, int, int]

    @property
    def center(self) -> tuple[int, int]:
        x1, y1, x2, y2 = self.bounds
        return (x1 + x2) // 2, (y1 + y2) // 2


class Device:
    def __init__(self, serial: str, out_dir: Path) -> None:
        self.serial, self.out = serial, out_dir
        self.out.mkdir(parents=True, exist_ok=True)
        self.step = 0
        self.log: list[str] = []

    # --- adb ---------------------------------------------------------------------------------------------
    def adb(self, *args: str, timeout: int = 60, check: bool = True) -> str:
        r = subprocess.run([ADB, "-s", self.serial, *args], check=False, capture_output=True, timeout=timeout)
        out = r.stdout.decode("utf-8", "replace")
        if check and r.returncode != 0:
            raise DriverError(f"adb {' '.join(args)} failed: {r.stderr.decode('utf-8', 'replace')[:400]}")
        return out

    def shell(self, cmd: str, timeout: int = 60, check: bool = True) -> str:
        return self.adb("shell", cmd, timeout=timeout, check=check)

    def note(self, msg: str) -> None:
        line = f"[{time.strftime('%H:%M:%S')}] {msg}"
        self.log.append(line)
        print(line, flush=True)

    # --- app lifecycle --------------------------------------------------------------------------------------
    def force_stop(self) -> None:
        self.shell(f"am force-stop {PACKAGE}")

    def launch(self, url: str | None = None) -> None:
        if url:
            self.shell(f"am start -W -a android.intent.action.VIEW -d '{url}' {PACKAGE}")
        else:
            self.shell(f"monkey -p {PACKAGE} -c android.intent.category.LAUNCHER 1")

    def set_network(self, online: bool) -> None:
        """Airplane mode cuts every emulator network path, including the host loopback alias 10.0.2.2."""
        self.shell(f"cmd connectivity airplane-mode {'disable' if online else 'enable'}")
        time.sleep(3)

    # --- UI -----------------------------------------------------------------------------------------------
    def nodes(self) -> list[Node]:
        xml = ""
        for _ in range(8):  # a dump fails while an activity is starting; give it time
            try:  # a dump of a long, busy screen can stall; retry instead of failing the step
                # Remove the previous dump first: a failed dump would otherwise return the LAST screen's stale XML.
                self.shell("rm -f /sdcard/ui.xml", check=False)
                msg = self.shell("uiautomator dump /sdcard/ui.xml 2>&1", check=False, timeout=45)
                xml = self.shell("cat /sdcard/ui.xml", check=False)
                if not xml.strip().startswith("<?xml"):
                    self.note(f"uiautomator dump failed: {msg.strip()[:120]}")
            except subprocess.TimeoutExpired:
                self.note("uiautomator dump timed out; retrying")
                continue
            if xml.strip().startswith("<?xml"):
                break
            time.sleep(3)
        else:
            raise DriverError("uiautomator dump failed")
        out = []
        for n in ET.fromstring(xml[xml.index("<?xml") :]).iter("node"):
            m = re.match(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]", n.get("bounds", ""))
            if not m:
                continue
            b = tuple(int(v) for v in m.groups())
            out.append(Node(n.get("text", ""), n.get("content-desc", ""), n.get("clickable") == "true", b))  # type: ignore[arg-type]
        return out

    def find(self, pattern: str, *, exact: bool = False) -> Node | None:
        rx = re.compile(pattern if not exact else f"^{re.escape(pattern)}$", re.IGNORECASE | re.DOTALL)
        for n in self.nodes():
            if (n.text and rx.search(n.text)) or (n.desc and rx.search(n.desc)):
                return n
        return None

    def screen_text(self) -> str:
        return "\n".join(t for n in self.nodes() for t in (n.text, n.desc) if t)

    def wait_for(self, pattern: str, timeout: float = 30, *, exact: bool = False) -> Node:
        end = time.time() + timeout
        while time.time() < end:
            n = self.find(pattern, exact=exact)
            if n:
                return n
            time.sleep(1)
        self.screenshot(f"MISSING-{re.sub(r'[^A-Za-z0-9]+', '_', pattern)[:40]}")
        raise DriverError(f"not found within {timeout}s: {pattern!r}")

    def absent(self, pattern: str) -> bool:
        return self.find(pattern) is None

    def tap(self, pattern: str, timeout: float = 30, *, exact: bool = False, scroll: bool = True) -> None:
        end = time.time() + timeout
        while time.time() < end:
            n = self.find(pattern, exact=exact)
            if n:
                self.shell(f"input tap {n.center[0]} {n.center[1]}")
                self.note(f"tap {pattern!r}")
                time.sleep(1.2)
                return
            if scroll:
                self.scroll()
            else:
                time.sleep(1)
        self.screenshot(f"MISSING-{re.sub(r'[^A-Za-z0-9]+', '_', pattern)[:40]}")
        raise DriverError(f"cannot tap, not found: {pattern!r}")

    def dismiss_dev_menu(self) -> bool:
        """The Expo dev-client menu (development builds only) can cover the app after a launch or reload."""
        for _ in range(3):
            nodes = self.nodes()
            if not any(n.text.startswith("Runtime version") for n in nodes):
                return True
            cont = next((n for n in nodes if n.text == "Continue"), None)
            close = next((n for n in nodes if n.desc == "Close"), None)
            target = close or cont
            if target:
                self.shell(f"input tap {target.center[0]} {target.center[1]}")
                time.sleep(1.5)
        return not any(n.text.startswith("Runtime version") for n in self.nodes())

    def scroll(self, down: bool = True) -> None:
        y1, y2 = (1900, 700) if down else (700, 1900)
        self.shell(f"input swipe 540 {y1} 540 {y2} 350")
        time.sleep(0.8)

    def scroll_to_top(self) -> None:
        for _ in range(8):
            self.scroll(down=False)

    def type_text(self, text: str) -> None:
        safe = text.replace(" ", "%s").replace("'", "")
        self.shell(f"input text '{safe}'")
        time.sleep(0.5)

    def back(self) -> None:
        self.shell("input keyevent KEYCODE_BACK")
        time.sleep(1)

    def screenshot(self, name: str) -> Path:
        self.step += 1
        path = self.out / f"{self.step:02d}-{name}.png"
        cmd = [ADB, "-s", self.serial, "exec-out", "screencap", "-p"]
        data = subprocess.run(cmd, check=False, capture_output=True, timeout=60).stdout
        path.write_bytes(data)
        self.note(f"screenshot {path.name}")
        return path

    def logcat_start(self) -> None:
        self.adb("logcat", "-c", check=False)

    def logcat_save(self, name: str = "logcat.txt") -> Path:
        path = self.out / name
        path.write_text(self.adb("logcat", "-d", "-v", "time", timeout=120, check=False), encoding="utf-8")
        return path

    def save_log(self) -> None:
        (self.out / "steps.log").write_text("\n".join(self.log) + "\n", encoding="utf-8")
