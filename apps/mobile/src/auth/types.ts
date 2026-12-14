/**
 * How the app identifies the user to the trip server: the one AuthClient interface (ADR 0004; ADR 0005 addendum A1).
 * Implementations: DevAuthClient, OidcAuthClient and NoAuthClient (src/auth/index.ts, createAuthClient).
 *
 * OIDC integration contract (for the OidcAuthClient that replaces development sign-in):
 * - headers() returns `{ Authorization: 'Bearer <access token>' }` from the secure store, or `{}` when nobody is
 *   signed in. Tokens are secrets: never log them, never put them in errors, never store them in the offline store
 *   or in the offline identity binding (src/auth/session.ts).
 * - signOut() deletes the stored tokens.
 * - onUnauthorized(sentHeaders) is compare-and-delete: it clears the stored token only if it is the one that was
 *   rejected, so a newer token stored while a request was in flight survives.
 * - The server's GET /v1/session must return the internal users.id mapped from the token subject as `owner_id`
 *   (never the raw subject, an email or a display name), plus the server instance id. Offline copies are bound to
 *   that pair; the client never derives the owner itself.
 */
export type AuthKind = 'dev' | 'oidc' | 'none';

export interface AuthClient {
  readonly kind: AuthKind;
  /** Headers identifying the user on the next request. Empty when there is nobody signed in. */
  headers(): Promise<Record<string, string>>;
  /**
   * Optional extra: the headers headers() would return, when known without waiting (null otherwise). Lets a request
   * start in the same tick it was made, as it did before identities came from an AuthClient.
   */
  peekHeaders?(): Record<string, string> | null;
  /**
   * Optional extra: the headers the next signIn() will make current, when known synchronously (null when unknown,
   * e.g. an OIDC sign-in whose subject is decided by the identity provider). The session compares them with the
   * credential its binding was verified with: anything but a known match locks the previous owner's copies BEFORE
   * the credential changes (WP-OFFLINE-GAPS review H1).
   */
  peekNextHeaders?(): Record<string, string> | null;
  /**
   * Optional (required for offline access after a cold start with any client but development sign-in): an opaque,
   * stable, NON-SECRET identifier of the identity the stored credential was issued for (OIDC: e.g. a hash of the ID
   * token's `iss` + `sub`, persisted together with the tokens at sign-in, kept across token refreshes and deleted
   * with them by signOut()); null when nobody is signed in. Never a token. The session records it in the offline
   * binding when /v1/session verifies the credential, and boot() restores the binding only when it still matches
   * (WP-OFFLINE-GAPS review M-R3-1). Without it, a cold start keeps every copy locked until /v1/session answers.
   */
  credentialSubject?(): Promise<string | null>;
  signIn(): Promise<void>;
  signOut(): Promise<void>;
  /**
   * The server answered 401/403 to a request sent with `sentHeaders` (what headers() returned for it): forget that
   * credential so the next request does not reuse it. Only the credential that was actually sent is cleared.
   */
  onUnauthorized(sentHeaders: Record<string, string>): Promise<void>;
}

export type AuthErrorCode = 'AUTH_PROVIDER_NOT_CONFIGURED' | 'INVALID_DEV_USER';

export class AuthError extends Error {
  constructor(
    public code: AuthErrorCode,
    message: string,
  ) {
    super(message);
    this.name = 'AuthError';
  }
}
