# WP-OFFLINE-GAPS: offline acceptance report (skeleton)

Branch `wp2/mobile-security-and-list-refresh` (PR #2). Design: [ADR 0004](../../adr/0004-offline-access-binding.md), the [ADR 0003 addendum](../../adr/0003-confirmed-deletion-tombstones.md#addendum-2026-12-13-wp-offline-gaps-tombstone-retention-and-the-identity-needed-to-delete), and [OFFLINE_PACKAGE.md](../../OFFLINE_PACKAGE.md).

**Scope of the evidence:**
- Sections 1 and 2 are **Jest simulation** (jest-expo, in-memory store, plus sql.js for the real SQLite store). They are not device evidence.
- Section 3 holds a native run on an **Android emulator** (2026-12-13): 14 scenarios PASS, TalkBack PARTIAL, and 2 defects found. No physical device has been used.
- Section 4 holds the WP-OFFLINE-GAPS-FINAL native run (2026-12-14) on the final release-variant APK: D1, D2 and N1–N5 PASS, TalkBack PARTIAL. Emulator evidence, not physical-device evidence.
- No iOS build exists.

> **Test-build recipe (D1, sections 3.3 and 4).** Up to `707e24a` the `TRIP_LOCAL_TEST_BUILD=1` APK used React Native developer support and loaded JavaScript from Metro whenever Metro answered. The fix (`707e24a`) is now **verified natively** (section 4.3): the rebuilt APK ran its embedded bundle while a decoy Metro answered, with no socket to :8081, :8000 or the decoy.
> - Since `217476f` a release bundle is `development` only when it is a flagged local test build. Build it with **both** `TRIP_LOCAL_TEST_BUILD=1` and `EXPO_PUBLIC_LOCAL_TEST_BUILD=1`, plus `EXPO_PUBLIC_APP_VARIANT=development`, `EXPO_PUBLIC_API_URL=http://10.0.2.2:<isolated proxy>`, `EXPO_PUBLIC_DEV_USER=<synthetic>` and `NODE_ENV=production`. Without `EXPO_PUBLIC_LOCAL_TEST_BUILD=1` the APK is a production build (no sign-in, https only).
> - Still point `debug_http_host` at a decoy or an unreachable host before the first launch, and watch the guest's `/proc/net/tcp{,6}` (defence in depth).

## 1. Jest evidence
All paths are relative to `apps/mobile/src/__tests__/`. Run from `apps/mobile` with `npx jest --ci <file>`.

**Requirement numbering:** the WP specification's section-10 list was not available in the repository while this skeleton was written. The rows below are therefore grouped by the approved policy (A–J) and by slices 6–7, as stated in the work package instructions. When the report is finalised, reconcile them with the numbered section-10 list.

### Access policy (slices 2–5)
| Requirement | Test file | Test name(s) |
|---|---|---|
| A: same owner and server are readable (verified or offline_trusted) | `offlineAccess.test.tsx` | `A: same owner and same server (URL + instance) is allowed, verified or offline_trusted`; `A: same owner + same server: listed readable and opens` |
| B/C: another owner, URL or instance is locked; never decrypted; no private metadata | `offlineAccess.test.tsx` | `%s: locked, crypto open never called, no private metadata in listCopies/copyFor` (B different owner, C different API URL, C different instance) |
| D: sign-out locks synchronously; files and keys kept | `offlineAccess.test.tsx`, `authSession.test.ts` | `D: explicit sign-out locks synchronously and keeps files and keys`; `explicit sign-out locks synchronously (before any await) and deletes the binding` |
| E: signing in again as the same owner unlocks; another owner stays locked | `offlineAccess.test.tsx` | `E: signing in again as the same owner (server verifies) unlocks`; `B/E: signing in as a different owner keeps the copy locked` |
| F: expired credential or offline cold start reads through the saved binding | `offlineAccess.test.tsx` | `F: live credential expired while offline: the saved binding keeps access`; `F: offline cold start with an expired session boots from the persisted binding (fetch fails) and opens the copy` |
| G: an authoritative rejection (401, or 403 with an allowlisted code) locks and persists; transport errors do not | `offlineAccess.test.tsx`, `authSession.test.ts` | `G: authoritative %i after reconnect locks, persists across a cold start, keeps copy and key`; `G: %s after reconnect is not a rejection: access kept`; `a stale 401 from the previous identity does not lock the new one` (see also the review-fix table below for the 403 allowlist and "locked until explicit sign-in") |
| H: no established identity locks everything | `offlineAccess.test.tsx` | `H: no established identity locks all copies`; `H: a missing or unreadable binding in the secure store locks all on a cold start` |
| J: removing a locked copy asks first, then removes the copy and its key | `offlineAccess.test.tsx` | `J: removing a locked copy asks first (no metadata in the dialog), then removes the copy and destroys its key` |
| Generation races: nothing from a previous identity is shown, published or removed | `offlineAccess.test.tsx` | `account switch during an in-flight loadOfflineTrip returns locked (decrypted text dropped)`; `account switch during reconciliation (%s) cancels the confirmed deletion (guard) and publishes nothing`; `render the copy, sign out: the old title is gone, prompts cleared, cached keys dropped, back at the root` |
| Locked UI is generic | `offlineAccess.test.tsx` | `direct route to a locked copy (%s) renders the generic state only`; `trip list "Saved on this device": locked rows show no title, dates or trip id in any text or accessibility label` |

### Legacy recovery, policy I (slice 6)
| Requirement | Test file | Test name(s) |
|---|---|---|
| A legacy copy (any NULL field) stays locked | `offlineAccess.test.tsx` | `I: legacy copy with %s is locked even though the current owner equals DEV_USER` |
| The same package binds without decrypting (zero `open` calls before binding) | `offlineLegacyRecovery.test.tsx` | `the same package binds the verified identity WITHOUT decrypting anything before binding` |
| A different package stays locked | `offlineLegacyRecovery.test.tsx` | `a different package (content changed on the server since) stays locked; nothing decrypted or written` |
| Another trip or another instance in the manifest does not bind | `offlineLegacyRecovery.test.tsx` | `a manifest naming another trip or another server instance does not bind` |
| Another owner's non-null owner is never overwritten | `offlineLegacyRecovery.test.tsx`, `offlineSqlite.test.ts` | `another owner’s non-null owner is never overwritten (no request is even made)`; `bindLegacyIdentity fills only NULL fields of the active row and never overwrites a known one (WP-OFFLINE-GAPS)` |
| A copy is never adopted on sign-in alone | `offlineLegacyRecovery.test.tsx` | `signing in and verifying as the owner keeps the legacy copy locked and asks the server nothing about it` |
| 404, 401/403, timeout, network error, 5xx and malformed answers leave the copy untouched | `offlineLegacyRecovery.test.tsx` | `%s leaves the copy untouched and locked`; `a timeout leaves the copy untouched`; `%i rejects the session and leaves the copy untouched` |
| A generation change mid-recovery aborts | `offlineLegacyRecovery.test.tsx` | `a generation change mid-recovery (%s) aborts without binding` |
| Recovery runs only while verified, and only under the per-trip lock | `offlineLegacyRecovery.test.tsx` | `only while verified: %s makes no request`; `runs under the per-trip lock: a concurrent download makes it BUSY, not racing` |
| The UI offers recovery only for a legacy copy while verified, only on explicit action, with a generic failure message | `offlineLegacyRecovery.test.tsx` | `is offered only for a legacy copy while verified, and is never pressed for the user`; `is not offered while %s`; `is not offered for a copy of another owner`; `a match makes the copy readable on the list`; `%s shows the generic message and keeps the copy locked` |

### Retention (slice 7)
| Requirement | Test file | Test name(s) |
|---|---|---|
| Trips that ended 31 and 400 days ago keep their copies and keys | `offlineRetentionRedProof.test.ts`, `offlineRetention.test.tsx`, `offlinePackage.test.tsx` | both red-proof tests; `trips that ended 31 and 400 days ago stay intact with their keys after sweep and startup housekeeping`; `copies are never removed because of the trip’s age (formerly: removed 30 days after the trip ends)` |
| Advice appears only after more than 30 days, never for locked copies | `offlineRetention.test.tsx` | `is given only for trips that ended more than 30 days ago`; `is never given for a locked copy (its dates are sealed) or a copy whose end date is unknown`; `is never shown for a locked copy` |
| Keep hides the advice for 180 days, Decide later for 30 days | `offlineRetention.test.tsx` | `Keep hides it for 180 days, Decide later for 30 days`; `Keep hides it and stores a 180-day reminder; the copy stays`; `Decide later hides it and stores a 30-day reminder; nothing is removed` |
| A re-download resets the choice | `offlineRetention.test.tsx` | `a re-download (new package id) resets the reminder`; `a choice needs the active package it is about; a new package clears it, an unchanged one keeps it` |
| Remove destroys the key and calls no server DELETE | `offlineRetention.test.tsx` | `Remove asks first (saying the server trip stays), then destroys the copy and key and calls no server DELETE` |
| A confirmed deletion overrides a retention Keep | `offlineRetention.test.tsx` | `a retention "Keep" does not stop a confirmed deletion from the copy’s own server` |
| Announced once, only while focused | `offlineRetention.test.tsx` | `is shown inline for an old copy only, with accessible choices, announced once while focused`; `a suggestion that appears while another screen is in front is not announced, nor on return` |
| The schema migration preserves existing rows (sql.js) | `offlineSqlite.test.ts` | `a version-1 database is upgraded to version 2 additively: packages, parts, identities and decisions survive`; `a database from before the identity columns is upgraded once; its copies read as identity unknown (NULL)`; `retention choices are removed with the copy and with every copy` |

### Independent review fixes (H1, M-403, M-rejected-autounlock, M-delete-all, M-inflight-download, LOW)
All in `offlineGapsReview.test.tsx` unless noted. Red/green record: [red-proof-review-fixes.txt](red-proof-review-fixes.txt).

| Finding | Requirement | Test name(s) |
|---|---|---|
| H1 (row K) | Switching to B while offline locks A synchronously, before the credential changes; headers send B; A stays locked | `switch to B while offline: A locks synchronously, the request headers already send B, and A stays locked` |
| H1 | A cold start after the switch stays locked | `a cold start after the offline switch stays locked (binding gone, B persisted)` |
| H1 | Switch while `/v1/session` answers 5xx or malformed: locked | `switch while /v1/session answers %s: locked, A not readable` (5xx, malformed) |
| H1 | Online verify as B gives B's namespace (A locked); switching back to A online unlocks A | `then online: verify as B gives the B namespace (A locked); switching back to A online unlocks A` |
| H1 (E/F) | Same-owner re-sign-in from offline_trusted while offline keeps A readable, no remount | `F: re-signing in as the SAME owner from offline_trusted while offline keeps A readable (no lock, no remount)` |
| H1 | Download / legacy recovery in the switch window refused, nothing written | `a download started in the switch window is refused and writes nothing`; `legacy recovery in the switch window is refused and binds nothing` |
| H1 | Defence in depth: credential changed under a verified session | `defence in depth: the credential changed under a verified session (AuthClient switched directly) -> download refused, nothing written`; `defence in depth: legacy recovery with a credential that is not the verified one binds nothing` |
| H1 | Binding made durably unusable before B is persisted; both writes fail: B never persisted | `binding delete fails: it is marked rejected before B is persisted; delete AND mark fail: sign-in stops, B never persisted` |
| H1 | boot() never restores a development binding for another owner | `boot never restores a binding whose owner differs from the persisted development user (fail closed)` |
| H1 | Property model | `offlineGapsQaProperty.test.ts`: `P1–P4 over 400 seeded sequences of 30 operations, exercising every operation` (switch is a locking event) |
| M-403 | Permission 403 (CONSENT_REQUIRED, CURATION_FORBIDDEN, FORBIDDEN) does not lock; allowlisted 403 and 401 lock | `api client: 403 %s for the current credential does not lock or clear it`; `api client: 403 %s (allowlisted) locks`; `api client: 401 locks whatever its code`; `the allowlist is exactly the documented contract (ADR 0004)` |
| M-403 | Same rule in getTripStatus, /v1/session, reconciliation and legacy recovery | `getTripStatus: permission 403 is an error, allowlisted 403 and 401 are unauthorized`; `/v1/session verify: 403 CONSENT_REQUIRED is an error (access kept); 403 SESSION_REVOKED rejects`; `reconciliation: a permission 403 on a status check keeps the copy, does not lock, and asks`; `legacy recovery: a permission 403 does not reject the session and binds nothing`; `tripStatus.test.ts`: `403 FORBIDDEN (permission) -> error`, `403 SESSION_REVOKED (auth rejection) -> unauthorized`, `403 SESSION_REVOKED: kept, session locked, not asked`, `403 FORBIDDEN (permission, not an auth rejection): kept and asked` |
| M-rejected-autounlock (row G) | Rejected stays locked after a restart and a background 200; only explicit sign-in unlocks | `reject -> cold start -> background verify answers 200 -> still locked; explicit sign-in -> verified`; `within one run: rejected, then a background verify answering 200 keeps it locked`; `the app-wide session: AppState-style verify after an api 401 does not unlock`; property invariant P5 |
| M-delete-all (row L) | "Delete all my data" removes only this account's copies; others stay locked with keys and decisions; device-wide removal keeps its wording | `"Delete all my data": this account’s copy and key go; another owner’s and a legacy copy stay locked with keys and decisions`; `"Remove all offline copies from this device" keeps its explicit device-wide wording and still removes every copy` |
| M-inflight-download (QA F2/F3) | A manifest answer after sign-out/switch: no decrypt, touch, decision change or staging write | `refresh, %s while the manifest is in flight: LOCKED, zero open(), no touch, no decision cleared`; `first download, %s while the manifest is in flight: LOCKED, no staging row, no key` (sign-out, account switch) |
| LOW sign-out ordering | Sign-out ordering; a binding that cannot be deleted or marked leaves the separate signed-out marker (a failed AuthClient sign-out was NOT covered here: see L-b in the round-2 table) | `DevAuthClient.signOut deletes the stored user BEFORE writing the signed-out marker`; `DevAuthClient: deleting the stored user fails -> signOut surfaces the error; a marker left by any earlier partial sign-out wins over a stored user (fail closed)`; `session.signOut: binding delete AND rejected-mark fail -> a separate signed-out marker keeps a cold start locked; error surfaced; explicit sign-in clears it` |
| LOW locked screen | A locked copy's route decrypts nothing; copyFor reads one trip only | `opening a locked copy’s route makes zero open() calls even when other readable copies exist; size is shown`; `a legacy (unknown-origin) copy still gets the explicit recovery offer, with nothing decrypted`; `copyFor(trip) decrypts only that trip’s manifest, never other readable copies` |
| LOW repository trust | io.server() must be the verified binding; a caller context only restricts | `downloadPackage refuses an Io whose server() is not the session’s verified binding identity; nothing written`; `loadOfflineTrip / listCopies / copyFor with a caller-supplied verified context while the live session is signed out: locked, nothing decrypted`; `a caller-supplied context may still be MORE restrictive than the live session` |

### Independent review fixes, round 2 (H-R1, L-a … L-f)
All in `offlineGapsReview2.test.tsx` unless noted. Red/green record: the "Review round 2" part of [red-proof-review-fixes.txt](red-proof-review-fixes.txt).

| Finding | Requirement | Test name(s) |
|---|---|---|
| H-R1 (row K) | A background verify during the sign-in switch window never re-unlocks A for credential B | `switch window: background verify must not unlock A for credential B (reviewer reproducer)`; positive controls: `positive control: background verify started in the window, answered as A after client.signIn() switched to B: stale`, `positive control: a background verify sent as A BEFORE sign-in started, answered before client.signIn(), is stale`, `positive control: a background verify sent as A before sign-in, answered after client.signIn(): stale` |
| H-R1 (a) | OIDC-shaped client: the AppState verify during the browser sign-in sends and writes nothing | `OIDC-shaped client: the AppState verify fired during the browser sign-in is stale, sends nothing, writes nothing` |
| H-R1 (a) | Concurrent double sign-in never readable for another owner than the current credential | `concurrent double sign-in (%s): never readable for another owner than the current credential` (both orders) |
| H-R1 (b) | A same-credential promise that was not kept locks after `AuthClient.signIn()` | `(b) an AuthClient whose peekNextHeaders promised the same credential but switched: locked after client.signIn()` |
| H-R1 (c) | Credential invariant in `getAccessContext()` | `(c) the AuthClient switched directly (not through session.signIn): the session itself is no longer readable`; `(c) same with an OIDC-shaped client that can peek: switched token -> not readable at once`; changed expectations in `offlineGapsReview.test.tsx` (defence-in-depth tests) |
| E/F kept | Same-owner re-sign-in offline keeps A readable with no remount | `E/F stay green: a same-owner re-sign-in while offline keeps A readable with no remount`; `offlineGapsReview.test.tsx`: `F: re-signing in as the SAME owner ...` |
| L-a | Cancelled OIDC-shaped sign-in: fail closed while open, restored if the credential is unchanged | `cancelled browser sign-in with the credential unchanged: A is readable again (offline), the binding restored`; `failed sign-in that DID change the credential (token cleared): stays locked, nothing restored`; `a background verify during the cancelled sign-in changes nothing, and the restore still holds the invariant` |
| L-b (row D) | A failed sign-out never unlocks after a restart | `the development user cannot be deleted: sign-out fails, and a restart comes up signed out; a background verify unlocks nothing`; `the development user cannot be deleted AND the marker cannot be written: the binding is kept as rejected, so a restart stays locked`; `a background verify never leaves "none" while the signed-out marker is stored (boot could not read it)`; `after a successful sign-out the marker stays until the explicitly signed-in credential is verified (also by a later check of this run)` |
| L-c (row G) | A rejection that cannot be stored still locks a cold start | `status "rejected" AND the fallback delete fail: a signed-out marker keeps the next start locked` |
| L-d (row L) | "Delete all my data" reports kept copies, waits for downloads, explains locked copies | `copies kept (sign-in changed) or BUSY are reported with a generic message, not dropped`; `refuses to start while an offline download is running: nothing is deleted on the server or the device`; `the confirmation says copies of earlier app versions or other sign-ins stay locked and how to remove them` |
| L-e | Downloads re-check the credential before decrypting staged parts or deleting | `credential switched while the last part is fetched: no open() after the switch, nothing activated`; `credential switched, then PACKAGE_CHANGED: the staged download is not deleted (LOCKED, no retry)`; `credential switched during touch() of an up-to-date copy: the keep decision is not deleted` |
| L-f | No timer of this WP's tests outlives its test file | evidence in the red-proof file (temporary probe; residual warning from `offlineSqlite.test.ts`, not this WP) |

### Independent review fixes, round 3 (M-R3-1, L-R3-1 … L-R3-4)
All in `offlineGapsReview2.test.tsx` unless noted. Red/green record: the "Review round 3" part of [red-proof-review-fixes.txt](red-proof-review-fixes.txt). L-R3-2 and L-R3-3 are documentation decisions in ADR 0004 (no code change).

| Finding | Requirement | Test name(s) |
|---|---|---|
| M-R3-1 (rows F, K) | `boot()` restores nothing across a sign-in, and only a binding the restored credential is tied to | `boot awaiting headers() while a sign-in switches to B (offline): A is not readable with B, now or after a restart (reviewer scenario)`; `boot finishing while a sign-in is still pending restores nothing (stays locked)`; `an OIDC-shaped client that cannot tie its credential to the binding (no credentialSubject): a cold start restores nothing`; `a binding verified with subject A is not restored when the stored credential is for subject B`; positive control `positive control (F): the development client still restores its owner offline after a restart`; `authSession.test.ts`: `review M-R3-1: an active binding a plain NoAuthClient cannot tie to its credential (or one without a subject) is not restored` |
| L-R3-1 (row G) | A rejection during the sign-in window is kept; a cancelled sign-in does not restore the rejected owner | `reject() while a sign-in is pending, then the sign-in is cancelled: A is not restored; rejected, also after a restart`; positive control `positive control: without a rejection the cancelled sign-in still restores A (L-a)` |
| L-R3-2 (decision) | A sign-in the user started that completes after an explicit sign-out signs the user in; the account screen disables Sign out while a sign-in is busy | ADR 0004, "Sign-in that completes after a sign-out" (no new test) |
| L-R3-3 (decision) | If the signed-out marker cannot be deleted after a successful explicit sign-in, later cold starts come up `signed_out` until an online explicit sign-in deletes it | ADR 0004, "Signed-out marker" (no new test) |
| L-R3-4 | Downloads re-check the credential before purging an unreadable copy or deleting an unfinished download | `credential switched while the active copy is checked and found unreadable: the copy is not purged`; `credential switched before an older unfinished download is dropped: it is not deleted`; `credential switched while an unfinished download is checked and found unreadable: it is not deleted`; positive control `positive control: with the credential unchanged an unreadable active copy is still purged and re-downloaded` |

Fixture change (M-R3-1): the `authSession.test.ts` session fixture and one client in `offlineGapsReview.test.tsx` now implement `credentialSubject()` and seed bindings with it. A plain `NoAuthClient` now restores nothing, so without this the boot tests would pass vacuously. No assertion was relaxed.

### Gate results
Commands, exit codes and counts are recorded in each slice's commit message and in the WP report.
- Final run for this skeleton: `npx jest --ci`, 25 suites, 552 tests, exit 0.
- After the review fixes: `npx jest --ci`, 28 suites, 636 tests, exit 0.
- After the round-2 fixes: `npx jest --ci`, 29 suites, 661 tests, exit 0.
- After the round-3 fixes: `npx jest --ci`, 29 suites, 673 tests, exit 0.
- After the native-acceptance fixes D2 (`401e66b`) and D1 (`707e24a`): `npx jest --ci`, 31 suites, 685 tests, exit 0 (30 suites, 679 tests, after D2 alone).
- `npm run lint`: exit 0.
- `npm run typecheck`: exit 0.

## 2. Red proofs
Each test was written black-box, run on the unmodified code (failing), then run again unchanged after the fix (passing).
- [red-proof-access.txt](red-proof-access.txt): access policy. 7/7 failing at `5aaf1b9`, green at the fix.
- [red-proof-retention.txt](red-proof-retention.txt): age never deletes a copy. 2/2 failing at `e0b640a`, green after slice 7.
- [red-proof-review-fixes.txt](red-proof-review-fixes.txt): independent review fixes, rounds 1, 2 and 3. One round-3 reproducer (M-R3-1, reviewer scenario) had one assertion replaced between its red and green runs; the file's "Round 3 note" section says which and why. Each reproducer was run red on the commit before its fix and green on the fix commit (positive controls noted per section). The seeding helper of `offlineAccessRedProof.test.ts` now goes through `downloadAs` (test infrastructure only; its assertions are unchanged).
- The same file, sections D2 and D1: the native-acceptance defects. `coldStartVerify.test.tsx` was 3 of 6 failing with `session.ts` stashed and 6 of 6 green at `401e66b`. `localTestBuildPlugin.test.ts` was 5 of 6 failing with the plugin stashed and 6 of 6 green at `707e24a`. Both harnesses were iterated before their recorded red run, and the recorded red and green runs used the same test file; this is disclosed in the file.

## 3. Native Android acceptance
### 3.1 Emulator run, 2026-12-13
**Status: 14 of 15 scenarios PASS; scenario 15 (TalkBack) is PARTIAL; 2 defects found (D1, D2).** This is emulator evidence. It is not physical-device evidence. D1 and D2 were fixed afterwards (`707e24a`, `401e66b`) with Jest proof only; both native re-checks are pending (see 3.3).

Evidence is in [`android/`](android/):
- numbered screenshots;
- `results.json`, with the database counts for each step;
- `steps.log`;
- `logcat-summary.txt`;
- `driver-attempts/`, which holds the screenshots of failed driver attempts (see 3.4).

Driver: `apps/mobile/e2e/offline_gaps_acceptance.py`, one `--step` at a time. It reuses `android_driver.py`, `offline_phase3.py` and `fault_proxy.py`.

**Environment**
- **Commit:** `77f7761`, branch `wp2/mobile-security-and-list-refresh`. Host: Windows 11.
- **Emulator:** a new AVD, `Pixel_9_wpgaps`. Image: `android-37.1;google_apis_playstore_ps16k;x86_64` (Android 17, API 37, 16 KB pages, no root). Serial `emulator-5556`, started with `-no-snapshot-save`. Its clock was 2026-12-13, EST.
- **Owner's environment untouched:**
  - `emulator-5554` (`Pixel_9_dev`), Metro on :8081 and the API on :8000 kept the same PIDs before and after.
  - Every adb command used `-s emulator-5556`.
  - See D1 for the one indirect contact with the owner's services.
- **Build:** a release variant with embedded JavaScript (`assets/index.android.bundle` present; `versionName` 0.1.0, flags `DEBUGGABLE`).
  - Prebuild and `./gradlew --no-daemon assembleRelease -PreactNativeArchitectures=x86_64` ran with `TRIP_LOCAL_TEST_BUILD=1`, `EXPO_PUBLIC_APP_VARIANT=development`, `EXPO_PUBLIC_API_URL=http://10.0.2.2:8012`, `EXPO_PUBLIC_DEV_USER=qa-owner-a` and `NODE_ENV=production`. The build took 5 min 45 s.
  - Afterwards, `expo prebuild` was run again without the flag. The generated (git-ignored) `android/app/build.gradle` and `AndroidManifest.xml` were then byte-identical to their state before the run.
- **Backend:** an isolated API on 127.0.0.1:8013, behind `fault_proxy.py` on 127.0.0.1:8012.
  - It ran with `APP_ENV=development` and a scratch SQLite database in the system temp folder: `alembic upgrade head`, then `scripts/seed_places.py`.
  - It was stopped between steps using only its own PIDs. The server instance id was the same across restarts.
- **Data:** synthetic only.
  - Owners `qa-owner-a` and `qa-owner-b`.
  - The pilot fixture, imported and published for A through the API (`X-Dev-User: qa-owner-a`), plus synthetic reservations.
- **Workaround for D1 (test harness only):** the app data was cleared (`pm clear`) on the isolated emulator. The app's React Native `debug_http_host` preference was then set to `127.0.0.1:9`, an unreachable port on the device. With that, the app loads its embedded bundle. From then on, the guest's `/proc/net/tcp` showed the app connected only to `10.0.2.2:8012`.

### 3.2 Results (scenarios of the WP run request)
| # | Scenario | Result | Evidence (`android/`) |
|---|---|---|---|
| 1 | Sign in as A in the development account panel, then download the pilot trip in the app | PASS. The database holds 1 active package with 3 parts and owner `qa-owner-a`. Integrity ok, `user_version` 2. 0 plaintext hits for the title, hotel names, `ZXCVBN` and Hoover Dam. 1 trip key in the secure store. | `01`, `02`; `results.json` "1" |
| 2 | Stop the isolated backend (own PIDs only) and turn on airplane mode | PASS (`airplane_mode_on=1`) | `results.json` "2" |
| 3 | Force-stop, then cold start | PASS. "Saved on this device" is listed. | `03` |
| 4 | A reads the copy offline | PASS. Days 1–7, private bookings and the masked confirmation are shown. The status reads "Offline: using your saved sign-in (qa-owner-a)". | `04` |
| 5 | "Expire session (test)", then an offline cold start | PASS. The copy is readable before and after the cold start (`offline_trusted`). | `05`, `06` |
| 6 | Sign out (offline) | PASS. The copy locks at once and becomes the generic "Locked offline copy · About 57 KB" row. No title, dates or trip id appear in any text or content-desc of the whole list. | `09`; first attempt `driver-attempts/08` |
| 7 | Backend back; sign in as B | PASS. B is verified. B's trip list is empty ("No trips yet"). Only the generic locked card is shown. No A title, dates, trip id, booking or "qa-owner-a" appears anywhere on the scrolled list, in text or content-desc. | `10` |
| 8 | `am start -a VIEW -d tripcompanion://trip/<tripIdA>/offline` as B | PASS. The generic locked screen shows (size only, "saved by a different sign-in or server"). Nothing was decrypted on screen. | `11` |
| 9 | Sign in as A again | PASS. The copy is intact and readable. | `12` |
| 10 | "Simulate rejection (test)", then pull to refresh | PASS. The server returned real 401s (`GET /v1/session` and `/v1/trips` in the uvicorn log). The status reads "Session ended…". The locked card reads "Your session ended". | `20`, `21` (first run: `13`, `14`) |
| 11 | Copy and key preserved, access locked | PASS. While locked, the database (via `run-as`) held 1 package and 3 parts, 0 plaintext hits and 1 trip key. The card showed "About 57 KB". After a cold start the boot `/v1/session` returned **200**, yet the status stayed "Session ended" (row G: only an explicit sign-in lifts it). Pressing the account panel's Sign in made the copy readable, so the key was preserved. | `22`; `results.json` "11" |
| 12 | Interrupted refresh | PASS. The proxy dropped `parts/places`. The old copy stayed readable without the new reservation. The database held the active package plus 1 staging package (4 parts). The retry resumed and activated. Afterwards there was 1 package with 3 parts, and the new reservation was shown. | `30`, `31` |
| 13 | Retention | PASS. The trip ended 2026-10-27, which is 47 days before the device date, so the clock was not changed. The card offered Keep, Remove and Decide later. Decide later hid it and stored 1 retention row. After a cold start the card stayed hidden and the copy was kept. The run before scenario 12's new package also showed that a new package clears the choice (retention rows 1 → 0). | `32`–`34` (earlier run: `driver-attempts/25`–`27`) |
| 14 | B removes A's locked copy | PASS. The confirmation said "Remove locked offline copy? …" with no title, dates or owner. Afterwards there were 0 packages, 0 parts and **0 trip keys** in the secure store. A, signed in again, still sees the trip on the server and has no offline copy. | `38`, `39`, `41` |
| 15 | TalkBack | **PARTIAL.** With TalkBack 17 enabled, the content-desc of the locked card ("Sign in to open locked offline copy 1", "Remove locked offline copy 1 from this device"), the remove dialog and the account panel contain no title, dates, trip id or other owner: **PASS**. Announcements "only on the focused screen": **PENDING** (see 3.3). | `50`–`52`; `results.json` "15" |

**Logcat** (`android/logcat-summary.txt`, the whole run):
- App-process lines contain 0 occurrences of the trip title, trip id, booking names, the confirmation, place names, either owner id, or `X-Dev-User`.
- 0 `ReactNativeJS` errors or warnings, 0 fatal exceptions, 0 ANRs, 0 crash-buffer entries, 0 transaction errors.
- Device-wide hits of those strings come only from the test tooling: uiautomator's `AccessibilityNodeInfoDumper` and `adbd` echoing the driver's own commands.

### 3.3 Defects and findings (not fixed here: acceptance only)
- **D1 (High, test recipe; a build-safety risk). The `TRIP_LOCAL_TEST_BUILD=1` "release" APK runs Metro's JavaScript whenever Metro is reachable.**
  - **Cause:**
    - `plugins/withLocalTestCleartext.js` sets `debuggable true` on the release build type.
    - AGP derives `BuildConfig.DEBUG` from `debuggable`.
    - `MainApplication.getUseDeveloperSupport()` returns `BuildConfig.DEBUG`.
    - So developer support is on, and the app loads its bundle from `10.0.2.2:8081` whenever Metro answers. It falls back to the embedded bundle only when Metro is down.
  - **Observed:** the first launch on the isolated emulator connected to the owner's Metro (:8081) and the owner's API (:8000).
    - Guest `/proc/net/tcp`: app uid → `0A020202:1F91` and `:1F40`. My proxy on :8012 received nothing.
    - It sent only read requests (`GET /v1/session`, which answered 404 there, and `GET /v1/trips` as `qa-owner-a`, which listed a trip on the owner's server). No write was made.
    - The app was force-stopped within minutes.
    - Evidence: `D1-release-apk-used-owner-metro-and-api.png`; logcat `Packager connection already open` (87 lines).
  - **Repro:** build per the incident recipe; keep any Metro on host :8081; install on an emulator; launch. `adb shell cat /proc/net/tcp6` shows the app uid connected to `…0202000A:1F91`.
  - **Impact:** the incident document's earlier release-variant runs were valid only because Metro was stopped. Any future run of that recipe with Metro up is not testing the embedded bundle.
  - **Suggested fix (for the implementer):**
    - Override `getUseDeveloperSupport()` for the test build, for example with a `buildConfigField` flag.
    - Or keep `debuggable` off and inspect the database another way.
    - Document the Metro-down precondition in the meantime.
  - **Fix status (after the run): code fixed, native verification PENDING.**
    - `707e24a`: with `TRIP_LOCAL_TEST_BUILD=1`, `plugins/withLocalTestCleartext.js` rewrites `getUseDeveloperSupport()` in `MainApplication.kt` to `false`. The release variant stays debuggable, so `run-as` still works.
    - Without the variable, it restores the template line. If that line is not found, the prebuild fails.
    - Only the tracked plugin changed; generated `android/` files were not edited.
    - Proof: `src/__tests__/localTestBuildPlugin.test.ts`, 6 tests, red then green (`red-proof-review-fixes.txt`). It checks the generated source text only.
    - Expo's release-variant `expo-dev-launcher` registers no host handler, so `MainApplication`'s override is the value used. That is from reading the source, not device evidence.
    - **Pending:** prebuild and build the test APK again; launch it with Metro running; confirm there is no app connection to `:8081`. Until then, use the workaround at the top of this document.
- **D2 (Medium, product). An online cold start does not promote `offline_trusted` to `verified`.**
  - **Repro:**
    1. Signed in as A with a copy, backend reachable, `am force-stop` and launch.
    2. The app sends exactly one `GET /v1/session`, and it answers 200 (uvicorn log).
    3. 30 s later the account panel still reads "Offline: using your saved sign-in (qa-owner-a)". The trip's offline panel shows "Refresh offline copy" disabled with "Sign in to download offline copies".
    4. Sending the app to the background and back (the AppState verify) promotes it to "Signed in as qa-owner-a". So does pressing Sign in.
  - **Evidence:** `D2-online-cold-start-stays-offline-trusted.png`; `driver-attempts/24` (refresh disabled).
  - **Expected (ADR 0004):** a background `/v1/session` 200 for the current credential moves `offline_trusted` to `verified`. Only `rejected` is sticky.
  - **Root cause:** not determined. The boot-time `session.verify()` in `app/_layout.tsx` (called right after `session.boot()`) apparently returns `stale` or `error` without applying the answer.
  - **Impact:** downloads, refreshes, reconciliation and legacy recovery are unavailable after every cold start until the app is backgrounded or the user signs in again.
  - **Root cause (found after the run):** the background verify started by AppState, not the boot-time one.
    - Android's `AppStateModule.onHostResume()` emits `active` on every resume, cold start included.
    - The root layout's listener is registered before `session.boot()` resolves. That verify started from the pre-boot `none` state.
    - Boot's restore to `offline_trusted` bumped the generation, so the 200 answer was discarded as `stale`. The post-boot `session.verify()` joined that same in-flight check.
    - If the check finished before boot read the binding, it bypassed boot. It could then lift a persisted rejection without an explicit sign-in, which is the same root cause and a security hole.
  - **Fix status: code fixed, native re-check PENDING.**
    - `401e66b`: `boot()` is single-flight, and a background verify waits for a running boot. Explicit sign-in and every ADR 0004 rule are unchanged.
    - Proof: `src/__tests__/coldStartVerify.test.tsx` renders the real root layout. 6 tests went red then green (`red-proof-review-fixes.txt`). They include a persisted rejection that stays rejected and a sign-out that stays signed out on an online cold start.
    - The device timing is inferred from React Native's source; it is not device evidence.
- **Observation (not a defect):** after an account switch (A, `offline_trusted` → B), the trip list was not always scrolled back to its top. The content was correctly locked.

### 3.4 Driver repairs during the run (test code only)
Each of these is a failed attempt of the driver, not of the app. Their screenshots are in `android/driver-attempts/`, and `results.json` lists them under `driver_attempts`.
- **s6:** the account status was below the fold after the remount.
- **s11:** the in-memory "Stop simulating" flag was gone after a restart; the size line was off-screen; the driver pressed the locked card's "Sign in" (which opens the Account screen) instead of the panel's.
- **s12:** D2 disabled the refresh; the explicit Sign in is now done first.
- **s14:**
  - Gboard's stylus onboarding covered the app; handwriting was turned off on the isolated emulator.
  - A text field kept the earlier "qa-owner-b", so one sign-in went to the synthetic id `qa-owner-bqa-owner-a` on the scratch server. The field is now cleared first.
- **s15:**
  - TalkBack swallows one-finger swipes, so the driver now scrolls with TalkBack off.
  - A one-time "Allow Android Accessibility Suite to send you notifications?" dialog appeared; "Don't allow" was pressed.
- **TalkBack announcements:** three instrument attempts failed:
  - `uiautomator events` without TalkBack (Android dispatches no announcement then);
  - `uiautomator events` with TalkBack (5 events in 20 s, none from the app);
  - logcat (TalkBack logs no speech without its developer settings).
  - This sub-check is therefore PENDING.

### 3.5 Limitations
- **An emulator is not a physical device:**
  - the Keystore here is not hardware-backed;
  - the secure store was not tested across a device reboot;
  - no real TalkBack speech was heard;
  - touch, battery and background location were not exercised.
- **TalkBack announcements** (retention advice announced once, only while the list is focused) are not verified natively.
- **D1 workaround:** the app ran with developer support on (dev-support code paths active) but with the embedded production bundle. A run with `debuggable` off, or with D1 fixed, would remove that difference.
- **Not run here** (rows of the drafted list below):
  - 3 C (another API URL or a rebuilt server database);
  - 10 and 11 I (legacy copies from an earlier build);
  - 14 (schema upgrade from a version-1 build);
  - 15 (confirmed server deletion after Keep);
  - 16 K offline account switch, beyond the online A→B switch in scenarios 7 and 14;
  - 18 L ("Delete all my data" with another owner's copy).
- **No iOS build exists.**

### 3.6 Drafted scenario list (from the policy), with this run's coverage

The scenario list below was drafted from the policy and slices because the WP's own 15-scenario list was not in the repository. Reconcile it with the WP list before the run.

| # | Scenario | Expected | Result |
|---|---|---|---|
| 1 | A: download a trip, enable airplane mode, force-stop, reopen | The copy opens offline | PASS (3.2: 2–4) |
| 2 | B: switch the development user to another owner and verify | The copy shows as a generic locked row; TalkBack reads no title or dates | PASS (3.2: 7); TalkBack labels PASS, speech not verified (15) |
| 3 | C: point the build at another API URL, or use a rebuilt server database | The copy is locked; no status request is made for it | PENDING (not run) |
| 4 | D: sign out while the copy is open | It locks at once, the app returns to the trip list, and the copy and key are kept | PARTIAL: signed out from the list right after reading the copy (3.2: 6), not with the copy screen in front |
| 5 | E: sign in again as the same owner | The copy is readable again | PASS (3.2: 9, 11) |
| 6 | F: offline cold start after the credential expired | The copy is readable through the saved binding | PASS (3.2: 5) |
| 7 | G: simulated rejection (401) after reconnecting, then restart | The copy stays locked across the restart; the "Session ended" message is shown | PASS (3.2: 10, 11) |
| 8 | G: server unreachable or timing out on reconnect | No change; the copy is readable | PASS for offline/unreachable (3.2: 3–5); a timeout on reconnect not run |
| 9 | H: fresh install, or the binding is missing from the secure store | Every copy is locked | PENDING (not run) |
| 10 | I: a legacy copy from an earlier build whose package is unchanged on the server, then "Check if this copy is mine" | It becomes readable; nothing happened before the tap | PENDING (not run) |
| 11 | I: a legacy copy whose server package has changed, then "Check if this copy is mine" | The generic message is shown and the copy stays locked | PENDING (not run) |
| 12 | J: remove a locked copy | A confirmation appears; the copy and key are gone; the server trip is unchanged | PASS (3.2: 14) |
| 13 | Retention: a copy of a trip that ended more than 30 days ago | One inline suggestion, no notification; Keep, Decide later and Remove behave as documented; announced once, only on the focused list | PARTIAL: card, Keep/Remove/Decide later shown, Decide later hides it (3.2: 13); announcement PENDING |
| 14 | Schema upgrade: install this build over a version-1 build that has saved copies | Copies, keep decisions and identities are preserved; user_version is 2 | PENDING (not run) |
| 15 | Confirmed server deletion after a retention Keep | The copy is removed and the notice is announced once while the list is focused | PENDING (not run) |
| 16 | K: signed in as A with a copy, airplane mode, sign in as development user B | A's copy locks at once; after a force-stop and reopen (still offline) it stays locked; back online, B is verified and A's copy stays locked | PENDING (online switch only, 3.2: 7 and 14) |
| 17 | G: simulated rejection, then restart online without tapping Sign in | Stays locked ("Session ended") until Sign in is tapped | PASS (3.2: 11: cold start, boot /v1/session 200, still locked until Sign in) |
| 18 | L: "Delete all my data" with a copy of another development user on the device | Only this account's copy is removed; the other copy stays as a locked row with its size | PENDING (not run) |

## 4. WP-OFFLINE-GAPS-FINAL: native acceptance on the final APK (2026-12-14)
Evidence: [`final/`](final/) (`results.json`, `steps.log`, numbered screenshots, `netwatch-summary.txt`, `decoy-metro-hits.txt`, `d1-logcat-*.txt`). Driver: `apps/mobile/e2e/final_acceptance.py`, one `--step` at a time. Earlier attempts are kept for the record:
- `final/run1-cd29e1a/`: the APK before the D2 label and review fixes; `d2_slow` failed there (see 4.4).
- `final/run2-14f8939-emulator-starved/`: every step timed out waiting for the app to start. The 4 GB emulator was CPU-starved by concurrent host test runs; it was restarted with 6 GB.

### 4.1 Build and environment
| Item | Value |
|---|---|
| Final APK | commit `a4ca44d`, `assembleRelease` (x86_64), test-build flags as in the recipe note at the top; SHA256 `eb9760676bc5308b321a56bf595dc1748134f0bda30d61e4b37b0fe73cf3c77f` |
| Embedded bundle | `assets/index.android.bundle`, SHA256 `d9070d8b3d39796db2509fb830c057508cb4425934f415560c18505482e6b52d`. Contains `10.0.2.2:8012`; no `10.0.2.2:8000` or `localhost:8000`; contains this WP's strings (status label, removal wording, v3 migration) |
| Application id / flags | `com.example.aitripcompanion`, versionName 0.1.0, `DEBUGGABLE` (for `run-as` inspection); `MainApplication.getUseDeveloperSupport() = false` in the generated source |
| Previous-version APK (N5) | commit `9ced6fd`, same recipe, SHA256 `d998d90f85c8b70963ea5ddea76a573d0dffe22caad7f0c3b1749c66da01a8a8` (schema v2) |
| Built in | a separate git worktree, so the owner's `apps/mobile/android` and Metro tree were not touched |
| Emulator | `Pixel_9_wpgaps` (Android 17, API 37), `emulator-5556`, `-no-snapshot-save`, 6 GB |
| Servers | server A `127.0.0.1:8013` and server B `127.0.0.1:8014` (each with its own scratch SQLite and a different server instance id), behind `fault_proxy.py` on `127.0.0.1:8012`; decoy Metro on `127.0.0.1:8091` (D1 only) |
| Owner's environment | `emulator-5554`, Metro :8081 (PID 78256) and API :8000 (PID 79992): same PIDs before and after, never addressed |
| Data | synthetic: `qa-owner-a`, `qa-owner-b`, the pilot fixture |

### 4.2 Network isolation (whole run)
- **Guest watcher:** a watcher polled the guest's `/proc/net/tcp{,6}` every second for the whole run. It saw **0** sockets to :8081, :8000 or :8091. Every app uid (one per reinstall) connected only to `10.0.2.2:8012` (`final/netwatch-summary.txt`; the other uids are Android system services).
- **Decoy Metro:** it logged 3 hits, all from my own `curl` checks (timestamps before the D1 launch at 01:41:44) and none from the app (`final/decoy-metro-hits.txt`).
- **Proxy:** it refuses any upstream that is not a loopback test server, and refuses :8000. Checked: a control file naming `127.0.0.1:8000` was refused without contacting it.

### 4.3 Results
| Step | Result | Evidence |
|---|---|---|
| **D1** fresh install, launched with the decoy Metro answering at `debug_http_host` | PASS. The JS ran ("Running main") from the embedded bundle. Logcat has 0 packager or dev-server lines (the original defect logged 87 "Packager connection" lines). The decoy got 0 hits from the app. The fresh database is at `user_version` 3 | `05`, `d1-logcat-react-lines.txt` |
| **D1** cold start with no Metro at all | PASS | `06` |
| **D2** online cold start | PASS. "Signed in as qa-owner-a." after 11 s and unchanged 5 s later; "Refresh offline copy" enabled | `08`, `09` |
| **D2** backend unavailable (proxy upstream dead) | PASS. "Using your saved sign-in (qa-owner-a); not confirmed with the server yet."; copy readable | `10` |
| **D2** network unavailable (airplane mode) | PASS. Same label; copy readable | `11` |
| **D2** slow verification | PASS. With the answer after 25 s (beyond the 10 s verify timeout), the saved sign-in was kept for 35 s, the copy stayed readable and nothing locked. With the answer after 5 s: "Signed in as" | `12`, `13` |
| **D2** authoritative 401 `UNAUTHENTICATED` (every route) | PASS. Status "Session ended…" and locked card "Your session ended". Package, parts and key kept. A cold start after the server recovered still says "Session ended"; only an explicit Sign in unlocks | `20` |
| **D2** authoritative 403 `SESSION_REVOKED` | PASS (same as 401) | `21` |
| **D2** 403 `FORBIDDEN` (permission, not an auth rejection) | PASS. Saved sign-in kept, copy readable | `22` |
| **N1** offline account switch A → B | PASS. With A's copy open on screen: airplane mode, then a switch to B from the account route. Status: "Signed out. Offline copies … locked". Four presses of back, a relaunch, and deep links to `/trip/<A>/offline` and `/trip/<A>` show nothing of A (no title, dates, trip id, bookings or owner id in any text or content-desc). Package and key kept. Back online, A signs in again and reads the copy | `23`–`26` |
| **N2** same URL, different server instance (server B) | PASS. A verified on B: the copy is the generic locked card, nothing removed, recorded instance still A. Back on server A it is readable | `27`, `28` |
| **N3** confirmed deletion after Keep | PASS. Trip missing from the list plus status 503: the question appears. Keep stores the decision and the copy survives a cold start. The owner deletes the trip on the authoritative server; the tombstone (`state: deleted`, same instance) removes the copy and its key | `29`, `30` |
| **N4** account-specific deletion | PASS. A's and B's copies on the device. As B, "Delete all my data" (the confirmation names no other owner): the server has no trips for B; B's copy and key removed; A's copy and key kept; A signs in and reads it | `31`, `32` |
| **N5** previous APK → final APK | PASS. The upgrade lost nothing, assigned no owner and left no trip date on disk; the steps are listed below this table | `01`–`04` |
| **TalkBack** (section 7) | PARTIAL. Labels are generic; announcements could not be captured (details below this table) | `33`–`35`; `results.json` "TalkBack" |

**N5 steps:**
- **OLD APK:** A downloads A1 and A2. `user_version` is 2, the clear end date is SET, and the raw-byte probe finds the dates (positive control).
- **Legacy fixture:** A2 is turned into a legacy copy (identity NULL) with the app stopped.
- **Upgrade:** the final APK is installed over it.
  - `user_version` 3, integrity ok.
  - 2 packages, 6 parts and 2 keys: nothing lost.
  - Every clear end date is empty, and **0 trip-date bytes remain in `offline-packages.db*`, WAL included**.
  - A1 is readable. A2 is locked with its owner still NULL (no ownership assigned).
- **Recovery:** only the explicit "Check if this copy is mine" (a server-verified package match) bound A2 to A.
- **Fresh install:** covered by D1 above.

**TalkBack details:**
- **Labels:** with TalkBack on, as B with A's copy locked, every label of the list, the remove dialog and the account panel is generic: "Locked offline copy", "About 57 KB on this device", "Sign in to open locked offline copy 1", "Remove locked offline copy 1 from this device", "This copy was saved by a different sign-in or server." No title, dates, trip id, booking or other owner appears.
- **Announcements:** `uiautomator events` captured no announcement events during a cold start as B. This is the same tooling limitation as in 3.5.
- **Deferred:** "announced only on the focused screen" is **not verified natively**. It is deferred to physical-device acceptance: the automated focus tests pass, and the safety/privacy review accepted the deferral.

**Driver attempts** (failures of test code, not the app) are listed in `results.json` → `driver_attempts`. The three D2 rejection failures came from a first rule that rejected only `/v1/session`:
- The live proxy kept answering `/v1/trips` for A's own credential. The online list (server data, shown to the same user) therefore still showed A's trip, while the offline copy was correctly locked (`14`, `16`).
- The rule now rejects every `/v1/` route, as a revoked session does.

### 4.4 Findings of this run
- **Slow verify (wording fixed in `14f8939`).** `offline_trusted` also covers a server that is down or that answered after the 10 s `VERIFY_TIMEOUT_MS`.
  - The panel used to say "Offline: …" while the network was up. It now reads "Using your saved sign-in (owner); not confirmed with the server yet."
  - A timed-out check is not retried automatically until the app returns to the foreground or the user signs in (see the follow-up in the WP report).
- **Emulator load.** Under heavy host load, a 5 s answer can exceed the 10 s budget because the JS thread is starved. This was diagnosed with a throwaway instrumented build (`DIAG-not-for-acceptance.apk`, never committed).

### 4.5 Not verified here
- Physical device: keystore, reboot, background location, audio focus, notification permissions, and TalkBack focused-screen announcements.
- iOS: no build.

### 4.6 Release blockers and follow-ups (not done in this WP)
- **MVP release blocker: real OIDC.** Production and preview builds fail closed until it exists. They get `NoAuthClient`, so no sign-in and no offline copy unlocks. The API refuses development auth outside development/test, at boot and on every request. Three things stop the build configuration from enabling development auth in a release:
  - `plugins/withReleaseAuthGuard.js` checks at config time.
  - `resolveAppVariant` in `src/api/client.ts` checks at runtime.
  - Both are covered by Jest (`releaseAuthGuard*.test.ts`, `authSession.test.ts`).
- **Erasure race (privacy review M3, Medium) — resolved in WP-PROVIDERS-INTEGRATION.** "Delete all my data" used to decide which copies were this account's after `DELETE /v1/me` succeeded, so a rejection, sign-out or account switch in that window left them on the device, locked and encrypted. Now, before the request, `snapshotAccountCopies()` records every copy the current sign-in may read by trip id, package ids and stored identity (API base URL, owner id, server instance id), without decrypting anything. The request is sent only if the sign-in is still the one the snapshot was taken for. After a confirmed erasure (2xx), `removeErasedAccountData()` removes the copies: while the sign-in is unchanged through `removeAccountOfflineData()` as before; after a change through `removeSnapshottedCopies()`, which under the per-trip lock removes a copy (data, saved bookings, key, keep decisions, storage choice, questions, legacy snapshot) only if its rows still carry exactly the snapshotted identity and package ids. A copy of another identity is never touched, including another account's re-download of the same trip id (it keeps its data and key). A failed or unknown outcome (network error, timeout, 5xx, 401/403) removes nothing. The user is told whether the copies were removed; copies that could not be removed (busy, changed, store or key failure) are reported, never claimed as removed. Jest only (`accountErasureRace.test.tsx`, `sessionRejectionGate.test.tsx`); not device-verified.
- **Retired snapshot wipe is best-effort (privacy review M1, Medium, pre-existing).** `clearAllSnapshots` relies on its own index. Proposed fix: clear the whole kv-store database at startup and VACUUM it.
- **Re-verify after a timed-out check.** Retry `/v1/session` with a backoff while the app is in the foreground.
- **Jest "A worker process has failed to exit gracefully"** appears intermittently (3 of about 9 parallel full runs, QA). `--detectOpenHandles` shows no handle, and no single file reproduces it; it looks like slow worker shutdown under load. The 5 s default test timeout also flakes under heavy load. Track both. Do not force-exit.
- **PostgreSQL session TimeZone.** About 10 older curation tests fail when the PostgreSQL session TimeZone is not UTC (CI's container is UTC).
- **Every-open end-date blanking can block the store (acceptance review, Low).** If that `UPDATE` fails on a database already at v3 (disk full, read-only, corrupt page), the store does not open, so offline reading fails too. Proposed fix: keep the v3 upgrade strict and make the every-open pass best-effort.
- **Owner's local release configs:** with the git-ignored `.env` present, a local production/preview prebuild or `eas build --local` is refused by the guard (it sets `EXPO_PUBLIC_DEV_USER`); use `EXPO_NO_DOTENV=1` or a clean environment.
- **iOS:** expo-sqlite databases sit under Documents, which device backups include; exclude them from backup before an iOS release.

## 5. WP-OFFLINE-FINAL-CLOSURE: session-only rejection on the final APK (517c64f)
Native Android run, 2026-12-14 04:18–05:03 (EST). It re-runs the original D2 fault of section 4.3: only `GET /v1/session` is rejected, while `/v1/trips` and every other route keep answering 200 from the real server. It ran against the APK built from the fix commits `cdae709`, `e4e8ab4`, `8a15a37` and `517c64f` (ADR 0004, "Private online data after a rejection"). No application source was changed for this run. Evidence: [`closure/`](closure/). Driver: `apps/mobile/e2e/final_acceptance.py`, new `closure_*` steps, one `--step` at a time, with `--proxy-log`. This is **emulator evidence, not physical-device evidence**.

### 5.1 Build
| Item | Value |
|---|---|
| Commit | `517c64f`, built in a separate detached git worktree (`C:\co-pilot\wt-closure`, `npm ci` there; removed afterwards). The owner's `apps/mobile/android`, `node_modules` and Metro were not touched |
| Flags | `TRIP_LOCAL_TEST_BUILD=1`, `EXPO_PUBLIC_LOCAL_TEST_BUILD=1`, `EXPO_PUBLIC_APP_VARIANT=development`, `EXPO_PUBLIC_API_URL=http://10.0.2.2:8012`, `EXPO_PUBLIC_DEV_USER=qa-owner-a`, `NODE_ENV=production`; `npx expo prebuild --platform android --no-install`, then `./gradlew --no-daemon assembleRelease -PreactNativeArchitectures=x86_64` (BUILD SUCCESSFUL in 5 m 45 s) |
| APK | `C:\co-pilot\apk-final\closure-517c64f.apk`, SHA256 `6e4250a9b001e30ba5f233b766bffe38b2955f9bfbbb321bee26097149371959` |
| Embedded bundle | `assets/index.android.bundle`, SHA256 `bacc68534a946044966a95b06cacf18ff187ac47b7a3cf77ef532d88880b513f`. Contains "Your sign-in is not confirmed" (1) and `10.0.2.2:8012` (1); 0 occurrences of `localhost:8000`, `10.0.2.2:8000` or `10.0.2.2:8081` (`closure/build-info.txt`) |
| Developer support | generated `MainApplication.getUseDeveloperSupport() = false`; release variant `debuggable` (for `run-as` only) |

### 5.2 Environment
- **Emulator:** `Pixel_9_wpgaps` (Android 17, API 37), `emulator-5556`, `-no-snapshot-save -memory 6144` (MemTotal 6.0 GB). It was a fresh install, and `debug_http_host` was set to `127.0.0.1:9` (unreachable) before the first launch. The host was otherwise idle during native steps.
- **Servers:**
  - Server A: `127.0.0.1:8013`, uvicorn with `APP_ENV=development`. Its own scratch SQLite is `C:\co-pilot\scratch-closure\serverA.db` (`alembic upgrade head`, `scripts/seed_places.py`), and its instance id is `b8b89165-…`.
  - `fault_proxy.py` on `127.0.0.1:8012`, with control file `C:\co-pilot\scratch-closure\control.json`.
  - The proxy was restarted once, between (f) and the in-flight variants of (d), to serialise its log output (see 5.4). It used the same control file and log.
  - The driver set up data directly on :8013 (`X-Dev-User`). Synthetic data only: `qa-owner-a`, the pilot fixture.
- **Network isolation:** a guest `/proc/net/tcp{,6}` watcher ran for the whole run. It saw **0** sockets to :8081, :8000 or :8091; the app uid 10236 connected only to `10.0.2.2:8012` (`closure/netwatch-summary.txt`).
- **Owner's environment, unchanged:**

  | | Before | After |
  |---|---|---|
  | `adb devices` | `emulator-5554` | `emulator-5554` (`emulator-5556` stopped) |
  | Metro :8081 | PID 78256 | PID 78256 |
  | API :8000 | PID 79992 | PID 79992 |
  | PostgreSQL | service `postgresql-x64-18` Running; postmaster PID 8880 listens on **:7445**; nothing listens on :5432 | same |

  Every adb command used `-s emulator-5556`; `emulator-5554` was never addressed.

### 5.3 Results
"Private requests after the rejection" comes from the proxy's timestamped `ARRIVE`/`ANSWERED` lines: every request that arrived after the first rejection answer to `GET /v1/session`. Each step also has `logcat-<step>.txt` (app uid only) and `proxy-step-<step>.log`. Results and notes are in `results.json`, `state.json` and `steps.log`.

| # | Scenario | Result | Evidence (`closure/`) |
|---|---|---|---|
| a | Setup: A verified, pilot trip published and downloaded | **PASS.** "Signed in as qa-owner-a."; online card with title and "Open trip"; copy readable; 1 package, 3 parts, 1 key, 0 plaintext hits | `01`–`03`, `db-a.json` |
| b | **Original D2 fault:** only `/v1/session` → 401 `UNAUTHENTICATED`; `/v1/trips` 200 with the title in the body (`fault-shape-check-401.txt`) | **PASS** (details below this table) | `04`–`10`, `proxy-b-401.log`, `db-b-401.json`, `logcat-closure_b.txt` |
| c | Same with 403 `SESSION_REVOKED` (`fault-shape-check-403.txt`: `/v1/session` 403, `/v1/trips` 200) | **PASS**, as in (b). Rejection at 04:43:14.561, then only 4× `GET /v1/session`; 0 private requests; copy and key kept. Recovery: (e) and (f) again with suffix `-c403` PASS | `19`–`29`, `proxy-c-403.log`, `db-c-403.json`, `*-c403*` |
| d | Stale responses cannot restore access: 3 rounds of pull to refresh + "Retry loading trips" + background/foreground, with the rejection active | **PASS.** "Session ended…" in every round; no title or online card; the proxy received only 3× `GET /v1/session`, nothing else | `11`, `12`, `proxy-d-retries.log` |
| d | In-flight, cold start: `GET /v1/trips` delayed 8 s, `/v1/session` 401 | **PASS, with real overlap.** Trips arrived 04:37:44.293; rejection at 04:37:44.302; the trips **200 was answered at 04:37:52.311, after the rejection**. The list was not repopulated, status "Session ended…" | `17`, `proxy-d-inflight-cold.log` |
| d | In-flight, pull then foreground | **PASS, with real overlap.** Trips arrived 04:40:07.200; rejection at 04:40:10.270; the trips 200 was answered at 04:40:15.220. The list was not repopulated | `18`, `proxy-d-inflight-pull.log` |
| e | Rule removed (server answers 200 again); cold start and foreground **without** Sign in | **PASS.** Two `/v1/session` 200s (04:30:48, 04:31:49) and still "Session ended…" with the locked card; no private request was sent; copy and key kept | `13`, `14`, `proxy-e.log`, `db-e.json` |
| f | Explicit Sign in (development user qa-owner-a) | **PASS.** "Signed in as qa-owner-a."; the online list shows the trip; the offline copy opens (Days 1–7, private bookings, masked confirmation); `GET /v1/trips` resumes only after the sign-in's `/v1/session` | `15`, `16`, `proxy-f.log`, `db-f.json` |
| g | Realistic all-routes rejection (existing `d2_401`, `d2_403`), then explicit Sign in | **PASS** (both). "Session ended…"; package, parts and key kept; a cold start after recovery is still "Session ended"; Sign in → readable | `30`, `31`, `proxy-step-d2_401.log`, `proxy-step-d2_403.log` |
| h | 403 `FORBIDDEN` on `/v1/session` (permission) | **PASS.** "Using your saved sign-in (qa-owner-a); not confirmed with the server yet."; copy readable | `32` |
| h | Backend down (proxy upstream dead) / airplane mode | **PASS** (both). The same "Using your saved sign-in…" label after 15 s / 10 s; copy readable | `33`, `34` |

**Scenario (b) details:**
- **Status:** after background → foreground and after a cold start, "Session ended. Sign in again to open your offline copies."
- **List:** after foreground, two pulls to refresh and a cold start, it shows only "Your sign-in is not confirmed. Sign in, or try again when you are online.", "Retry loading trips" and the generic "Locked offline copy · About 57 KB". Neither the title nor "Open trip" appears in any text or content-desc of the scrolled list.
- **Deep links:** `tripcompanion://trip/<id>` shows only the not-confirmed message. `…/offline` shows the generic locked screen. The back stack and a relaunch also show no title, dates, trip id or bookings.
- **Proxy:** the rejection was answered at 04:22:08.392. Afterwards only 4× `GET /v1/session` arrived, **0 private requests**, and no non-session answer was in flight.
- **Database:** 1 package, 3 parts, **1 trip key**, binding kept, 0 plaintext hits.

**Logcat** (16 app-uid files): 0 occurrences of the title, trip id, booking names, confirmation, `qa-owner-a` or `X-Dev-User`. 0 `ReactNativeJS` errors or warnings, 0 fatal exceptions or ANRs.

**Answers to the closure questions:**
- **Did the original session-only rejection pass?** Yes, for both 401 and 403.
- **Did any private request reach the proxy after a rejection?** None, in any scenario. The only late private traffic was the two delayed `/v1/trips` requests sent *before* the rejection. Their 200 answers arrived after it and were not shown.
- **Were the copy and key preserved?** Yes, in every rejection scenario.
- **Did explicit sign-in restore access?** Yes, and only explicit sign-in did; background 200s did not.

### 5.4 Test-tooling changes and limitations
- **`fault_proxy.py`, test only:**
  - It now logs `proxy ARRIVE <time> METHOD PATH` and `proxy ANSWERED <time> STATUS METHOD PATH`.
  - It writes each line under a lock. Before the restart, concurrent threads merged 5 line pairs in `C:\co-pilot\scratch-closure\proxy.log`. All 5 lie before (b)'s rejection or after (f)'s sign-in, none inside a rejected window.
  - The driver's parser splits merged lines, and the counts were re-checked: 65 `ARRIVE` events = 65 raw occurrences. (b), (d) and (e) re-analysed with the fixed parser gave the same results.
- **Driver:**
  - New `closure_*` steps.
  - `--proxy-log` gives per-step app logcat (`logcat --uid`, uid from `cmd package list packages -U`, because API 37 `dumpsys` has no `userId=`) and per-step proxy excerpts. The first file, `logcat-closure_install.txt`, was re-captured by uid after this fix.
  - `--suffix` lets (e)/(f) run again after (c). Existing steps are unchanged.
- **Discarding the late answer, per layer:** natively, the late `/v1/trips` 200 not showing is the combined effect of the api client's discard (`SessionLockedError`) and `useLoad`'s generation drop. This run cannot tell which layer discarded it; Jest covers them separately (`sessionRejectionGate.test.tsx`).
- **Not covered here:**
  - An **emulator** only, not a physical device: no hardware keystore, reboot, real TalkBack speech or OEM networking.
  - **iOS** was not built.
  - The in-flight variant was run with a 401 only, not a 403.
