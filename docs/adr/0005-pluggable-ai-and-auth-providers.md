# ADR 0005 — Pluggable AI (LLM) and sign-in providers

Status: accepted for implementation (product owner decision 2026-12-13). Date: 2026-12-13. Amended 2026-12-14 by the
[integration addendum](#addendum-2026-12-14-wp-providers-integration) (written on `wp-arch/providers` as ADR 0003 and
renumbered 0005 when integrated after ADR 0003 tombstones and ADR 0004 offline binding; the decision text below is
the original, with pointers where the addendum supersedes it).

## Context
The product owner will choose an AI (LLM) provider and a sign-in provider later. Until then:
- M1 has a deterministic mock model behind `ModelClient` (ADR 0001 §7) and an `EDIT_PROPOSER_AI=mock|disabled` switch.
- Authentication is the development-only `X-Dev-User` header (ADR 0001 §8). Any other `AUTH_MODE` raised at startup.
- PRIVACY.md requires that a third-party model provider gets a consent text naming that provider.

We need seams that let either provider be added by configuration plus one small adapter, without choosing a vendor, adding vendor SDKs, or making any network call (in tests or in default code).

## Decision
### AI provider seam (`services/api/app/ai/`)
1. **`LLMProvider` protocol** (`provider.py`). It has `provider_id`, `display_name` (shown verbatim in the consent text), `model_id`, `op_origin` and `complete(LLMRequest) -> LLMResponse`.
   - `LLMRequest` carries the prompt, `max_output_tokens`, `timeout_s` and `purpose`.
   - `LLMResponse` carries the text, `model_id` and `LLMUsage` (input/output tokens, `source = reported | estimated`).
   - Typed errors (`LLMTimeoutError`, `LLMAuthError`, `LLMRateLimitedError`, `LLMUnavailableError`) all subclass `ProviderUnavailableError`, so an outage is never treated as model output. Invalid output stays a `ValueError` and becomes an `invalid` proposal, as before.
   - Any other exception from an adapter is wrapped as `ProviderUnavailableError("provider raised <ExceptionType>")`: only the type name travels on, never the exception's message (it can carry keys, URLs or request details).
   - The whole `LLMResponse` is validated (`call_model` / `checked_response`): text must be a str, `model_id` a 1–80 character str, `usage` an `LLMUsage` whose counts are ints (negative counts become 0, counts above 10,000,000 are clamped) and whose source is `reported` or `estimated`. Anything else is a provider failure: 503 `AI_PROPOSER_UNAVAILABLE` with `reason: provider_unavailable`, and the usage row is settled as `error`. Never a 500.
   - The model is still only a proposer. Its output goes through the same closed op schema, validators and explicit approval as every other edit.
2. **Registry** (`registry.py`). `AI_PROVIDER` selects an entry: `mock` (default; the existing deterministic mock, unchanged behaviour) or `disabled`.
   - Unknown names, providers whose `op_origin` the engine does not accept, and malformed ids or display names are refused at startup.
   - No HTTP or vendor adapter exists. We deliberately did not ship an "OpenAI-compatible" skeleton: it would be outbound code with no owner-approved destination.
3. **Disabled mode** degrades gracefully:
   - `GET /v1/meta/ai` returns `status: disabled` with a fixed message.
   - AI proposals and consent grants return 503 `AI_PROPOSER_UNAVAILABLE` with `reason: disabled`.
   - Consent texts are `null` (never invented).
   - The rule parser, manual edits, validation and publishing are unchanged.
   - The app disables the AI option and shows "AI assistant is turned off on this server. The rule-based editor still works."
4. **Budget and rate caps in one place** (`budget.py`, table `ai_usage`, migration 0007):
   - A per-user rolling 60-second request limit. Exceeding it returns 429 `AI_RATE_LIMITED` with `Retry-After`.
   - A global token cap per UTC calendar month. Reaching it returns 503 `AI_PROPOSER_UNAVAILABLE` with `reason: budget_exhausted`, and `/v1/meta/ai` reports `budget_exhausted`. This is an availability state, not an error page.
   - Rows hold only provider, model, status, token counts and a timestamp; never prompt or response text.
   - **Transactions.** The request session first commits what it has written (idempotency clean-up, the user row), so it holds no write lock. The check and the `reserved` row are then one short transaction on a separate session, **committed before the provider is called**. The outcome (`ok`, `invalid` or `error`) is settled right after the call in its own committed transaction. A crash mid-call therefore leaves a committed `reserved` row, which keeps counting as one call for the rate limit and as one token for the budget; retention marks reservations older than an hour as `error`. *(Superseded: an in-flight reservation now counts at its maximum; see the addendum, A6.)*
   - **Concurrency.** Reservations are serialized, so two simultaneous requests cannot both pass the same check. On PostgreSQL the reservation takes `pg_advisory_xact_lock` on a key derived from the user id, plus a global key while a monthly cap is set (taken first, so the order is fixed). On SQLite it starts with `BEGIN IMMEDIATE` (the database write lock); if that connection is already inside a transaction (only possible with a shared in-memory database) it falls back to SQLite's ordinary write lock, taken at the insert. Verified by tests on SQLite only; the PostgreSQL lock path has not been run yet (no PostgreSQL in the local test environment). *(Superseded: run on a local scratch PostgreSQL 18 during the integration, see the addendum, A6 and docs/acceptance/providers-integration/postgres-ai-and-migrations.log.)*
   - The cap remains a soft cost control, not a billing ledger: one call may overshoot the cap by its own size.
   - Mock usage is an estimate (`source: estimated`), not a cost.
5. **Consent is bound to the provider.**
   - Consent texts are generated from the provider's `display_name`, so a different provider has a different text and SHA-256.
   - `ai_consents` stores `provider_id` and `consent_text_version` (`<provider_id>:<policy_version>`).
   - `has_consent` requires the current provider id, the policy version **and** `consent_text_sha256` equal to the SHA-256 of the provider's current text for that scope. Switching `AI_PROVIDER`, or changing a provider's `display_name` under the same id, forces re-consent before any AI call.
   - Granting a scope under a provider revokes the user's other active grants for that trip that are not current: grants to any other provider, legacy rows without one, and grants for an older text or policy (audited as `consent.superseded`). Switching A → B → A therefore never revives A's old grant. (This is slightly wider than "other providers": stale grants under the same provider id are retired too, which closes the same revival path for a display-name change.)
   - `GET /v1/trips/{id}/consents/grants` lists the user's active grants for the trip: `scope`, `provider_id`, `policy_version`, `granted_at`, `current` (whether it would satisfy `has_consent` now). `GET /consents` keeps its shape. The app lists grants that are not current under "Earlier AI permissions" with a "Withdraw earlier AI permissions" button, which calls `DELETE /consents/ai_edit_proposals`; that revokes both scopes for every provider and voids pending AI proposals, and works while AI is disabled.
   - **Applying an AI proposal** (any proposer other than `rule_parser`/`manual`) needs `has_consent(ai_edit_proposals)` under the running provider, else 403 `CONSENT_REQUIRED`. With AI disabled, or when the proposal's `model_id` differs from the running provider's `model_id`, it is 409 `AI_PROPOSAL_STALE` ("This suggestion was made by an AI assistant that is no longer active; ask again or edit manually."). The proposal's status is not changed. Adapters must therefore return their configured `model_id` in every `LLMResponse`, or their proposals read as stale.
   - Grants made before this ADR (provider NULL) no longer count. The policy version is now `2026-12-13.1`.
6. **Secrets stay server-side.**
   - `AI_API_KEY` is reserved for a future adapter and is wrapped in `Secret`, whose `str`/`repr` print `***`.
   - `Settings.__repr__` also hides the database password.
   - Startup errors name the setting, never its value.
   - Keys never appear in contracts, mobile code, logs or API responses (`/health`, `/v1/meta/ai` and consent texts report only provider id and display name). CI also greps the exported mobile bundle for key-like strings, including `AI_API_KEY`.
   - `create_app(model_client=...)` accepts an `LLMProvider` (checked like a registered one). A legacy text-only `ModelClient` (wrapped under the mock identity) is a test double: it is refused outside `APP_ENV=development|test` and refused when `AI_PROVIDER=disabled`. Real adapters implement `LLMProvider` directly and are registered.

### Auth seam (`services/api/app/auth.py`, mobile `src/auth/`)
7. **`TokenVerifier` protocol** with an `OIDCTokenVerifier` built on PyJWT + cryptography (pinned). It verifies locally.
   - Only asymmetric algorithms are allowed (`OIDC_ALGORITHMS`, a subset of RS/PS/ES 256–512). `none` and HS* are refused at startup and again from the token header, before any key lookup.
   - `kid` is required. `exp`, `iat`, `iss`, `aud` and `sub` are required; `nbf` is honoured; the leeway is configurable (0–300 s). Token times are checked against the app clock. Time claims must be finite JSON numbers within ±2^53; booleans, NaN, Infinity, huge integers and `null` make the token invalid (401), never a 500 and never an accepted token.
   - The key family (RSA or EC, and the EC curve for ES*) is taken from the parsed key object, and a JWK's declared `alg` comes from the same entry, so a repeated `kid` cannot mix one entry's key with another's `alg`. Keys without a `kid`, encryption keys, and symmetric or private key material are never used.
   - The JWKS is cached for 10 minutes. An unknown `kid` triggers at most one refetch per 60 s, and one verify call fetches at most once. Fetches run outside the lock and are single-flight: callers that need the result wait for the fetch in progress; callers whose `kid` is already cached do not wait. While fetches fail, cached keys keep working for at most 24 hours after the last successful fetch; after that, or with nothing cached, the answer is 503 `AUTH_UNAVAILABLE`, never open. Invalid tokens get 401 with `WWW-Authenticate: Bearer error="invalid_token"`, and the token is never echoed.
   - More than one `Authorization` header is ambiguous and gets 401. In `AUTH_MODE=oidc` any `X-Dev-User` header, even a malformed one, is ignored (its format is validated only in dev mode, where a malformed value is still 422).
   - **JWKS fetching is deliberately not wired.** The fetcher is injectable, and the default one raises, so `AUTH_MODE=oidc` boots but fails closed with 503 until a provider is chosen. `PyJWKClient` is not used because it performs HTTP itself.
8. **Identity mapping.** A verified `(iss, sub)` becomes user id `oidc_` + base64url(SHA-256(`iss` + "\n" + `sub`)): 48 characters that fit the existing `users.id`. The raw `sub` is never stored.
   - Dev mode refuses `X-Dev-User` values starting with `oidc_`, so the two namespaces cannot collide.
   - All endpoints keep working unchanged, because they receive a user id as before.
   - Curation records `auth_mode = "oidc"`.
   - `scripts/grant_role.py --oidc-issuer … --oidc-sub …` grants roles to OIDC users.
9. **Startup refusal.** `validate_settings` runs in both `load_settings()` and `create_app()`. The server refuses to start when:
   - `AUTH_MODE=dev` is set outside `APP_ENV=development|test` (the default `APP_ENV` is `production`);
   - `AUTH_MODE=oidc` lacks the issuer, audience or JWKS URL;
   - the issuer or JWKS URL is not https outside development/test;
   - `OIDC_ALGORITHMS` includes none, HS*, or an unknown algorithm;
   - `AUTH_MODE`, `AI_PROVIDER` or a numeric setting is unknown or invalid;
   - `AI_PROVIDER` and the deprecated `EDIT_PROPOSER_AI` disagree.
10. **Mobile `AuthClient`** (`apps/mobile/src/auth/index.ts`), selected by `EXPO_PUBLIC_AUTH_MODE`:
    - `DevAuthClient` sends `X-Dev-User`, as today.
    - `OidcAuthClient` keeps the access token in `expo-secure-store` (`WHEN_UNLOCKED_THIS_DEVICE_ONLY`) and sends `Authorization: Bearer` only when a token exists. On 401, `onUnauthorized(sentHeaders)` clears the stored token only if it is the one that request sent (compare-and-delete), so a newer sign-in during the request survives. It also clears the token on sign-out and on "Delete all my data". `signIn()` throws `AUTH_PROVIDER_NOT_CONFIGURED`.
    - Dev auth is allowed only when the build variant is `development` **and** `__DEV__` is true; otherwise the app refuses to send any request (`CLIENT_MISCONFIGURED`). *(Superseded by the addendum, A2: the variant rule of ADR 0004 / `resolveAppVariant` applies.)*
    - **`expo-auth-session` was not added.** It is SDK 54-compatible, but it pulls in the `expo-web-browser` native module, which needs new development builds and physical-device verification for a provider nobody has chosen yet.

## Consequences
- Every user must grant AI consent again once (the provider-specific text and new policy version).
- `AUTH_MODE=oidc` is safe to enable but not usable until a JWKS fetcher is wired. Production still has no working sign-in.
- Rate and budget limits are exact per database: reservations are serialized (advisory locks on PostgreSQL, `BEGIN IMMEDIATE` on SQLite). A single call can still overshoot the monthly cap by its own size.
- Usage rows outlive trip and account deletion, unlinked from the account (`user_id`/`trip_id` cleared); retention also unlinks every row after 24 hours and deletes rows after 400 days; see PRIVACY.md. This stops a user from resetting the global budget by deleting data. Deleting the account does reset that user id's rate-limit window, because the rows no longer name it.
- Two new runtime dependencies: PyJWT and cryptography (with the transitive cffi and pycparser).
- The engine has only the `mock_ai` origin. A real provider needs a new, explicit engine origin, so its proposals are not recorded as mock output.

## Open questions
- **`typ` / `azp` access-token checks.** The verifier does not check the token type (`typ`, e.g. `at+jwt`) or the authorized party (`azp`) yet, so an ID token whose `aud` matches `OIDC_AUDIENCE` is currently accepted like an access token. To be decided with the chosen identity provider (its access-token format and audience conventions).

## How to add an AI provider
1. Get owner approval for the vendor, the data processing terms and the consent wording (PRIVACY.md needs a legal review).
2. Add an engine origin for it (e.g. `ai:<vendor>`) in `engine/ops.py`, with the same permissions and publish block as `mock_ai`, plus tests. The registry refuses unknown origins.
3. Write `app/ai/<vendor>.py` implementing `LLMProvider`:
   - server-side only; read the key with `settings.ai_api_key.reveal()` at call time;
   - honour `timeout_s` and `max_output_tokens`;
   - report usage with `source="reported"` and int token counts, and return the configured `model_id` in every `LLMResponse` (a different one makes its proposals stale at apply time);
   - map failures to the typed errors;
   - never log the prompt, the response or the key.
   Tests must use an injected fake transport; no network in unit tests.
4. Add one line to `PROVIDERS` in `registry.py`. Set a `display_name` that names who processes the data.
5. Set `AI_PROVIDER`, `AI_API_KEY`, `AI_MONTHLY_TOKEN_CAP` and `AI_USER_REQUESTS_PER_MINUTE` in the server environment. Users will be asked to consent again automatically.

## How to add a sign-in provider
1. Configure `OIDC_ISSUER`, `OIDC_AUDIENCE`, `OIDC_JWKS_URL` and `OIDC_ALGORITHMS` from the provider's discovery document.
2. Wire a JWKS fetcher: a server-side HTTPS GET of `OIDC_JWKS_URL` with a timeout and a size limit, injected into `OIDCTokenVerifier`. Test it with a fake transport.
3. Mobile: add `expo-auth-session` (and `expo-web-browser`) and implement `OidcAuthClient.signIn()` as Authorization Code + PKCE. Build new Android and iOS development builds and verify on physical devices.
4. Set `AUTH_MODE=oidc` and `EXPO_PUBLIC_AUTH_MODE=oidc`. Grant curator roles with `grant_role.py --oidc-issuer/--oidc-sub`.

## Environment variables
| Variable | Where | Default | Values and rules |
|---|---|---|---|
| `APP_ENV` | API | `production` | `development` and `test` allow dev auth and http:// OIDC URLs |
| `AUTH_MODE` | API | `dev` | `dev` (development/test only) or `oidc` |
| `OIDC_ISSUER` | API | — | Required for oidc; https outside dev/test |
| `OIDC_AUDIENCE` | API | — | Required for oidc |
| `OIDC_JWKS_URL` | API | — | Required for oidc; https outside dev/test |
| `OIDC_ALGORITHMS` | API | `RS256,ES256` | Subset of RS/PS/ES 256/384/512; none and HS* are refused |
| `OIDC_LEEWAY_S` | API | `60` | 0–300 |
| `AI_PROVIDER` | API | `mock` in development/test, else `disabled` (addendum A5) | `mock` (development/test only) or `disabled` (plus future registered ids) |
| `EDIT_PROPOSER_AI` | API | — | Deprecated alias of `AI_PROVIDER`; refused if it disagrees |
| `AI_MONTHLY_TOKEN_CAP` | API | unset (no cap) | Whole number ≥ 0; `0` turns AI off by budget; UTC calendar month, global |
| `AI_USER_REQUESTS_PER_MINUTE` | API | `6` | Whole number ≥ 1; rolling 60 s per user |
| `AI_TIMEOUT_S` | API | `20` | Greater than 0, at most 300 |
| `AI_API_KEY` | API | — | Reserved for a future adapter; never logged or returned |
| `EXPO_PUBLIC_AUTH_MODE` | Mobile | unset (addendum A1) | unset (the variant decides), `dev` (development builds only; production/preview builds refuse it) or `oidc`; bundled into the app, so never a secret |

## Addendum 2026-12-14: WP-PROVIDERS-INTEGRATION
`wp-arch/providers` (this ADR, the 8 commits `c94232a..654d6db`) was merged into main after PR #2 (ADR 0003 tombstones,
ADR 0004 offline binding) with a reviewed `--no-ff` merge, so the original commits keep their hashes. Where the two
branches assumed different things, these decisions apply:

- **A1. One AuthClient.** `apps/mobile/src/auth/types.ts` (ADR 0004) is the only interface. Its methods are `kind`,
  `headers`, `signIn`, `signOut`, `onUnauthorized`, `peekHeaders`, `peekNextHeaders` and `credentialSubject`.
  - Dropped from the branch: its second interface, its stateless `DevAuthClient` and its nullable client slot.
  - `OidcAuthClient` was ported onto the interface:
    - It takes an injectable secure store.
    - `peekHeaders` answers from the last read.
    - `peekNextHeaders()` returns null. The identity provider decides who signs in next, so the session locks the
      previous owner first.
    - `credentialSubject()` returns null until a real sign-in persists one, so a cold start restores no binding.
    - `onUnauthorized` is compare-and-delete.
    - `headers()` throws when the secure store cannot be read. The request then goes out with no identity, and its
      401 cannot be matched to the current credential, so it locks nothing.
  - `createAuthClient(variant, devUser, EXPO_PUBLIC_AUTH_MODE)` is the one factory:
    - unset or `dev` in the development variant gives `DevAuthClient`;
    - `oidc` gives `OidcAuthClient`;
    - anything else gives `NoAuthClient`.
  - There is one session authority (`src/auth/session.ts`) and one request path (`send` in `src/api/client.ts`: the
    session lock, then the `handleUnauthorized` current-credential check). The OIDC client never bypasses them; for
    example, account erasure signs out through `session.signOut()`.
- **A2. Development sign-in in release bundles.** ADR 0004's variant rule replaces the branch's `__DEV__` rule:
  - A release bundle is the development variant only as a flagged local test build (`resolveAppVariant`).
  - Production and preview builds refuse `EXPO_PUBLIC_APP_VARIANT=development`, `EXPO_PUBLIC_DEV_USER` and the
    local-test flags. They now also refuse any `EXPO_PUBLIC_AUTH_MODE` other than unset or `oidc`
    (`plugins/withReleaseAuthGuard.js`).
  - At runtime, `authConfigError` refuses dev auth for every non-development variant (`CLIENT_MISCONFIGURED`).
- **A3. GET /v1/session.**
  - `auth_mode` widens from `"dev"` to `"dev" | "oidc"`. Before this, an OIDC caller got a 500. The enum is documented
    as open: clients treat an unknown value as unverified.
  - `owner_id` is the internal `users.id`: `oidc_` plus a hash of the issuer and subject. Never the raw subject, an
    email or a name.
  - The endpoint only ever describes the authenticated caller. Client-supplied ids or headers cannot change it.
  - The mobile session binds an answer only when `auth_mode` is known and, for a `dev` or `oidc` client, equals the
    client's kind.
- **A4. Identity mapping.** Unchanged from decision 8: no email is read, accounts at different issuers never merge, and
  no mapping table is needed today.
  - To decide with the real provider: the id is derived, so an account that is erased and then signs in again with
    the same issuer and subject gets the same `owner_id`. The erasure itself removes that account's earlier offline
    copies on a device (ADR 0004 row L).
  - If account linking or an issuer change is ever needed, the option is an opaque id with a
    `user_identities(issuer, subject_hash -> users.id)` table (a new migration).
- **A5. Mock AI is a test double.**
  - `AI_PROVIDER=mock` (or `EDIT_PROPOSER_AI=mock`) refuses to start outside `APP_ENV=development|test`, and the unset
    default there is `disabled`.
  - `AI_PROVIDER` wins. The deprecated alias is used only when `AI_PROVIDER` is unset, and two different values refuse
    to start.
- **A6. Monthly cap under concurrency.**
  - The defect: QA showed that counting an in-flight call as 1 token let N concurrent calls from different users
    overshoot the cap by about N calls.
  - The fix: a reservation now records the call's maximum (prompt estimate + `max_output_tokens`) and counts at that
    until settled.
  - A failed call settles as `error` with 0 tokens, but still counts for the rate limit. A crashed call that retention
    marks `error` keeps its maximum.
  - The documented bound holds again: the cap is overshot by at most one call's own size.
  - Units are provider-reported or estimated tokens, not cost. The monthly budget is global across providers and
    users; the rate limit is per user across providers.
  - Verified on SQLite and on a local scratch PostgreSQL 18 (no PostGIS; log:
    docs/acceptance/providers-integration/postgres-ai-and-migrations.log). The CI PostgreSQL/PostGIS job runs the
    same tests once the branch is pushed; that result is not part of this evidence.
- **A7. Migration.** The branch's `0006_ai_usage_and_provider_consent` is now `0007`, with `down_revision = "0006"`
  (the tombstone migration). It was never applied to a persistent database: the owner's development database was at
  the tombstone `0006`, without `ai_usage`. Acceptance tests: `tests/test_migration_acceptance.py`.
- **A6b. Failed calls (open, decide before a real vendor).** A failed call settles as `error` with 0 tokens,
  as on the provider branch. A real vendor may bill a timed-out call, so before connecting one decide whether a
  timeout or transport error after sending keeps its reserved maximum (architecture review, Medium).
- **A8. Account erasure.**
  - "Delete all my data" keeps main's account-scoped removal. The branch's device-wide wipe was rejected because it
    removed other sign-ins' copies.
  - The branch's AI-usage sentence is kept, and the OIDC token is dropped through `session.signOut()` after a
    confirmed erasure.
  - ADR 0004 privacy review M3 (copies left behind when the sign-in changes mid-delete) is resolved in the same work
    package.

Still open:
- The `typ`/`azp` question above.
- Token refresh. The session fingerprints the bearer header, so a refreshed access token currently counts as a
  different credential, and the session locks until `/v1/session` answers again. The real sign-in must either keep
  `credentialSubject` stable across refreshes and compare on it, or re-verify after each refresh
  (docs/AUTH_INTEGRATION.md).
