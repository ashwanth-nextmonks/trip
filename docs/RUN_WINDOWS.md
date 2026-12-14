# Running AI Trip Companion on Windows (VS Code)

Tested on Windows 11 with Python 3.11.9, Node 24.14.0 and npm 11.16.0 (2026-10-13). Commands are for **PowerShell** in the VS Code terminal (``Ctrl+` ``). Nothing here deploys anything or contacts external services beyond package downloads.

## 0. Prerequisites (one time)
| Tool | Why | Check |
|---|---|---|
| Git | source control | `git --version` |
| Python 3.11+ | API | `py -3.11 --version` |
| Node.js LTS (22 or 24) | Expo / Metro | `node --version` |
| VS Code + extensions "Python" and "ESLint" | editing, interpreter selection | — |
| Android Studio (only for the emulator) | Android Virtual Device | `adb --version` after setup |

Open the repo: **File → Open Folder… → `C:\co-pilot\trip`**. When asked, select the interpreter `services\api\.venv\Scripts\python.exe` (**Ctrl+Shift+P → Python: Select Interpreter**).

## 1. Backend API (terminal 1)
```powershell
cd C:\co-pilot\trip\services\api
py -3.11 -m venv .venv                      # first time only
.\.venv\Scripts\python -m pip install -r requirements-dev.txt   # first time / after requirement changes

$env:APP_ENV = "development"                # REQUIRED: dev header auth is refused otherwise
$env:DATABASE_URL = "sqlite:///./trip_dev.db"
.\.venv\Scripts\alembic upgrade head        # creates/updates the local database (revisions 0001-0007)
.\.venv\Scripts\python scripts\seed_places.py   # pilot place catalog (idempotent)
.\.venv\Scripts\python scripts\reindex_search.py --check   # search index consistent with the catalog (exit 0)
.\.venv\Scripts\uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
```
- Check it from the PC: open `http://127.0.0.1:8000/health`. Interactive docs: `http://127.0.0.1:8000/docs` (development only).
- Keep `--host 127.0.0.1`: the API uses development header auth (anyone who can reach it can act as any user). The emulator still reaches it as `10.0.2.2` (the emulator's alias for the PC's loopback), and a USB phone reaches it through `adb reverse` (see docs/PHONE_PILOT.md). Binding `0.0.0.0` exposes it to your whole network; section 2 is the discouraged exception.
- The `$env:` variables only last for that terminal session. Set them again in every new terminal.

**AI and sign-in providers (ADR 0005).** Defaults need no extra variables: `AI_PROVIDER=mock` (built-in, no third party; development/test only, the default elsewhere is `disabled` and `mock` is refused) and `AUTH_MODE=dev`. Useful local variations:
```powershell
$env:AI_PROVIDER = "disabled"               # AI off; the rule-based editor still works; /v1/meta/ai says "disabled"
$env:AI_MONTHLY_TOKEN_CAP = "0"             # AI off by budget; /v1/meta/ai says "budget_exhausted"
$env:AI_USER_REQUESTS_PER_MINUTE = "6"      # per-user limit; the 7th request in 60 s gets 429 AI_RATE_LIMITED
```
- Switching `AI_PROVIDER` makes every user grant AI consent again (the consent text names the provider).
- `AUTH_MODE=oidc` needs `OIDC_ISSUER`, `OIDC_AUDIENCE` and `OIDC_JWKS_URL`. No sign-in provider is chosen yet, so in this mode every request gets 503 `AUTH_UNAVAILABLE` (fails closed). Keep `dev` locally.
- After pulling this change, run `alembic upgrade head` before restarting uvicorn: revision 0007 adds the `ai_usage` table and provider columns on consents.
- Never put `AI_API_KEY` in `apps/mobile/.env`: only `EXPO_PUBLIC_*` values reach the app, and they are public. The mobile sign-in mode is `EXPO_PUBLIC_AUTH_MODE` (`dev` for development builds).

**Optional end-to-end check against the running API** (terminal 3, with the API running):
```powershell
cd C:\co-pilot\trip\services\api
.\.venv\Scripts\python scripts\demo_e2e.py run --base http://127.0.0.1:8000 --state demo_state.json
# restart the API (Ctrl+C in terminal 1, start it again), then:
.\.venv\Scripts\python scripts\demo_e2e.py verify --base http://127.0.0.1:8000 --state demo_state.json
```
This imports the pilot trip as the `e2e-demo-traveler` dev user. It publishes a demo version, using **demo inputs** for timezones and acknowledgements.

## 2. Make the API reachable on your LAN (discouraged: prefer USB, see docs/PHONE_PILOT.md)
This exposes the development-auth API to every device on the network. Use it only on a trusted private network, and only if USB is not possible.
1. **Find your PC's LAN IP:** run `ipconfig` and use the **IPv4 Address** of the Wi-Fi or Ethernet adapter you're connected through (for example `192.168.1.50`). Ignore `vEthernet (WSL/Hyper-V)` adapters.
2. **Same network:** the phone and PC must be on the same Wi-Fi. Guest networks with client isolation block this.
3. **Private network profile:** Windows **Settings → Network & internet → Wi-Fi → (network) → Network profile type: Private**.
4. **Firewall:** allow inbound TCP 8000 on private networks. Run this once in an **Administrator** PowerShell:
   ```powershell
   New-NetFirewallRule -DisplayName "Trip API 8000 (dev)" -Direction Inbound -Protocol TCP -LocalPort 8000 -Action Allow -Profile Private
   ```
   Windows may also prompt for `node.exe` (Metro, port 8081) the first time you run Expo. Allow it on **Private** networks only.
5. **Test from the phone's browser:** `http://192.168.1.50:8000/health` should return JSON. If it doesn't, the app won't work either.

## 3. Mobile app (terminal 2)
```powershell
cd C:\co-pilot\trip\apps\mobile
npm ci                                       # first time / after package changes
Copy-Item .env.example .env                   # first time; then edit .env
```
Set `EXPO_PUBLIC_API_URL` in `apps\mobile\.env`:

| Where the app runs | `EXPO_PUBLIC_API_URL` |
|---|---|
| Android **emulator** on this PC | `http://10.0.2.2:8000` (the emulator's alias for the host PC) |
| **Physical Android phone** | `http://<your LAN IP>:8000`, e.g. `http://192.168.1.50:8000` |
| Never on a device | `http://localhost:8000` (that is the phone itself) |

After changing `.env`, restart Expo with a cleared cache: `npx expo start -c`.

**Security:** only `EXPO_PUBLIC_*` values belong in `.env`, and they are bundled into the app. Never put API keys or database URLs there. Non-development builds refuse plain `http://` addresses by design.

### 3a. Android emulator with a development build (recommended)
Toolchain this project needs (from Expo SDK 54 / React Native 0.81, checked 2026-10-21 in `node_modules` and the SDK 54 Android template):

| Item | Required | Found on the dev PC (2026-10-21) |
|---|---|---|
| JDK | **17** (Gradle 8.14.3 runs on JDK 17–24) | Microsoft OpenJDK **17.0.20** installed 2026-10-22 (`winget`), with `JAVA_HOME` set. Android Studio's bundled JDK 25 does not work |
| Android SDK Platform | 36 (`compileSdk`/`targetSdk` 36, `minSdk` 24) | android-36 installed |
| Build-Tools | 36.0.0 | installed |
| NDK | 27.1.12297006 (Gradle downloads it on the first build if missing) | downloaded by the first build (2026-10-22) |
| System image / AVD | any x86_64 Google APIs image | `Pixel_9`, `Pixel_9_dev`, `Pixel_9_admin` (Android 37.1, x86_64, 16 KB pages) |

**One-time setup (PowerShell, normal user):**
```powershell
winget install --id Microsoft.OpenJDK.17 -e        # or Azul Zulu 17; any JDK 17 works
# Point the build at JDK 17 and the SDK (user scope; open a NEW terminal afterwards)
$jdk = (Get-ChildItem "C:\Program Files\Microsoft" -Directory -Filter "jdk-17*" | Select-Object -First 1).FullName
[Environment]::SetEnvironmentVariable("JAVA_HOME", $jdk, "User")
[Environment]::SetEnvironmentVariable("ANDROID_HOME", "$env:LOCALAPPDATA\Android\Sdk", "User")
$p = [Environment]::GetEnvironmentVariable("Path", "User")
[Environment]::SetEnvironmentVariable("Path", "$p;$env:LOCALAPPDATA\Android\Sdk\platform-tools;$env:LOCALAPPDATA\Android\Sdk\emulator", "User")
```
In the new terminal, check: `java -version` (must say 17), `adb --version`, `emulator -list-avds`.

**Every session (three terminals):**
1. **Terminal 1, API:** run section 1 exactly (`--host 127.0.0.1`).
2. **Terminal 2, emulator:**
   ```powershell
   emulator -avd Pixel_9_dev        # or start it from Android Studio > Device Manager
   adb devices                      # wait until it lists emulator-5554  device
   ```
3. **Terminal 3, app.** Set `apps\mobile\.env` to:
   ```
   EXPO_PUBLIC_API_URL=http://10.0.2.2:8000
   EXPO_PUBLIC_DEV_USER=dev-traveler
   ```
   `10.0.2.2` is the emulator's address for your PC. Alternatively, run `adb reverse tcp:8000 tcp:8000` and use `http://127.0.0.1:8000`; that also works for a USB-connected phone. Then:
   ```powershell
   cd C:\co-pilot\trip\apps\mobile
   npx expo run:android             # first time: generates android/ (git-ignored), builds and installs the debug app
   ```
   The first build downloads Gradle 8.14.3 and the NDK and takes about 10–20 minutes. Later, when only JavaScript changed:
   ```powershell
   npx expo start -c                # dev-client mode (the default here); press  a  to open on the emulator
   ```
   Rebuild with `npx expo run:android` after native changes: `app.json` plugins, a new native module, or an Expo SDK change.

Plain `http://` works only because the **debug** build's manifest allows cleartext traffic (Expo SDK 54 template, `app/src/debug/AndroidManifest.xml`). Preview and production builds refuse non-https API URLs by design.

**Smoke test on the emulator (record the results, don't assume them):**
1. The trip list loads with no "Cannot reach the trip server" banner. Importing the pilot trip works.
2. Opening a trip shows "Unknown" travel times and lists the publish blockers.
3. **SOS** opens a confirmation, and **Open dialer** shows the dialer with 911 pre-filled. Do **not** place the call.
4. A crafted deep link is refused:
   ```powershell
   adb shell am start -W -a android.intent.action.VIEW -d "tripcompanion://trip/..%2F..%2Fme%2Fdashboard"
   ```
   Expected: "Link not recognised", and no request appears in the API log.
5. Turn on airplane mode in the emulator: the app shows the read-only offline copy.

**Done on this PC on 2026-10-22:** first build 15 minutes (later builds under 1 minute); installed and tested on `Pixel_9`, `Pixel_9_dev` and `Pixel_9_admin` (Android 17). Results and screenshots are in `docs/acceptance/android/`. Results from an emulator are not evidence for physical-device behaviour (GPS, background location, audio focus, notifications, Keystore hardware).

**Notes from the first run:**
- `--device` takes the AVD name (`Pixel_9`), not the adb serial.
- Use `npx expo start --dev-client --localhost` together with `adb reverse tcp:8081 tcp:8081`. Otherwise the development client looks for Metro on your LAN IP.
- On the first launch, the Expo developer menu sheet covers the app. Close it with the × button.

**Automated emulator tests** (API on 8002 behind the fault proxy on 8000; both loopback):
```powershell
cd C:\co-pilot\trip\services\api
$env:APP_ENV="development"; $env:DATABASE_URL="sqlite:///C:/co-pilot/trip/.emulator-run/pilot_emu.db"
.\.venv\Scripts\uvicorn app.main:app --host 127.0.0.1 --port 8002            # terminal 1
cd C:\co-pilot\trip
services\api\.venv\Scripts\python apps\mobile\e2e\fault_proxy.py --listen 8000 --upstream http://127.0.0.1:8002 --control .emulator-run\proxy-control.json   # terminal 2
# terminal 3: Metro as above, then:
services\api\.venv\Scripts\python apps\mobile\e2e\smoke_phase0.py --serial emulator-5554 --out .emulator-run\phase0
services\api\.venv\Scripts\python apps\mobile\e2e\offline_phase3.py --serial emulator-5554 --out .emulator-run\phase3 --control .emulator-run\proxy-control.json
```
The offline test switches on airplane mode and briefly fills the emulator's storage. It refuses to run on a physical device.

**Fallback without a native build:** `npx expo start --go`, then press **a**. Expo CLI installs the Expo Go build that matches SDK 54 on the emulator. This is enough for the current screens, but not for future native modules.

### 3b. Physical Android phone
```powershell
npx expo start --go
```
Scan the QR code with the Expo Go app. **Caveat (see section 4):** the Play Store version of Expo Go targets the latest Expo SDK (57 as of 2026-10-13). This project uses **SDK 54**, so the store version will likely refuse to open it. Use the emulator, or a development build.

### 3c. Development build (needed for native features later; optional now)
`expo-dev-client` is installed. A development build is your own app binary with the dev tools built in. It runs whatever SDK the project uses and is required once native modules outside Expo Go are added (maps, background location). Options:
- **Cloud (EAS):** `npx eas-cli build --profile development --platform android` (needs an Expo account). Install the resulting APK on the phone or emulator, then run `npx expo start` without `--go`.
- **Local:** `npx expo run:android` (needs Android Studio's SDK and a JDK; produces a debug build).

Neither had been run on this machine as of 2026-10-21. The Android SDK and AVDs are now installed, but JDK 17 is missing (see 3a), and there are no Expo credentials.

## 4. Expo Go vs development builds
| | Expo Go | Development build |
|---|---|---|
| What it is | Expo's prebuilt sandbox app from the store | Your own app binary (debug) with `expo-dev-client` |
| SDK | One SDK per store release (currently 57) | Whatever this project uses (54) |
| Native modules | Only those bundled in Expo Go | Any, including custom ones |
| M1 needs | expo-router, expo-sqlite, expo-crypto: all available in Expo Go for SDK 54 | Not required yet; required for M3 (location, background audio, maps) |
| How to start | `npx expo start --go` | `npx expo start` (default, because expo-dev-client is installed) |

Because `expo-dev-client` is installed, plain `npx expo start` targets a development build. Use `--go` (or press **s** in the CLI) to switch to Expo Go.

## 5. Checks before committing
```powershell
# backend
cd C:\co-pilot\trip\services\api
.\.venv\Scripts\ruff check . ; .\.venv\Scripts\ruff format --check . ; $env:APP_ENV="test"; .\.venv\Scripts\mypy app ; .\.venv\Scripts\python -m pytest
# mobile
cd C:\co-pilot\trip\apps\mobile
npm run lint ; npm run typecheck ; npm test ; npx expo-doctor
```

## Troubleshooting
| Symptom | Fix |
|---|---|
| `RuntimeError: AUTH_MODE=dev is only allowed when APP_ENV is development or test` | Set `$env:APP_ENV = "development"` in that terminal |
| `RuntimeError: AUTH_MODE=oidc requires ...` or `OIDC_ALGORITHMS must not include ...` | OIDC configuration is incomplete or unsafe. Locally, use `$env:AUTH_MODE = "dev"` |
| `RuntimeError: AI_PROVIDER is not a registered provider` / `... EDIT_PROPOSER_AI are both set and disagree` | Use `mock` or `disabled`; remove the old `EDIT_PROPOSER_AI` variable |
| Consent or AI endpoints fail with `no such table: ai_usage` / `no such column: ai_consents.provider_id` | Run `.\.venv\Scripts\alembic upgrade head` and restart uvicorn |
| App says "AI assistant is turned off on this server" | `AI_PROVIDER=disabled` or `AI_MONTHLY_TOKEN_CAP=0`. The rule-based editor still works |
| Release build says "This build uses development sign-in, which is only allowed in development builds." | Release builds refuse `EXPO_PUBLIC_AUTH_MODE=dev`. No production sign-in exists yet (ADR 0005) |
| App shows "Cannot reach the trip server" | Wrong `EXPO_PUBLIC_API_URL` (emulator `http://10.0.2.2:8000`; USB phone `http://127.0.0.1:8000` with `adb reverse tcp:8000 tcp:8000`), or the API is not running. Restart Metro with `-c` after editing `.env` |
| Phone shows "Project is incompatible with this version of Expo Go" | SDK mismatch (project 54, store Expo Go 57). Use the emulator or a development build |
| `.env` change has no effect | `npx expo start -c` |
| `adb` not found | `ANDROID_HOME` and `Path` not set; open a new terminal after setting them |
| Gradle: `Unsupported class file major version 69` or "incompatible Java" | `JAVA_HOME` points at JDK 25 (Android Studio's). Point it at JDK 17 and open a new terminal |
| Build fails on a path longer than 260 characters | Enable long paths: Administrator PowerShell `New-ItemProperty -Path HKLM:\SYSTEM\CurrentControlSet\Control\FileSystem -Name LongPathsEnabled -Value 1 -PropertyType DWORD -Force`, then reboot |
| App on emulator cannot reach API | `EXPO_PUBLIC_API_URL` must be `http://10.0.2.2:8000` (or use `adb reverse`). Restart Metro with `-c` after editing `.env` |
