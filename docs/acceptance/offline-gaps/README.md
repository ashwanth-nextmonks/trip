# WP-OFFLINE-GAPS: offline acceptance report (skeleton)

Branch `wp2/mobile-security-and-list-refresh`, not pushed. Design: [ADR 0004](../../adr/0004-offline-access-binding.md), the [ADR 0003 addendum](../../adr/0003-confirmed-deletion-tombstones.md#addendum-2026-12-13-wp-offline-gaps-tombstone-retention-and-the-identity-needed-to-delete), and [OFFLINE_PACKAGE.md](../../OFFLINE_PACKAGE.md).

**Scope of the evidence:**
- Everything below is **Jest simulation** (jest-expo, in-memory store, plus sql.js for the real SQLite store). It is not device evidence.
- Nothing native has been verified. The "Native Android acceptance" section is PENDING throughout.
- No iOS build exists.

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
- `npm run lint`: exit 0.
- `npm run typecheck`: exit 0.

## 2. Red proofs
Each test was written black-box, run on the unmodified code (failing), then run again unchanged after the fix (passing).
- [red-proof-access.txt](red-proof-access.txt): access policy. 7/7 failing at `5aaf1b9`, green at the fix.
- [red-proof-retention.txt](red-proof-retention.txt): age never deletes a copy. 2/2 failing at `e0b640a`, green after slice 7.
- [red-proof-review-fixes.txt](red-proof-review-fixes.txt): independent review fixes, rounds 1, 2 and 3. One round-3 reproducer (M-R3-1, reviewer scenario) had one assertion replaced between its red and green runs; the file's "Round 3 note" section says which and why. Each reproducer was run red on the commit before its fix and green on the fix commit (positive controls noted per section). The seeding helper of `offlineAccessRedProof.test.ts` now goes through `downloadAs` (test infrastructure only; its assertions are unchanged).

## 3. Native Android acceptance
**Status: PENDING.** No native run has been performed for WP-OFFLINE-GAPS, and nothing here is claimed. Fill this section in from a run of the Expo development build on an Android emulator or physical device, with evidence (screenshots, logcat excerpts and TalkBack notes) stored next to this file. Physical-device verification is required for the secure store across reboots, background/foreground transitions and TalkBack.

The scenario list below was drafted from the policy and slices because the WP's own 15-scenario list was not in the repository. Reconcile it with the WP list before the run.

| # | Scenario | Expected | Result |
|---|---|---|---|
| 1 | A: download a trip, enable airplane mode, force-stop, reopen | The copy opens offline | PENDING |
| 2 | B: switch the development user to another owner and verify | The copy shows as a generic locked row; TalkBack reads no title or dates | PENDING |
| 3 | C: point the build at another API URL, or use a rebuilt server database | The copy is locked; no status request is made for it | PENDING |
| 4 | D: sign out while the copy is open | It locks at once, the app returns to the trip list, and the copy and key are kept | PENDING |
| 5 | E: sign in again as the same owner | The copy is readable again | PENDING |
| 6 | F: offline cold start after the credential expired | The copy is readable through the saved binding | PENDING |
| 7 | G: simulated rejection (401) after reconnecting, then restart | The copy stays locked across the restart; the "Session ended" message is shown | PENDING |
| 8 | G: server unreachable or timing out on reconnect | No change; the copy is readable | PENDING |
| 9 | H: fresh install, or the binding is missing from the secure store | Every copy is locked | PENDING |
| 10 | I: a legacy copy from an earlier build whose package is unchanged on the server, then "Check if this copy is mine" | It becomes readable; nothing happened before the tap | PENDING |
| 11 | I: a legacy copy whose server package has changed, then "Check if this copy is mine" | The generic message is shown and the copy stays locked | PENDING |
| 12 | J: remove a locked copy | A confirmation appears; the copy and key are gone; the server trip is unchanged | PENDING |
| 13 | Retention: a copy of a trip that ended more than 30 days ago | One inline suggestion, no notification; Keep, Decide later and Remove behave as documented; announced once, only on the focused list | PENDING |
| 14 | Schema upgrade: install this build over a version-1 build that has saved copies | Copies, keep decisions and identities are preserved; user_version is 2 | PENDING |
| 15 | Confirmed server deletion after a retention Keep | The copy is removed and the notice is announced once while the list is focused | PENDING |
| 16 | K: signed in as A with a copy, airplane mode, sign in as development user B | A's copy locks at once; after a force-stop and reopen (still offline) it stays locked; back online, B is verified and A's copy stays locked | PENDING |
| 17 | G: simulated rejection, then restart online without tapping Sign in | Stays locked ("Session ended") until Sign in is tapped | PENDING |
| 18 | L: "Delete all my data" with a copy of another development user on the device | Only this account's copy is removed; the other copy stays as a locked row with its size | PENDING |
