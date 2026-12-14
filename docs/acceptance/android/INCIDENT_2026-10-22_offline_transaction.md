# Incident 2026-10-22: offline copy failed to open ("cannot start a transaction within a transaction")

**Status:** fixed. The full 12-step acceptance passed on the user's emulator (`Pixel_9`) without deleting its data. On `Pixel_9_admin` and `Pixel_9_dev`, the user's exact journey passed, but the remaining steps are **blocked by emulator network instability** (see below). Offline access is therefore accepted on one emulator only.
**Severity:** a failed offline acceptance gate. The earlier report (`README.md`, 9/9 on three emulators) did not catch this failure, and is corrected below.

> **WARNING (added 2026-12-13, defect D1 of the [WP-OFFLINE-GAPS native acceptance](../offline-gaps/README.md#33-defects-and-findings-not-fixed-here-acceptance-only)): the `TRIP_LOCAL_TEST_BUILD=1` "release" APK used here loads Metro's JavaScript whenever Metro is reachable.**
> - **Cause:** the plugin made the release variant `debuggable`. That makes `BuildConfig.DEBUG` true, and `MainApplication.getUseDeveloperSupport()` returned `BuildConfig.DEBUG`, so the app fetched its bundle from `10.0.2.2:8081` and used the embedded bundle only when Metro did not answer.
> - **What this means for the runs below:** they are evidence of the embedded bundle **only because Metro was stopped** (the table states it was stopped at every offline step). Any step run while Metro was reachable may have run Metro's JavaScript instead.
> - **Fix:** commit `707e24a` changes `apps/mobile/plugins/withLocalTestCleartext.js` so the test build rewrites `getUseDeveloperSupport()` to `false`. The release variant stays debuggable, so `adb run-as` still works. The change is proven at the text level by Jest only (`src/__tests__/localTestBuildPlugin.test.ts`). **Native verification is PENDING**: it needs a fresh prebuild and APK, then a launch with Metro up and no app connection to `:8081`.
> - **Until that native check passes, use this workaround for any run of this recipe:**
>   1. Clear the app's data (`pm clear`) before the first launch.
>   2. Set the app's React Native `debug_http_host` shared preference to an unreachable host, for example `127.0.0.1:9`.
>   3. After launch, read the guest's `/proc/net/tcp` and `/proc/net/tcp6`. Confirm the app's uid has no connection to port `:8081` (`1F91`) or `:8000` (`1F40`), only to the intended test API.

## What the user saw
This happened on emulator `Pixel_9`, with the backend stopped:
1. The Trips screen showed `vegas-pilot-2026` with a server error.
2. Opening the trip showed an error and an **Open offline copy** button.
3. Pressing it showed: *"The offline copy could not be opened: Call to function 'NativeDatabase.execAsync' has been rejected. Caused by: cannot start a transaction within a transaction"*.

## Evidence, captured before any change
The evidence is stored locally in `.emulator-run/incident-20261022-0853/`, which is git-ignored because it contains raw device logs. It includes:
- the full logcat and the crash buffer (0 lines);
- the app version (0.1.0, versionCode 1, a debug build);
- a list of the SQLite files;
- pulled copies of the database: integrity `ok`, 0 packages.

Screenshots of the stacked screens are in `incident-2026-10-22/`:
- the user's exact error;
- a second stacked screen showing *"cannot rollback - no transaction is active"*;
- a third screen reading "No offline copy…".

No storage was cleared and nothing was reinstalled.

The device held **no** offline copy and **no** keys at the time. The emulator suite's final step ("Delete all my data", 04:49) had emptied both, and the logs show nothing else wrote to them afterwards. So the screen should have said "No offline copy of this trip is saved on this device"; the error replaced that correct answer.

## Root cause
- `sqliteStore.readActive` used expo-sqlite `withTransactionAsync`. That function runs `BEGIN` … `COMMIT` on the single **shared** connection, and on any error it issues `ROLLBACK` on that same connection.
- Repeated taps stacked several offline screens. Each screen started its own read at the same time.
- The second `BEGIN` failed ("cannot start a transaction within a transaction").
- Its `ROLLBACK` then ended the **first** screen's transaction. That screen's `COMMIT` and `ROLLBACK` in turn failed ("cannot rollback - no transaction is active").
- The cause was the concurrency on the shared connection; the database itself was valid.

A second, latent bug came to light during the investigation:
- Any failure while decrypting was treated as corruption. This included a transient keystore error.
- On a refresh, that purged a valid copy. On open, it reported the copy as damaged.

## Fix (`apps/mobile/src/offline/`, `screens/`, `hooks/`)
1. **The store runs one operation at a time.** Every `sqliteStore` method passes through one promise queue. A failed operation does not block the ones queued after it.
2. **`readActive` is a single `SELECT … LEFT JOIN`**, which reads a consistent snapshot and needs no transaction.
3. **Only definitive failures count as damage.** These are: a missing key, a failed AES-GCM authentication (`IntegrityError`), and malformed content. Transient errors (keystore, database busy) report "could not be opened" with **Try again**. They never purge or overwrite a copy and never destroy a key.
4. **Removal stays possible.** "Remove offline copy" and "Remove all offline copies" remain available when a copy cannot be read, and both require confirmation. Private data therefore stays deletable offline.
5. **Duplicate taps are ignored.** `usePushOnce` ignores a repeat tap on the same "Open offline copy" button for 1.5 s. This is defence in depth: the store is safe without it.

## Regression tests
**`offlineSqlite.test.ts`** runs the real `sqliteStore` against real SQLite (sql.js) through an adapter that copies expo-sqlite 16's transaction logic:
- `withTransactionAsync` on the shared connection.
- `withExclusiveTransactionAsync` on a modelled second connection. While that transaction is open, other connections see a snapshot of the committed data and their writes fail with "database is locked".
- On the old store, 5 of the 7 original tests fail. `regression-BEFORE-fix.txt` holds that output, including the exact empty-store case.
- With the fix, all 9 tests pass.
- With the queue removed, the "writes overlapping an activation" test fails with "database is locked". The queue is therefore needed and tested.

**`offlineScreen.test.tsx`** covers:
- "Try again" on an error, with no automatic deletion;
- a "Remove" that needs confirmation and stays available when the error persists;
- no "Remove" when nothing is saved;
- a double tap opening one screen.

## Testing audit: why the earlier acceptance missed this
| Question | Answer |
|---|---|
| Which tests executed the actual offline screen? | Only the emulator suite (`e2e/offline_phase3.py`). Each run opened the screen **once per step**, through a single tap, with an offline copy present. Unit tests rendered `OfflineTripView` with fixture data, never the screen's loading path. |
| Which tests exercised native SQLite? | Only the emulator suite. All Jest tests used `memoryStore`, which has no transactions and no connection semantics, so they could not show this failure. |
| Were test databases recreated between runs? | No. The device database persisted across runs, and the suite emptied it through the UI ("Delete all my data"). That left the device empty, which is exactly the state in which the user's journey failed. The suite never opened an offline screen against an empty store. |
| Why did the reported results miss the failure? | 1) **No concurrent opens:** there was no double tap and no stacked screens. 2) **Metro was never stopped.** The suite kept Metro reachable through `adb reverse`, which survives airplane mode, so it never ran the user's setup: an already-loaded app with the backend and Metro stopped. 3) **Not the user's state:** the user's journey (Trips → Open trip → Open offline copy, with no copy saved) was never run. |
| Does the earlier report need correction? | Yes. Its 9/9 result was true for the steps it ran. "Offline acceptance" was overstated, though: the runs used a development build fed by Metro, and covered neither concurrent opens nor the empty-store path. `README.md` now points here. |

## Acceptance on the installed app (no mocks, no Metro)
**Build:** a release-variant test APK with embedded JavaScript, made with `TRIP_LOCAL_TEST_BUILD=1`.
- **What the variable changes:** it permits cleartext HTTP only to the emulator loopback aliases, and makes the release variant debuggable so the database can be inspected. **Side effect, not known at the time (D1, see the warning at the top):** being debuggable also turned on developer support, so this APK used Metro's JavaScript whenever Metro was reachable. Since `707e24a` the plugin also turns developer support off; native verification of that change is pending.
- **How it was installed:** as an **in-place update** over the existing debug install. The signing certificate is the same, and nothing was uninstalled or cleared.
- **Driver:** `e2e/offline_acceptance.py`.
- **Evidence:** in `.emulator-run/acceptance/` (git-ignored); selected screenshots are in `incident-2026-10-22/`.

**Pixel_9** (the user's emulator, data preserved). At every offline step the backend, the proxy and Metro were stopped, and no `adb reverse` was set.

| # | Step | Result |
|---|---|---|
| U1 | Update over the old build | Database and key store byte-identical. `firstInstallTime` unchanged. |
| E1 | **The user's exact journey, empty store**: backend stopped after the list loaded; Open trip ×2, Open offline copy ×3 | PASS. Shows "No offline copy…"; no stacked screen shows an error. |
| 1–3 | Download online | PASS on the second attempt. The first attempt reported "No connection" and saved nothing, which is correct behaviour. The emulator's Wi-Fi came back as the default network shortly after; the proxy received no request. |
| E2 | The user's exact journey with a saved copy | PASS |
| 4–6 | Airplane mode, force-stop, cold start | PASS. "Saved on this device" is listed. |
| 7–9 | Open the offline copy after the cold start; all 7 days, places, all 5 bookings | PASS |
| 10 | 10 open/close cycles, with a force-stop and relaunch every 3rd | PASS, 10/10 |
| 11a | Refresh with the `places` part dropped mid-download | PASS. The active package is unchanged, and one verified part is kept in staging. |
| 11b | Cold offline restart after the interruption | PASS. The old copy opens, and the partial new data is absent. |
| 11c | Resume online | PASS. Only the two missing parts were fetched. The database holds exactly 1 package with 3 parts. |
| 12 | Update the app with a copy present | PASS. Database, WAL and key store byte-identical across the update. A cold offline start after the update opens the copy and reads all 7 days, places and bookings, including the content from the resumed download. 3 more cycles passed. |

Logcat for each offline phase: 0 transaction errors, 0 `ReactNativeJS` errors, 0 fatal exceptions.

Before the run, the user's emulator held no copy and no key (see above). The only changes made to its data are the test's own: the in-place update, a downloaded copy, and the interrupted and resumed refresh. Nothing was cleared, uninstalled or removed.

**Pixel_9_admin and Pixel_9_dev.** Both started from the same state as the user's emulator: the old debug build, an empty store and no key. Both were updated in place, with data byte-identical across the update.

| Step | Pixel_9_admin | Pixel_9_dev |
|---|---|---|
| **The user's exact journey, empty store, backend stopped** | **PASS** (0 transaction errors) | **PASS** (0 transaction errors) |
| Download online | **Blocked.** "No connection" 3 times; 2 of 3 parts kept in staging and listed as "Download not finished" | PASS on the 3rd attempt, with emulator Wi-Fi off |
| Steps 4–12 | Not run (blocked) | Not run. The relaunch could not reach the server again, so it is blocked |

These two emulators have both Wi-Fi and cellular on the same subnet. During downloads their log shows the default network switching from Wi-Fi to cellular, which cuts connections in flight. Turning Wi-Fi off helped once, but not reliably. The three-attempt limit was reached on this environment blocker, so these runs stopped. In every failed attempt, the app reported "No connection", kept only verified parts, never offered a partial copy, and lost no data.

**Defect found during acceptance, not fixed in this change:** the API client sets **no request timeout**.
- **Cause:** where the network drops connections to a stopped server instead of refusing them, nothing ends the request. Both secondary emulators behave that way (a closed host port timed out after 30 s on 3 of 3 tries).
- **Effect:** the trip screen shows its loading indicator until Android gives up on the connection, measured at **137 s** on both emulators. Only then does it offer "Open offline copy".
- **What still works:** a cold start is unaffected, because the Trips list reads saved copies straight from the device and lists them while the server request is pending.
- This needs a separate fix: a request timeout, or offering the offline copy while loading.

**Automation-driver failures (not app defects):**
- `uiautomator dump` takes 30–45 s on the long offline screen, which this trip makes long with 29 recorded checks.
- A failed dump used to return the **previous** screen's stale XML. That produced one false "did not open" result; the screenshot shows the copy open.
- A dump fails for a few seconds after an app relaunch.

The driver now deletes the old dump file first, captures uiautomator's own error, and retries. The app renders 0 frames while idle on that screen, so the slow dumps are not caused by the app.

## Remaining risks
- **Two emulators unverified:** steps 4–12 were not run on `Pixel_9_admin` and `Pixel_9_dev` (blocked, see above).
- **No request timeout:** a network that drops requests leaves the trip screen loading for up to about 2 minutes before it offers the offline copy (see above).
- **Not tested here:**
  - a physical phone (real Keystore hardware, touch, TalkBack);
  - iOS (the build must compile, and the device behaviour must be verified);
  - a production-signed build.
- **No timeout on the store queue.** A native SQLite call that never settles would block offline reads for the rest of the session.
- **Other screens:** `usePushOnce` covers only the offline-copy buttons. Other screens can still stack on a double tap; the store is safe either way.
- **Pre-existing, outside this change:** `crypto.readIndex` treats an unreadable key index as empty, so `destroyAllKeys` could miss keys after a transient keystore failure.
