# Authentication integration contract (provider-independent)

Status: 2026-12-14, WP-PROVIDERS-INTEGRATION. No sign-in provider is chosen or configured, and none has been tested
against this contract. Everything below is either implemented and tested in-process (marked **implemented**) or a
requirement the future integration must meet (marked **required**). Nothing here claims real-provider
interoperability.

Related: [ADR 0004](adr/0004-offline-access-binding.md) (offline identity binding), [ADR 0005](adr/0005-pluggable-ai-and-auth-providers.md)
(auth and AI provider seams, integration addendum), [PRIVACY.md](PRIVACY.md), [AI_PROVIDERS](adr/0005-pluggable-ai-and-auth-providers.md#how-to-add-an-ai-provider).

## 1. One identity authority
| Layer | Authority | Status |
|---|---|---|
| Server | `current_user` in `services/api/app/api_v1.py`: `AUTH_MODE=dev` (X-Dev-User, development/test only) or `oidc` (verified bearer token, `app/auth.py`). Every route gets `users.id` from it; nothing else identifies a caller | implemented |
| Server | `GET /v1/session`: the caller's `owner_id` (internal `users.id`), `server_instance_id`, `auth_mode` (`dev` \| `oidc`, open enum). `Cache-Control: no-store`. Only describes the authenticated caller; query parameters and other headers cannot change it | implemented |
| Mobile | One `AuthClient` (`apps/mobile/src/auth/types.ts`), one factory (`createAuthClient`), one session state machine (`src/auth/session.ts`: `none`, `offline_trusted`, `verified`, `rejected`, `signed_out`), one request path (`src/api/client.ts`) | implemented |

State names: the work-package text says `offline-trusted` and `signed-out`; the code uses `offline_trusted` and
`signed_out` (unchanged from ADR 0004).

## 2. Internal account identity
- **implemented:** an OIDC identity is `oidc_` + base64url(SHA-256(`iss` + "\n" + `sub`)). The raw `sub` is never
  stored. No email or display name is read, so accounts are never identified or merged by email. The same `sub` at two
  issuers gives two accounts. A verifier trusts exactly one issuer. Dev ids cannot start with `oidc_`.
- **required before production:** decide whether a derived id is acceptable. It means that a re-registration after
  erasure gets the same id, and that changing issuer (a provider migration) creates new accounts. Otherwise add
  `user_identities(issuer, subject_hash, user_id)` with a new migration and map to an opaque `users.id`. Never link
  accounts automatically by email.

## 3. Server-side token verification
**implemented** (`OIDCTokenVerifier`, tests in `tests/test_auth_oidc.py`, `tests/qa/test_qa_providers_auth.py`):
- Signature verified locally against the JWKS. Only asymmetric algorithms: `none` and HS* are refused at startup and
  from the token header.
- `kid` is required.
- `iss` must equal `OIDC_ISSUER` and `aud` must contain `OIDC_AUDIENCE`.
- `exp`, `iat` and `sub` are required and `nbf` is honoured, with a leeway of 0–300 s checked against the app clock.
- Malformed time claims give 401, never a 500.
- JWKS cache, throttled refetch and bounded staleness. A key outage gives 503 `AUTH_UNAVAILABLE`, never open.
- Only one `Authorization` header is accepted. In OIDC mode `X-Dev-User` is ignored.
- Startup refuses dev auth outside development/test, incomplete or non-https OIDC settings, and unknown modes.

**required:**
- Wire a JWKS fetcher (HTTPS, timeout, size limit, injected).
- Decide the `typ`/`azp` checks for access tokens.
- Confirm the provider's audience convention.

## 4. Mobile sign-in (all **required**; `OidcAuthClient.signIn()` currently throws `AUTH_PROVIDER_NOT_CONFIGURED`)
1. **Flow.** OAuth 2.0 authorization code with PKCE (S256), in the system browser or an ASWebAuthenticationSession /
   Custom Tab equivalent. Never an embedded web view; never the implicit or password grant.
2. **Callback checks.** `state` is checked on the callback. `nonce` is checked in the ID token when one is requested.
   The redirect URI is an exact, pre-registered app-scheme or claimed https URI; nothing else is accepted.
3. **Token checks.** Issuer and audience are validated server-side (as above). The app only uses tokens to call the
   API and never trusts claims it has not had verified by the server.
4. **Storage.** Access and refresh tokens go only in `expo-secure-store` (`WHEN_UNLOCKED_THIS_DEVICE_ONLY`). Never in
   the offline store, logs, errors, crash reports or the offline binding.
5. **Subject.** At sign-in, persist a non-secret `credentialSubject` (e.g. a hash of `iss` + `sub` from the verified
   ID token) together with the tokens. Delete it with them. Keep it unchanged across token refreshes.
6. **Refresh.** Refresh in the background with rotation and replay detection from the provider.
   - A failed refresh (network, 5xx, timeout) is **not** a rejection: the session stays as it is, and offline copies
     stay readable for the legitimate owner (ADR 0004).
   - Only an authoritative answer (401, or a 403 with a code in `AUTH_REJECTION_CODES`) locks.
   - A failed refresh never deletes offline packages.
   - Today the session fingerprints the bearer header, so the integration must either compare on
     `credentialSubject` across refreshes or re-verify `/v1/session` after each refresh.
7. **Sign-out.** Call `session.signOut()`: it locks at once, writes the durable signed-out marker, deletes the binding
   and calls `AuthClient.signOut()`. That method deletes the tokens and should revoke the refresh token at the
   provider (RFC 7009), best effort. A failed revocation must not keep the app signed in.
8. **Account switch.** `peekNextHeaders()` stays null for OIDC, so the previous owner's copies lock before the
   credential changes. The new identity unlocks only its own copies after `/v1/session` verifies it.
9. **Offline identity.**
   - It is established only from a 200 `/v1/session` whose `auth_mode` is `oidc`, for the credential that is still
     current.
   - An invalid credential never establishes it.
   - It is invalidated by sign-out, an authoritative rejection, an account switch, or a different server instance.
   - Ordinary credential expiry while offline keeps cold-start access for the same owner. Expiry is not a rejection
     until the server says so.
10. **Build configuration.** `EXPO_PUBLIC_AUTH_MODE=oidc`. Production and preview builds refuse `dev` and unknown modes
    (`withReleaseAuthGuard`). New Android and iOS development builds are needed, plus physical-device verification of
    the browser hand-off, keystore and background refresh.

## 5. Failure semantics (implemented, must be preserved)
| Event | Server | Mobile |
|---|---|---|
| No or invalid or expired token | 401 `UNAUTHENTICATED` + `WWW-Authenticate` | session `rejected` (locks private online and offline data; copies and keys kept) |
| Keys unavailable / misconfigured | 503 `AUTH_UNAVAILABLE` | not a rejection; nothing changes |
| Timeout / network error | — | `unreachable`; not a rejection; not a deletion |
| Secure store unreadable | — | request sent without identity; its 401 locks nothing; `/v1/session` check is an `error` |
| `auth_mode` unknown or ≠ client kind | — | nothing bound, nothing unlocked |
| Production/preview without OIDC | `AUTH_MODE=dev` refuses to boot; `oidc` without JWKS fetcher answers 503 | `NoAuthClient` (no sign-in); every offline copy locked |

## 6. Provider-selection prerequisites and remaining decisions
These need the owner. None is decided by this work package.
- **Sign-in provider.** Which issuer, the account and linking model (section 2), token lifetimes, refresh rotation,
  revocation endpoint, audience and `typ`/`azp`, MFA/passkeys, and its data-processing terms.
- **AI provider.** Vendor, processing terms and region, consent wording (legal review), engine origin, model,
  `AI_MONTHLY_TOKEN_CAP` and rate limits. Follow the steps in ADR 0005 "How to add an AI provider".
- **Hosting and production deployment.** Where the API and PostgreSQL/PostGIS run, TLS, secrets management for
  `AI_API_KEY` and database credentials, backups (a restore keeps the server instance id, ADR 0003), and the
  retention job schedule (`scripts/purge_expired.py`).
- **Security and interoperability testing with the real providers.** PKCE/state/nonce/redirect tests against the
  real issuer, token refresh and revocation on physical Android and iOS devices, JWKS rotation, a penetration test of
  the auth surface, and a vendor AI adapter tested with an injected transport before any live call.
