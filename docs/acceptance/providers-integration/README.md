# WP-PROVIDERS-INTEGRATION: native Android acceptance (emulator)

Run on 2026-12-14, 09:07–10:19 (EST). Branch `wp-arch/providers-integration`; app built from `6be2090`. Driver:
`apps/mobile/e2e/final_acceptance.py`, `prov_*` steps, one `--step` at a time.

**This is emulator evidence, not physical-device evidence. iOS was not run.**

## Isolation
- **Emulator:** the isolated AVD `Pixel_9_wpgaps` on `emulator-5556`, started with `-no-snapshot-save` and shut down afterwards. It runs Android 17 (system image `android-37.1`, google_apis_playstore, x86_64) on emulator 37.1.11.
- **Untouched:** the owner's `emulator-5554`, Metro on :8081 and the API on :8000. The driver refuses `emulator-5554`.
- **Private API:** uvicorn on 127.0.0.1:8013 from this worktree, with its own scratch SQLite database (`C:\co-pilot\scratch-prov-accept\accept.db`). Settings: `APP_ENV=development`, `AUTH_MODE=dev`, and `AI_PROVIDER=mock`, switched to `disabled` only for the AI-off step.
- **Proxy:** `fault_proxy.py` on 127.0.0.1:8012 sits in front of the private API. The app talks to `10.0.2.2:8012`.
- **Data:** synthetic only. Accounts `qa-owner-a` and `qa-owner-b`; the trip is the Vegas pilot fixture, imported through the API.
- **Socket watch:**
  - What ran: a loop read the guest's `/proc/net/tcp{,6}` every 2 s and logged every non-listening socket of an app uid.
  - Result: 8,865 samples, **0** sockets to port 8081 or 8000. Remote ports seen were 443 and 5228 (Android system services) and 8012 (this run's proxy).
  - The log was not committed. It lives in `C:\co-pilot\scratch-prov-accept\netwatch.log`.

## Builds (details: [build-info.txt](build-info.txt))
| APK | Commit | Flags | sha256 |
|---|---|---|---|
| Previous (main, accepted) `closure-517c64f.apk` | `517c64f` | local test build (see offline-gaps README §5.1) | `6e4250a9b001e30ba5f233b766bffe38b2955f9bfbbb321bee26097149371959` |
| New dev-test `prov-dev-6be2090.apk` | `6be2090` | `EXPO_NO_DOTENV=1 TRIP_LOCAL_TEST_BUILD=1 EXPO_PUBLIC_LOCAL_TEST_BUILD=1 EXPO_PUBLIC_APP_VARIANT=development EXPO_PUBLIC_API_URL=http://10.0.2.2:8012 EXPO_PUBLIC_DEV_USER=qa-owner-a NODE_ENV=production`; release, x86_64, embedded JS, `getUseDeveloperSupport() = false` | `862c78337e668623a9c23bbf594a0126f808f0670dd848ecbaecc7edff42380b` |
| New production `prov-prod-6be2090.apk` | `6be2090` | `EXPO_NO_DOTENV=1 APP_VARIANT=production EXPO_PUBLIC_APP_VARIANT=production EXPO_PUBLIC_API_URL=https://10.0.2.2:8443 NODE_ENV=production`; no dev user, no local-test flags, no `EXPO_PUBLIC_AUTH_MODE`; not debuggable | `4d556a35d76b0b88a67b47a2c5e4a22e8979f3c1fd69f4e885068b075136f50c` |

The old APK and the new dev-test APK are signed with the same certificate (SHA-256 `fac61745…033b9c`, the Android
debug key), so `adb install -r` is a real in-place upgrade. Before the production build, the same environment with
`EXPO_PUBLIC_AUTH_MODE=dev` was refused at prebuild by `withReleaseAuthGuard` (exit 1;
[guard-refusal-prebuild.txt](guard-refusal-prebuild.txt)).

## Results ([results.json](results.json), [steps.log](steps.log); per step: screenshots + uiautomator XML, logcat, proxy log, device DB snapshot)
| # | Scenario | Step | Result | Key evidence |
|---|---|---|---|---|
| U1 | Old APK: dev sign-in, download, readable offline | `prov_old_install` | PASS | 01–02, `db-old-apk.json`. One encrypted package, 3 parts, key and binding stored, 0 plaintext hits |
| U2 | **In-place upgrade** (`install -r`) keeps the encrypted package and key | `prov_upgrade` | PASS | 03–04, `db-upgrade-after.json`. Packages, parts and sealed bytes the same before and after (1/1, 3/3, 55948/55948). Schema v3, key and binding kept. Offline cold start reads the copy; online cold start says "Signed in as qa-owner-a." |
| 1 | Dev test identity establishes a valid session | `prov_s1_session` | PASS | 05, `s1-server-session-as-a.json` (`owner_id` qa-owner-a, `auth_mode` dev, instance id); proxy shows 200 `GET /v1/session` |
| 2 | Downloaded trip readable offline | `prov_s2_offline` | PASS | 06. In airplane mode: "Using your saved sign-in (qa-owner-a)…"; copy read, bookings masked; no proxy arrivals |
| 3 | Cold restart without Metro | `prov_s3_no_metro` | PASS (2nd attempt, see below) | 10–11, `s3-app-sockets.json` (app sockets: offline none, online only :8012; `adb -s emulator-5556 reverse --list` empty), `s3-logcat-packager-lines.txt` (0 bundle-loading lines) |
| 4 | Sign-out locks the package | `prov_s4_signout` | PASS | "Signed out. Offline copies saved on this device are locked."; only the generic locked card; the deep link shows the locked screen; copy and key kept (`db-s4.json`) |
| 5 | Another account cannot see private content | `prov_s5_other_account` | PASS | As qa-owner-b: only a generic locked card, with no title, dates, id, bookings or owner; deep links locked; the server lists no trips for B, and B asking for A's trip gets 404 (`db-s5.json`) |
| 6 | Signing back in restores access | `prov_s6_back_to_a` | PASS | 17–18: online card plus a readable offline copy as qa-owner-a |
| 7 | Authoritative rejection keeps the package but locks it | `prov_s7_reject` (+ `closure-s7-401`) | PASS | Proxy injects 401 `UNAUTHENTICATED` on `/v1/session`. Result: "Session ended. Sign in again to open your offline copies."; online and offline private data locked after foreground, pull and cold start; copy and key kept (`db-s7-401.json`). After the rule is removed, a cold start stays locked; only an explicit sign-in makes the copy readable again |
| 8a | Disabled AI shown truthfully | `prov_ai_disabled` | PASS | `ai-disabled-meta.json`; Draft screen says "AI assistant is turned off on this server. The rule-based editor still works."; AI radio disabled |
| 8b | Mock AI named as the test double | `prov_ai_mock` | PASS | Draft screen says "AI assistant: the built-in test assistant (runs on our server; no third party)" |
| 9 | Production without OIDC fails closed | `prov_prod` | PASS | Clean install of the production APK: "Signed out. Offline copies saved on this device are locked."; tapping Sign in says "Sign-in is not available in this build yet."; the deep link to A's trip shows nothing private (`db-prod.json`) |
| 9s | Server side of 9 (not native) | — | PASS | [server-failclosed-not-native.txt](server-failclosed-not-native.txt). `APP_ENV=production AUTH_MODE=dev` refuses to boot. Production OIDC (fake issuer) gives 401 with no credential, an `X-Dev-User` header or a bogus token, and 503 `AUTH_UNAVAILABLE` for a well-formed token while the JWKS host is unreachable |

### Scenario 3: first attempt failed because of the check, not the app
The first `prov_s3_no_metro` run (09:22, `09-FAIL-prov_s3_no_metro.png`) failed its packager check. The regex
included `DevSupport`, which matched React Native's fixed lifecycle log line `ReactHost…getOrCreateReactInstanceTask():
Calling DevSupportManagerBase.onNewReactContextCreated(reactContext)`. Bridgeless `ReactHost` logs that line on every
start, even with developer support off. The same run's socket data already showed only :8012.

The check now looks only at this emulator and this app:
- the app uid's sockets;
- `adb -s emulator-5556 reverse --list`;
- bundle-loading log lines (`BundleDownloader`, `Loading from`, packager status, `DevServerHelper`, `:8081`), with that lifecycle line excluded.

The owner's Metro on the host's :8081 kept running and was never queried, stopped or touched. The second run (10:01)
passed.

## Limitations
- Emulator evidence only. Physical-device verification is still required for the keystore, reboot, background behaviour, TalkBack, browser hand-off (future OIDC) and notification/audio permissions.
- iOS: no native build or run.
- OIDC sign-in on the device cannot be exercised, because no identity provider exists. Scenario 9 shows the fail-closed state.
- The upgrade was tested from main's accepted APK (`517c64f`) to `6be2090`, both signed with the debug key. A store-signed upgrade path is not covered.
