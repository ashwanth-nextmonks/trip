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
.\.venv\Scripts\alembic upgrade head        # creates/updates the local database (revisions 0001-0003)
.\.venv\Scripts\python scripts\seed_places.py   # pilot place catalog (idempotent)
.\.venv\Scripts\uvicorn app.main:app --reload --host 0.0.0.0 --port 8000
```
- Check it from the PC: open `http://127.0.0.1:8000/health`. Interactive docs: `http://127.0.0.1:8000/docs` (development only).
- `--host 0.0.0.0` is what makes the API reachable from a phone or emulator. `127.0.0.1` alone is not.
- The `$env:` variables only last for that terminal session. Set them again in every new terminal.

**Optional end-to-end check against the running API** (terminal 3, with the API running):
```powershell
cd C:\co-pilot\trip\services\api
.\.venv\Scripts\python scripts\demo_e2e.py run --base http://127.0.0.1:8000 --state demo_state.json
# restart the API (Ctrl+C in terminal 1, start it again), then:
.\.venv\Scripts\python scripts\demo_e2e.py verify --base http://127.0.0.1:8000 --state demo_state.json
```
This imports the pilot trip as the `e2e-demo-traveler` dev user. It publishes a demo version, using **demo inputs** for timezones and acknowledgements.

## 2. Make the API reachable on your LAN (physical phone only)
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

### 3a. Android emulator
1. In Android Studio, open **Virtual Device Manager → Create virtual device** and choose a phone and a recent system image.
2. Set the user environment variable `ANDROID_HOME` = `%LOCALAPPDATA%\Android\Sdk` and add `%LOCALAPPDATA%\Android\Sdk\platform-tools` to `Path`. Open a new terminal and check `adb --version`.
3. Start the emulator (the ▶ button in Device Manager), then:
   ```powershell
   npx expo start --go      # --go: use Expo Go (see section 4)
   ```
   Press **a**. Per Expo's docs, the CLI installs Expo Go on the emulator automatically and opens the app.

### 3b. Physical Android phone
```powershell
npx expo start --go
```
Scan the QR code with the Expo Go app. **Caveat (see section 4):** the Play Store version of Expo Go targets the latest Expo SDK (57 as of 2026-10-13). This project uses **SDK 54**, so the store version will likely refuse to open it. Use the emulator, or a development build.

### 3c. Development build (needed for native features later; optional now)
`expo-dev-client` is installed. A development build is your own app binary with the dev tools built in. It runs whatever SDK the project uses and is required once native modules outside Expo Go are added (maps, background location). Options:
- **Cloud (EAS):** `npx eas-cli build --profile development --platform android` (needs an Expo account). Install the resulting APK on the phone or emulator, then run `npx expo start` without `--go`.
- **Local:** `npx expo run:android` (needs Android Studio's SDK and a JDK; produces a debug build).

Neither has been run on this machine yet (no Android SDK, no Expo credentials).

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
| App shows "Cannot reach the trip server" | Wrong `EXPO_PUBLIC_API_URL`, API not started with `--host 0.0.0.0`, firewall, or network not Private. Test `/health` in the phone's browser first |
| Phone shows "Project is incompatible with this version of Expo Go" | SDK mismatch (project 54, store Expo Go 57). Use the emulator or a development build |
| `.env` change has no effect | `npx expo start -c` |
| `adb` not found | `ANDROID_HOME` and `Path` not set; open a new terminal after setting them |
