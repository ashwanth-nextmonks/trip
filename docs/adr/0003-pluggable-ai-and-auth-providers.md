# ADR 0003 — Pluggable AI (LLM) and sign-in providers

Status: accepted for implementation (product owner decision 2026-12-13). Date: 2026-12-13.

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
4. **Budget and rate caps in one place** (`budget.py`, table `ai_usage`, migration 0006):
   - A per-user rolling 60-second request limit. Exceeding it returns 429 `AI_RATE_LIMITED` with `Retry-After`.
   - A global token cap per UTC calendar month. Reaching it returns 503 `AI_PROPOSER_UNAVAILABLE` with `reason: budget_exhausted`, and `/v1/meta/ai` reports `budget_exhausted`. This is an availability state, not an error page.
   - Rows hold only provider, model, status, token counts and a timestamp; never prompt or response text.
   - The cap is soft under concurrency: two simultaneous requests can both pass the check.
   - Mock usage is an estimate (`source: estimated`), not a cost.
5. **Consent is bound to the provider.**
   - Consent texts are generated from the provider's `display_name`, so a different provider has a different text and SHA-256.
   - `ai_consents` stores `provider_id` and `consent_text_version` (`<provider_id>:<policy_version>`).
   - `has_consent` requires the current provider id and policy version, so switching `AI_PROVIDER` forces re-consent before any AI call.
   - Grants made before this ADR (provider NULL) no longer count. The policy version is now `2026-12-13.1`.
6. **Secrets stay server-side.**
   - `AI_API_KEY` is reserved for a future adapter and is wrapped in `Secret`, whose `str`/`repr` print `***`.
   - `Settings.__repr__` also hides the database password.
   - Startup errors name the setting, never its value.
   - Keys never appear in contracts, mobile code, logs or API responses (`/health`, `/v1/meta/ai` and consent texts report only provider id and display name). CI also greps the mobile bundle for key-like strings.

### Auth seam (`services/api/app/auth.py`, mobile `src/auth/`)
7. **`TokenVerifier` protocol** with an `OIDCTokenVerifier` built on PyJWT + cryptography (pinned). It verifies locally.
   - Only asymmetric algorithms are allowed (`OIDC_ALGORITHMS`, a subset of RS/PS/ES 256–512). `none` and HS* are refused at startup and again from the token header, before any key lookup.
   - `kid` is required. `exp`, `iat`, `iss`, `aud` and `sub` are required; `nbf` is honoured; the leeway is configurable (0–300 s). Token times are checked against the app clock.
   - The JWKS is cached for 10 minutes. An unknown `kid` triggers at most one refetch per 60 s. If keys can't be fetched and none are cached, the answer is 503 `AUTH_UNAVAILABLE`, never open. Invalid tokens get 401 with `WWW-Authenticate: Bearer error="invalid_token"`, and the token is never echoed.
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
    - `OidcAuthClient` keeps the access token in `expo-secure-store` (`WHEN_UNLOCKED_THIS_DEVICE_ONLY`) and sends `Authorization: Bearer` only when a token exists. It clears the token on 401, on sign-out and on "Delete all my data". `signIn()` throws `AUTH_PROVIDER_NOT_CONFIGURED`.
    - A non-development build configured with dev auth refuses to send any request (`CLIENT_MISCONFIGURED`).
    - **`expo-auth-session` was not added.** It is SDK 54-compatible, but it pulls in the `expo-web-browser` native module, which needs new development builds and physical-device verification for a provider nobody has chosen yet.

## Consequences
- Every user must grant AI consent again once (the provider-specific text and new policy version).
- `AUTH_MODE=oidc` is safe to enable but not usable until a JWKS fetcher is wired. Production still has no working sign-in.
- Rate and budget limits are exact only per database. Concurrent requests can overshoot the monthly cap slightly.
- Usage rows outlive trip and account deletion in anonymised form; see PRIVACY.md. This stops a user from resetting the global budget by deleting data.
- Two new runtime dependencies: PyJWT and cryptography (with the transitive cffi and pycparser).
- The engine has only the `mock_ai` origin. A real provider needs a new, explicit engine origin, so its proposals are not recorded as mock output.

## How to add an AI provider
1. Get owner approval for the vendor, the data processing terms and the consent wording (PRIVACY.md needs a legal review).
2. Add an engine origin for it (e.g. `ai:<vendor>`) in `engine/ops.py`, with the same permissions and publish block as `mock_ai`, plus tests. The registry refuses unknown origins.
3. Write `app/ai/<vendor>.py` implementing `LLMProvider`:
   - server-side only; read the key with `settings.ai_api_key.reveal()` at call time;
   - honour `timeout_s` and `max_output_tokens`;
   - report usage with `source="reported"`;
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
| `AI_PROVIDER` | API | `mock` | `mock` or `disabled` (plus future registered ids) |
| `EDIT_PROPOSER_AI` | API | — | Deprecated alias of `AI_PROVIDER`; refused if it disagrees |
| `AI_MONTHLY_TOKEN_CAP` | API | unset (no cap) | Whole number ≥ 0; `0` turns AI off by budget; UTC calendar month, global |
| `AI_USER_REQUESTS_PER_MINUTE` | API | `6` | Whole number ≥ 1; rolling 60 s per user |
| `AI_TIMEOUT_S` | API | `20` | Greater than 0, at most 300 |
| `AI_API_KEY` | API | — | Reserved for a future adapter; never logged or returned |
| `EXPO_PUBLIC_AUTH_MODE` | Mobile | `dev` | `dev` (development builds only) or `oidc`; bundled into the app, so never a secret |
