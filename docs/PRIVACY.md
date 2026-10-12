# Privacy and data handling (M1)

Not a legal review. Before any real deployment, a privacy/legal review is still required.

## What is collected
| Data | Where | Why | Retention |
|---|---|---|---|
| Original itinerary import (exact text) | Server `raw_imports` | Immutable source of truth | Until the trip or account is deleted |
| Itinerary versions, fixed times, acknowledgements | Server | Planning, history, approval | Until the trip or account is deleted |
| Traveler profiles (label, age, pet, mobility, allergies, diet, pace) | Server | Flag conflicts only where a verified source exists | Until the traveler, trip or account is deleted (hard delete) |
| AI permissions (scope, policy version, text hash, timestamps) | Server | Proof of consent | Until the trip or account is deleted |
| Text typed into change requests | Server `edit_proposals.input_text` | Show what was asked | Redacted 30 days after the proposal is decided |
| Stored write responses (idempotency) | Server | Safe retries | 24 hours; deleted with the trip or traveler |
| Audit log (ids, actions, field names; no profile contents) | Server | Accountability | 400 days, or until the trip or account is deleted |
| Imported reservations (property name, address, dates, provider ref, **masked** confirmation number) | Server `reservation_imports`, `reservation_matches` (private to the trip) | Match a booking to a catalog property | Until the trip or account is deleted |
| Private place candidates (names the user submitted that are not in the catalog) | Server `place_candidates` | Keep unresolved user places without publishing them | Until the trip or account is deleted; never published without curator verification |
| Shared place catalog (CR-005) | Server `places`, `place_facts`, … | Destination knowledge | Contains **no** user, trip or reservation data |
| Offline itinerary copy (itinerary, fixed times; no profiles, no location) | Device, app-private expo-sqlite kv-store | Read-only offline view | Deleted with the trip or account, when the server reports the trip gone, or 30 days after the trip ends |

**Not collected in M1:** location (no location permission or API is used), contacts, photos, microphone, background activity, or analytics.

## AI processing
- Off by default.
- `ai_edit_proposals` lets the assistant process dates, day numbers, place names and the user's request text.
- `share_profiles_with_ai` adds traveler labels, pet status, mobility needs and pace. **Ages, allergies and diet are never sent.**
- Consent is bound to the exact text shown (SHA-256) and to the policy version.
- Revoking either scope takes effect immediately and voids pending AI proposals.
- M1 uses an on-server mock model. A third-party model provider needs a new consent text that names that provider.

## Deletion
- `DELETE /v1/trips/{id}` removes the trip and everything under it (database cascades plus explicit audit cleanup).
- `DELETE /v1/me` removes every trip, profile, consent, audit and idempotency row for the user.
- The app offers "Delete trip" and "Delete all my data". Both also clear the device copy.

## Retention job
Run `python scripts/purge_expired.py` from `services/api` daily (`app/retention.py`). Scheduling it is a deployment task and is **not configured yet**.

## Encryption decision (M1)
The device copy is stored unencrypted in app-private storage. It holds no profiles and no location. **Before M3** offline trip packs (which may include richer data), use encrypted storage: a key in expo-secure-store and an encrypted database. Server data in transit must use HTTPS: non-development app builds refuse plain `http://` API URLs.

## Authentication
M1 uses development-only header authentication. The server refuses it unless `APP_ENV` is explicitly `development` or `test`, and checks this per request. Production authentication is a prerequisite for any real deployment.
