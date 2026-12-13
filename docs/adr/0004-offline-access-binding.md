# ADR 0004 — Offline access binding: who may read an offline copy

Status: accepted for the mobile app (WP-OFFLINE-GAPS slices 2–8). Date: 2026-12-13. Verified with Jest only; native Android acceptance is pending (see `docs/acceptance/offline-gaps/README.md`). No iOS build exists.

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
- **Contents:** `{v, api_base_url, owner_id, server_instance_id, auth_mode, verified_at, status}`. It contains no token or other credential.
- **Session states:**
  - `none`: no identity has been established.
  - `offline_trusted`: an active binding is persisted, but the live credential has not been checked this time.
  - `verified`: the server just confirmed the identity.
  - `rejected`: the server gave an authoritative 401/403. This state is persisted.
  - `signed_out`: the user signed out explicitly.
- **Generation:** a counter that changes synchronously, before any `await`, whenever the set of readable copies could change. That covers any move between a readable and a locked state, and a different binding. Long-running work captures the generation and re-checks it before it shows or writes anything: listing, opening, downloading, reconciliation, legacy recovery. When the generation changes, the root layout remounts the stack, returns to the trip list, clears open questions and drops cached keys.

### Authorization before decryption
`decideAccess(copy, ctx)` in `apps/mobile/src/offline/access.ts` is pure. Every reader calls it before decrypting anything: `listCopies`, `copyFor`, `loadOfflineTrip` and downloads. Only `offline/package.ts` may import the decryption function, and ESLint enforces that. A locked copy is reported as `{kind: 'locked', tripId, packageId, sizeBytes}` plus an optional `unknownOrigin` flag. Its manifest is never opened. Reconciliation runs only while `verified`, and only for readable copies.

### Decision matrix (A–J)
| | Situation | Result | Mechanism |
|---|---|---|---|
| A | Same owner and same server (URL and instance); session `verified` or `offline_trusted` | Readable | `decideAccess` returns allowed |
| B | Another owner | Locked (`other_owner`). Never decrypted, no status request, no question | `decideAccess`; `listCopies` returns a locked view; reconciliation skips it |
| C | Another API URL or another server instance | Locked (`other_server`) | Same as B |
| D | Explicit sign-out | Every copy locked at once. Files and keys kept | `session.signOut()` sets `signed_out` synchronously and deletes the binding |
| E | Signed in again and verified as the same owner | Readable again | `verify()` stores a matching binding (state `verified`) |
| F | Live credential expired or unreachable, including an offline cold start | Readable through the saved binding | `boot()` reads an active binding and sets `offline_trusted`. Transport errors, timeouts, 5xx and malformed answers never change the state |
| G | Authoritative 401/403 for the **current** credential | Locked, also after a restart. Copy, bookings and key kept | `reject()` persists `status: 'rejected'`. The api client calls it only if the rejected headers are still the current ones |
| H | No established identity: first launch, or the binding is missing, unreadable or for another API URL | Every copy locked | `boot()` sets `none` |
| I | Any identity field NULL (a copy saved by an earlier build) | Locked (`unknown_origin`). Never adopted on sign-in | Recovery only through the explicit **Check if this copy is mine** action, while `verified`, under the per-trip lock, without decrypting the copy. Rules: the manifest fetched as the verified owner must carry the same `trip_id` and exactly the stored `package_id`, and the binding's instance if the manifest names one. Generation and state are re-checked, then `bindLegacyIdentity` atomically fills only the NULL fields and refuses a row whose known fields differ. Every failure changes nothing and shows one generic message |
| J | The user removes a locked copy | Removed after confirmation; its key is destroyed. The server is not changed | `LockedCopyCard`, which calls `removeTripOffline` (purge plus `destroyKey`) |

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

**Token storage:**
- Access and refresh tokens live only in the secure store.
- They must never appear in the offline store, the offline binding, logs or error messages.

**`/v1/session`:**
- `owner_id` must be the internal `users.id` mapped from the token subject. It must never be the raw subject, an email or a display name.
- The answer also includes `server_instance_id` and `auth_mode`.

**Refresh-failure classification:**
- **Transport failure** (network error, timeout, 5xx, malformed answer): the session stays `offline_trusted`. The saved binding keeps that owner's copies readable.
- **Authoritative 401/403** from the server, or a refresh token the identity provider definitively rejects: the session becomes `rejected`. Copies and keys are kept and locked until the user signs in again.

**Owner changes:** signing in as a different subject yields a different `owner_id`. That changes the generation, and the previous owner's copies lock.
