# ADR 0004 — Offline access binding: who may read an offline copy

Status: accepted for the mobile app (WP-OFFLINE-GAPS slices 2–8), amended after the independent review (H1, M-403, M-rejected-autounlock, M-delete-all, M-inflight-download and the LOW findings) its second round (H-R1, L-a … L-f) and its third round (M-R3-1, L-R3-1 … L-R3-4). Date: 2026-12-13. Verified with Jest. Native Android acceptance was done on an emulator (`Pixel_9_wpgaps`, API 37): scenarios 1–14 PASS, scenario 15 (TalkBack) partial; see [the acceptance report](../acceptance/offline-gaps/README.md). It found D2: an online cold start stayed `offline_trusted`. That is fixed in `401e66b` (a background verify waits for `boot()`), proven in Jest only; the native re-check is pending. Physical-device acceptance is still pending. No iOS build exists.

Numbering note: the `wp-arch/providers` branch has its own ADR numbered 0003. When that branch lands, one of the two will need renumbering. This ADR does not renumber anything.

## Context
Offline copies hold private trip data: itinerary, saved places and the user's bookings. Each copy is sealed with a per-trip AES-256-GCM key in expo-secure-store (`docs/OFFLINE_PACKAGE.md`). Encryption protects the data at rest. It does not decide **who** may read it, because the app holds every key. Before this change, any person using the app on the device could open every copy: another development user, a build pointed at another server, or a copy saved before identities were recorded.

The app has no production sign-in yet. Development builds identify the user with `X-Dev-User`. Every other build uses `NoAuthClient` until OIDC lands. The decision must work today and stay valid when OIDC replaces development sign-in.

## Decision

### Identity namespace
A copy belongs to the namespace **(canonical API base URL, owner id, server instance id, trip id)**.
- **API base URL:** this build's `EXPO_PUBLIC_API_URL`, trailing slashes removed.
- **Owner id:** the server's internal `users.id`, as returned by `GET /v1/session`.
- **Server instance id:** the random per-database id (ADR 0003), also returned by `GET /v1/session`.

The client never derives the owner or the instance itself: not from settings, UI state or the development user id. Every package row stores all three fields in clear, set at staging and again at activation. A NULL field means unknown.

### Verified binding
`apps/mobile/src/auth/session.ts` keeps the last verified `GET /v1/session` answer as the **binding**.
- **Storage:** the secure store, key `trip.auth.offline_binding.v1`, readable only while the device is unlocked (`WHEN_UNLOCKED_THIS_DEVICE_ONLY`) and never backed up.
- **Contents:** `{v, api_base_url, owner_id, server_instance_id, auth_mode, verified_at, status, credential_subject?}`. It contains no token or other credential. `credential_subject` (review M-R3-1) is what the AuthClient's optional `credentialSubject()` returned for the credential `/v1/session` verified: an opaque, non-secret identifier of the identity the stored credential was issued for (absent when the client cannot tell).
- **Verified credential (memory only):** the session also keeps, in memory and never in storage, a fingerprint of the credential headers the binding was verified with (development: the `X-Dev-User` value; OIDC: the bearer header). A `/v1/session` answer binds only if the credential was not replaced while the request was in flight. At boot the fingerprint is taken from the AuthClient's restored credential.
- **Boot restore rule (review M-R3-1, fail closed):** `boot()` restores an active binding as `offline_trusted` only if the credential on disk is provably the one it was verified with. Development sign-in (`DevAuthClient`): the stored `X-Dev-User` equals the binding's `owner_id` (the development server echoes it), so row F keeps working. Any other client: `credentialSubject()` must return exactly the binding's `credential_subject`; a client without `credentialSubject()` (today `NoAuthClient`), or a binding without a subject, restores nothing and every copy stays locked until `/v1/session` verifies the credential online. `boot()` also restores nothing if a sign-in was pending when it started, or started or finished while it ran (it captures the sign-in epoch): the credential it read may already be the new one, and that sign-in's own verify decides. A binding left in storage by a sign-in that started from a locked state is therefore restorable only with its own credential.
- **Background checks wait for boot (native acceptance D2):** `boot()` is single-flight; a second call waits for the running one. A background `verify()` (AppState, account screen, the post-boot check) first waits for a running `boot()`. Android emits AppState `active` on the cold start, before `boot()` resolves. Without the wait, that check ran from the pre-boot `none` state. When boot then restored `offline_trusted` and bumped the generation, the check was discarded as stale, so an online cold start stayed `offline_trusted`. When the check finished first, it bypassed boot's reading of a persisted rejection. Explicit `signIn()` does not wait: boot restores nothing across a sign-in.
- **Signed-out marker:** `trip.auth.signed_out.v1` (no identity). Written first on **every** explicit sign-out (review L-b), and by a rejection that cannot be stored in the binding (row G). `boot()` then comes up `signed_out`, and a background verify never leaves `none` while the marker is stored or cannot be read, unless the user explicitly signed in during this run. Cleared once a credential the user explicitly signed in with after the sign-out is verified (the sign-in's own check or a later check of the same run). If that delete fails (review L-R3-3), it is not retried by a later run: every later cold start comes up `signed_out` (fail closed) until an online explicit sign-in is verified and deletes it; within the run that signed in, later checks retry the delete.
- **Sign-in that completes after a sign-out (review L-R3-2, decided):** a sign-in the user started that completes after an explicit sign-out signs the user in. The user initiated it, so its `/v1/session` check applies as for any explicit sign-in (and clears the marker). The account screen disables **Sign out** while a sign-in is busy (`AccountPanel`'s `busy` flag, the only caller of `session.signIn()` and `session.signOut()`), so the app offers no way to sign out while its own sign-in is still running.
- **Session states:**
  - `none`: no identity has been established.
  - `offline_trusted`: an active binding is persisted, but the live credential has not been checked this time.
  - `verified`: the server just confirmed the identity.
  - `rejected`: the server rejected the current credential (a 401, or a 403 with an allowlisted code; see "Which answers reject the credential"). This state is persisted. **Only an explicit sign-in leaves it**, also after a restart: a background check (boot, return to the foreground, the account screen) may receive a 200 but never unlocks.
  - `signed_out`: the user signed out explicitly.
- **Account switch:** `signIn()` compares the credential the AuthClient will use next (`peekNextHeaders()`, if the AuthClient can tell) with the verified one. Unless they are known to be the same, it locks synchronously (state `none`, new generation) and makes the stored binding unusable (deleted, else marked `rejected`; if both fail, sign-in stops before the credential changes), all **before** the AuthClient switches. Nothing is readable again until `/v1/session` verifies the new identity. Re-signing in as the same owner while `offline_trusted` (including offline) changes nothing. If `AuthClient.signIn()` then fails or is cancelled and the credential is provably unchanged (same fingerprint, same AuthClient, nothing else happened meanwhile), the binding is written back and the owner's copies are readable again as `offline_trusted` (review L-a: fail closed while the provider flow is open, recoverable if it is abandoned). After `AuthClient.signIn()` resolves, a session that is still readable (a known same-credential sign-in) must still carry the expected credential, otherwise it locks and the binding is made unusable.
- **Rejection during a sign-in (review L-R3-1):** `reject()` counts every call, also one that finds nothing readable because a sign-in is holding the session locked. If the sign-in then fails or is cancelled, the previous owner is **not** restored: the session becomes `rejected` for that binding and the rejection is persisted as in row G (only an explicit sign-in lifts it).
- **Sign-in epoch (review H-R1):** a counter incremented when a sign-in starts and again when its `AuthClient.signIn()` settles. While a sign-in is pending, a background `verify()` (boot, return to the foreground, which an OIDC browser sign-in itself triggers) does nothing and returns `stale`: no request, no state change, no binding write. Any `/v1/session` answer, background or explicit, is applied only if the credential it was sent with is still the current one, no sign-in is pending, and none started or finished since it was sent; a binding written by an answer that turned out stale is brought back in line with the live state.
- **Credential invariant (review H-R1):** the session is never readable while the credential the AuthClient sends right now differs from the one the binding was verified with. It is enforced in one place, on every `getAccessContext()` (so in every `decideAccess` path) and at the start of every session operation, whenever the AuthClient can tell its headers synchronously (`peekHeaders()`). A credential that is now empty was cleared outside the session (after a rejection): the session becomes `rejected`. Any other difference locks to `none` and makes the stored binding unusable. Without `peekHeaders()` the asynchronous checks (verify, `credentialIsVerified()` in downloads and legacy recovery) apply.
- **Generation:** a counter that changes synchronously, before any `await`, whenever the set of readable copies could change. That covers any move between a readable and a locked state, and a different binding. Long-running work captures the generation and re-checks it before it shows or writes anything: listing, opening, downloading, reconciliation, legacy recovery. When the generation changes, the root layout remounts the stack, returns to the trip list, clears open questions and drops cached keys.

### Authorization before decryption
`decideAccess(copy, ctx)` in `apps/mobile/src/offline/access.ts` is pure. Every reader calls it before decrypting anything: `listCopies`, `copyFor`, `loadOfflineTrip` and downloads. Readers always check the **live** session; a context passed by the caller can only restrict access further, never widen it, and the live generation is re-checked after decrypting. `copyFor` decrypts at most the requested trip's manifest, and the locked-copy screen decrypts nothing (it reads only that trip's stored size and rows).

Downloads and legacy recovery additionally require that the requests they send carry the verified credential (checked before the request where it can be told synchronously, and always before any write), that the identity a copy will be recorded with (`io.server()`) is exactly the verified binding, and that the sign-in did not change while the manifest request was in flight: that is re-checked as soon as the manifest arrives, before any stored copy is read, decrypted or written. Only `offline/package.ts` may import the decryption function, and ESLint enforces that. A locked copy is reported as `{kind: 'locked', tripId, packageId, sizeBytes}` plus an optional `unknownOrigin` flag. Its manifest is never opened. Reconciliation runs only while `verified`, and only for readable copies.

### Decision matrix (A–J)
| | Situation | Result | Mechanism |
|---|---|---|---|
| A | Same owner and same server (URL and instance); session `verified` or `offline_trusted` | Readable | `decideAccess` returns allowed |
| B | Another owner | Locked (`other_owner`). Never decrypted, no status request, no question | `decideAccess`; `listCopies` returns a locked view; reconciliation skips it |
| C | Another API URL or another server instance | Locked (`other_server`) | Same as B |
| D | Explicit sign-out | Every copy locked at once, also after a restart even if a sign-out step failed. Files and keys kept | `session.signOut()` sets `signed_out` synchronously, writes the signed-out marker, then deletes the binding (if that fails: marks it `rejected`). If the marker cannot be written the binding is kept as `rejected` instead. A failure to clear the binding or the AuthClient's credential is shown |
| E | Signed in again and verified as the same owner | Readable again | `verify()` stores a matching binding (state `verified`) |
| F | Live credential expired or unreachable, including an offline cold start | Readable through the saved binding, if the credential on disk is tied to it (development: same user; other clients: same `credentialSubject()`) | `boot()` reads an active binding and sets `offline_trusted` under the boot restore rule (review M-R3-1). Transport errors, timeouts, 5xx and malformed answers never change the state |
| G | Authoritative rejection of the **current** credential: a 401, or a 403 whose code is in `AUTH_REJECTION_CODES` | Locked until the user **explicitly** signs in again, also after a restart; a background check answering 200 does not unlock. Copy, bookings and key kept. A permission 403 (e.g. `CONSENT_REQUIRED`, `CURATION_FORBIDDEN`) changes nothing | `reject()` persists `status: 'rejected'`; if that write fails the binding is deleted, and if that fails the signed-out marker is written. **Best effort:** if all three secure-store writes fail, the lock holds only until the app restarts. The api client calls it only if the rejected headers are still the current ones. Background `verify()` never leaves `rejected`; only `signIn()` does. A rejection reported while a sign-in is pending is kept: a cancelled sign-in then locks as `rejected` instead of restoring (review L-R3-1) |
| H | No established identity: first launch, or the binding is missing, unreadable or for another API URL | Every copy locked | `boot()` sets `none` |
| I | Any identity field NULL (a copy saved by an earlier build) | Locked (`unknown_origin`). Never adopted on sign-in | Recovery only through the explicit **Check if this copy is mine** action, while `verified`, under the per-trip lock, without decrypting the copy. Rules: the manifest fetched as the verified owner must carry the same `trip_id` and exactly the stored `package_id`, and the binding's instance if the manifest names one. Generation and state are re-checked, then `bindLegacyIdentity` atomically fills only the NULL fields and refuses a row whose known fields differ. Every failure changes nothing and shows one generic message |
| J | The user removes a locked copy | Removed after confirmation; its key is destroyed. The server is not changed | `LockedCopyCard`, which calls `removeTripOffline` (purge plus `destroyKey`) |
| K | Account switch (another development user, or any sign-in whose next credential is not known to be the verified one), whatever the network does: unreachable, timeout, 5xx or malformed `/v1/session`, and whatever background checks run meanwhile | The previous owner's copies lock at once and stay locked, also after a restart. Downloads and legacy recovery are refused in the window. The new owner's copies open only after `/v1/session` verifies the new identity. A cancelled sign-in with the credential unchanged restores the previous owner | `session.signIn()` locks and makes the binding unusable before the AuthClient switches; the sign-in epoch keeps background checks from applying in the window; the credential invariant fails closed on any other interleaving; `boot()` restores a binding only for a credential tied to it, and nothing across a sign-in (review M-R3-1) |
| L | "Delete all my data" (account erasure) | Only the copies this sign-in may read are removed, with their bookings, keys, keep decisions, storage choices, legacy snapshots and questions. Locked copies (earlier app versions, other sign-ins, servers) stay, and the confirmation says how to remove them; "Remove all offline copies from this device" still removes everything and says so. Refused while an offline download is running. Copies of this account that could not be removed are reported, generically | `removeAccountOfflineData()` returns `{removed, kept}`, re-checking each copy under the per-trip lock (`removeTripIfReadable`); `offlineWorkRunning()` gates the start |

### Which answers reject the credential
- A **401** for the current credential is always authoritative.
- A **403** rejects the credential only when its error code is in `AUTH_REJECTION_CODES` (`apps/mobile/src/api/client.ts`): `UNAUTHENTICATED`, `SESSION_REVOKED`, `ACCOUNT_DISABLED`. Every other 403 is a permission answer about one request (for example `403 CONSENT_REQUIRED` from `api_v1.py`, or `CURATION_FORBIDDEN`) and never locks the session or clears the credential.
- The same rule applies in the api client, in the trip-status check (`getTripStatus`: an allowlisted 403 is `unauthorized`, any other 403 is `error`), in `GET /v1/session` verification and in legacy recovery.
- This allowlist is part of the server/OIDC contract below: the server must use one of these codes, and only these, when it refuses a credential with 403.

A confirmed deletion from the copy's own server (ADR 0003) also requires the verified identity at the moment of deletion. Under the per-trip lock, just before the purge, the run re-checks that the generation is unchanged, the state is still `verified` and the copy is still readable.

### Threat model
**In scope:**
- Another person, or another development identity, using the same app on the same device.
- A build pointed at another server, or at a database rebuilt from scratch.
- Leftover copies from earlier builds.
- Stale or late network answers racing an identity change.
- A server that answers 401/403.

**Protections:**
- Locked copies are never decrypted.
- The UI shows no title, dates, trip id, owner or server for a locked copy, on screen or in accessibility labels, and never announces one.
- Downloads and recovery are refused, and nothing is overwritten, unless the session is `verified`.
- Decrypted text read for an earlier generation is dropped.

**Explicit non-goals:**
- **Rooted or jailbroken devices,** or an attacker with code execution in the app process. Such an attacker can read the secure store and the SQLite file.
- **OS screenshots and the app-switcher thumbnail.** No FLAG_SECURE or iOS snapshot protection exists yet.
- **Memory forensics** on a running or suspended process.
- **An unlocked device with a valid binding.** Whoever holds the unlocked phone while the binding is `offline_trusted` or `verified` can read that owner's copies. This is the purpose of offline access.
- **Plaintext metadata in SQLite.** `trip_id`, `package_id`, `state`, `trip_end_date`, timestamps, sealed sizes, the identity columns, keep decisions and retention choices are stored in clear. A device-level attacker can learn that a trip exists, when it ends and roughly how large it is, but not its content.

## Consequences
- **Production and preview builds lock every copy until OIDC lands.** They use `NoAuthClient`, so `GET /v1/session` cannot verify anyone. This is deliberate: failing closed is better than guessing an owner.
- **Development verification is only the development server echoing `X-Dev-User`.** It shows that the binding and locking mechanics work. It is not authentication.
- **Legacy recovery has a limit.** A legacy copy whose content no longer matches the server's current package (a different `package_id`) cannot be recovered. The user can remove it from the device and download the trip again.
- **The development variant is chosen at build time from the environment.** A local release build made with `EXPO_PUBLIC_APP_VARIANT=development` ships the development sign-in (`DevAuthClient`) and its test controls. The server still refuses development authentication unless `APP_ENV` is development or test (`dev_auth_allowed`; it does not start with `AUTH_MODE=dev` otherwise), so such a build cannot sign in against a production server, but release builds must not be made with that variable.
- **OIDC token refresh and the credential fingerprint.** The verified-credential check compares the exact headers. When OIDC refreshes an access token, downloads and legacy recovery are refused (`LOCKED`) until `/v1/session` has verified the new token. If the OIDC client implements `peekHeaders()`, the credential invariant also locks every copy (state `none`) as soon as the refreshed token is current, until a verify confirms it, including offline. This fails closed. `credentialSubject()` is stable across a refresh, so a cold start after a refresh still restores the binding (row F); the in-memory fingerprint still changes. **TODO when OIDC lands:** decide how a refresh keeps offline access within a run (for example a session hook that re-verifies, or a fingerprint that is stable per subject) without weakening the invariant.
- **Native evidence is still missing.** Behaviour on a device (secure store after reboot, background and foreground transitions, TalkBack) is not yet verified natively.

## OIDC integration contract
The `OidcAuthClient` that replaces development sign-in must meet the following contract.

**AuthClient shape:** compatible with the `AuthClient` on `wp-arch/providers` (`apps/mobile/src/auth/types.ts`):
- `kind: 'dev' | 'oidc' | 'none'`.
- `headers(): Promise<Record<string, string>>` returns `{ Authorization: 'Bearer …' }` when someone is signed in, otherwise `{}`.
- `signIn()`.
- `signOut()` deletes the stored tokens.
- `onUnauthorized(sentHeaders)` is compare-and-delete: it clears a credential only if that credential is the one that was rejected.
- Optional `peekHeaders()`: the same headers synchronously, or `null` when they are not yet known.
- **`credentialSubject()` (optional in the type, required for offline access after a cold start):** returns an opaque, stable, non-secret identifier of the identity the stored credential was issued for, or `null` when nobody is signed in. The client must persist the subject it signed in with (for example a hash of the ID token's `iss` and `sub`) together with the tokens, keep it unchanged across token refreshes, and delete it with them in `signOut()`. Never a token. Without it, every cold start keeps all copies locked until `/v1/session` answers online (row F is then unavailable to that client; development sign-in does not need it).
- Optional `peekNextHeaders()`: the headers the next `signIn()` will make current, synchronously, or `null` when unknown. An OIDC client usually cannot know them (the identity provider decides the subject), so signing in from a readable state locks the previous owner first; that is the intended fail-closed behaviour.

**Token storage:**
- Access and refresh tokens live only in the secure store.
- They must never appear in the offline store, the offline binding, logs or error messages.
- **Tokens for a new subject are stored only through `session.signIn()`** (which calls `AuthClient.signIn()`), never written directly by other code: only that path locks the previous owner first and runs the sign-in epoch rule. A token written behind the session's back is caught by the credential invariant (if `peekHeaders()` is implemented) or by the asynchronous checks, which lock; it is a contract violation, not a supported path.
- **Sign-in epoch rule:** while `AuthClient.signIn()` is running (for example the browser flow), the session ignores background checks; `AuthClient.signIn()` must make the new credential current before it resolves, and must leave the old one untouched if it fails or is cancelled (then the previous owner is restored).

**`/v1/session`:**
- `owner_id` must be the internal `users.id` mapped from the token subject. It must never be the raw subject, an email or a display name.
- The answer also includes `server_instance_id` and `auth_mode`.
- **TODO when OIDC lands:** `SessionIdentity.auth_mode` in `services/api/app/api_v1.py` is typed `Literal["dev"]` (with a `cast` from the settings value, because only `AUTH_MODE=dev` is implemented). The Literal must be widened (for example to `Literal["dev", "oidc"]`) together with the contract export, and the cast removed.

**Refresh-failure classification:**
- **Transport failure** (network error, timeout, 5xx, malformed answer): the session stays `offline_trusted`. The saved binding keeps that owner's copies readable.
- **Authoritative rejection** from the server (a 401, or a 403 with a code in `AUTH_REJECTION_CODES`), or a refresh token the identity provider definitively rejects: the session becomes `rejected`. Copies and keys are kept and locked until the user explicitly signs in again. Any other 403 is a permission answer and changes nothing.

**Owner changes:** signing in as a different subject yields a different `owner_id`. That changes the generation, and the previous owner's copies lock. With OIDC they lock as soon as sign-in starts (row K), because the next subject is not known in advance.
