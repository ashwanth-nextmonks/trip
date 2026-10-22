# Running the pilot on your own Android phone

Status (2026-10-22):
- **Built:** a development build that installs on physical phones (`app-debug.apk` contains `arm64-v8a`, `armeabi-v7a`, `x86` and `x86_64`).
- **Tested:** on three Android 17 emulators only.
- **Not tested on a physical phone.**

## 1. Today: USB only, nothing exposed on any network (recommended)
The phone reaches your PC through the USB cable via `adb reverse`. The development-login API stays bound to `127.0.0.1` and is never reachable over Wi-Fi or the internet.

**One time on the phone:** Settings → About phone → tap *Build number* 7 times. Then Settings → System → Developer options → turn on **USB debugging**. Connect the cable and accept the "Allow USB debugging" prompt.

**On the PC (PowerShell):**
```powershell
# 1) API, loopback only (terminal 1)
cd C:\co-pilot\trip\services\api
$env:APP_ENV = "development"; $env:DATABASE_URL = "sqlite:///./trip_dev.db"
.\.venv\Scripts\alembic upgrade head
.\.venv\Scripts\python scripts\seed_places.py
.\.venv\Scripts\uvicorn app.main:app --host 127.0.0.1 --port 8000

# 2) Point the app at the USB-forwarded API (terminal 2). This bundle is for the phone; the emulator uses 10.0.2.2
cd C:\co-pilot\trip\apps\mobile
Set-Content .env "EXPO_PUBLIC_API_URL=http://127.0.0.1:8000`nEXPO_PUBLIC_DEV_USER=dev-traveler" -Encoding ascii   # ascii: PowerShell 5 utf8 adds a BOM
npx expo start --dev-client --localhost -c

# 3) Install and forward (terminal 3)
adb devices                                   # note the phone's serial (not emulator-5554)
adb -s <serial> install -r android\app\build\outputs\apk\debug\app-debug.apk
adb -s <serial> reverse tcp:8081 tcp:8081     # JavaScript bundle (Metro)
adb -s <serial> reverse tcp:8000 tcp:8000     # API
```
On the phone, open **AI Trip Companion**. In the development launcher, choose `http://localhost:8081`.

If `app-debug.apk` is missing (for example after `git clean`), rebuild it with `npx expo run:android` (JDK 17, about 15 minutes the first time).

**What works this way:** everything online, plus reading the offline copy after you unplug the cable, as long as the app stays open.

**What does not:** force-closing and reopening the app while unplugged. A development build loads its JavaScript from Metro, so it needs the cable to start. True offline restarts need the build in section 2.

**Tests to run on the phone (record the results; emulator results are not phone evidence):**
1. Download the trip.
2. Unplug, and turn on airplane mode.
3. Read all days, places and bookings.
4. Open SOS (do not place a call).
5. Reconnect and refresh.
6. Remove the offline copy.

Also observe behaviour the emulators could not show: touch targets, the TalkBack screen reader, battery use, and the Keystore on real hardware.

## 2. Next: a standalone build that works fully offline (blocked on you)
A release (or EAS "preview") build embeds the JavaScript, so it starts with no connection. By design, such builds refuse plain `http://` API addresses (`apiConfigError`): they need an **HTTPS** backend.

Not done yet, because each step needs your decision, credentials or money:
- **Real authentication** instead of the development header. Any backend reachable beyond the PC must not use `X-Dev-User`.
- **HTTPS hosting** for the API and PostgreSQL. Options:
  - A managed host (for example Fly.io, Render or Azure App Service) with a managed PostgreSQL.
  - Your own server with TLS.
- **Signing:** an EAS account (`EXPO_TOKEN`), or a release keystore you create and keep (never committed).

## 3. Reaching the backend from outside your home network: options
| Option | Exposure | Needs | Suitable for |
|---|---|---|---|
| USB `adb reverse` (section 1) | None | Cable | Development, today |
| Private overlay network (for example Tailscale with `tailscale serve` HTTPS on the PC) | Only devices you add to your private network. Nothing public | Your Tailscale account on the PC and phone. **Production auth before anyone else is added** | A personal pilot on the road, only with your explicit approval |
| Managed HTTPS hosting plus real auth (OIDC) | Public endpoint protected by authentication | Hosting account (paid), an auth provider, a domain | Any shared or real use |

I did **not** create accounts, buy services, open firewall ports or expose the development API. All three would be your decision.

**Note on this PC:** Windows Firewall has inbound *Allow* rules for Node.js on **Public** networks. While Metro runs, it listens on all interfaces, so the development JavaScript bundle (no secrets; it contains the dev user name and API URL) could be reachable from other machines. Consider removing the Public rule: Windows Security → Firewall → Allow an app → Node.js → untick *Public*.
