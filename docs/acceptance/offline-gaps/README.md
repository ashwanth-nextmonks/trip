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
| G: authoritative 401/403 locks and persists; transport errors do not | `offlineAccess.test.tsx`, `authSession.test.ts` | `G: authoritative %i after reconnect locks, persists across a cold start, keeps copy and key`; `G: %s after reconnect is not a rejection: access kept`; `a stale 401 from the previous identity does not lock the new one` |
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

### Gate results
Commands, exit codes and counts are recorded in each slice's commit message and in the WP report.
- Final run for this skeleton: `npx jest --ci`, 25 suites, 552 tests, exit 0.
- `npm run lint`: exit 0.
- `npm run typecheck`: exit 0.

## 2. Red proofs
Each test was written black-box, run on the unmodified code (failing), then run again unchanged after the fix (passing).
- [red-proof-access.txt](red-proof-access.txt): access policy. 7/7 failing at `5aaf1b9`, green at the fix.
- [red-proof-retention.txt](red-proof-retention.txt): age never deletes a copy. 2/2 failing at `e0b640a`, green after slice 7.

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
