import * as SecureStore from 'expo-secure-store';

// How the app identifies the user to the trip server. Selected at build time by EXPO_PUBLIC_AUTH_MODE:
// - 'dev' (default): sends X-Dev-User. The server accepts it only with AUTH_MODE=dev, and this app refuses to send
//   it from any non-development build (see authConfigError).
// - 'oidc': sends `Authorization: Bearer <access token>` from the device's secure store.
// Tokens are secrets: never log them, never put them in error messages.

export type AuthMode = 'dev' | 'oidc';
export const AUTH_MODES: readonly AuthMode[] = ['dev', 'oidc'];
export const AUTH_MODE: string = process.env.EXPO_PUBLIC_AUTH_MODE || 'dev';

// Development-only identity; the server refuses this auth mode outside development/test.
export const DEV_USER = process.env.EXPO_PUBLIC_DEV_USER || 'dev-traveler';

export interface AuthClient {
  readonly kind: AuthMode;
  /** Headers identifying the user on the next request. Empty when there is nobody signed in. */
  headers(): Promise<Record<string, string>>;
  signIn(): Promise<void>;
  signOut(): Promise<void>;
  /**
   * The server answered 401 to a request sent with `sentHeaders` (what headers() returned for it): forget that
   * credential so the next request does not reuse it. Only the credential that was actually sent is cleared; a newer
   * one stored while the request was in flight is kept.
   */
  onUnauthorized(sentHeaders: Record<string, string>): Promise<void>;
}

export type AuthErrorCode = 'AUTH_PROVIDER_NOT_CONFIGURED';

export class AuthError extends Error {
  constructor(
    public code: AuthErrorCode,
    message: string,
  ) {
    super(message);
    this.name = 'AuthError';
  }
}

export function isAuthMode(mode: string): mode is AuthMode {
  return (AUTH_MODES as readonly string[]).includes(mode);
}

/**
 * Null when this auth mode may be used by this build; otherwise a user-facing reason (CLIENT_MISCONFIGURED).
 * Development sign-in needs both a development variant and a development (__DEV__) bundle, so a release bundle can
 * never send X-Dev-User even if its variant is misconfigured.
 */
export function authConfigError(mode: string, variant: string, isDevBundle: boolean = __DEV__): string | null {
  if (!isAuthMode(mode)) return 'This build has an unknown sign-in mode.';
  if (mode === 'dev' && (variant !== 'development' || !isDevBundle)) {
    return 'This build uses development sign-in, which is only allowed in development builds.';
  }
  return null;
}

export class DevAuthClient implements AuthClient {
  readonly kind = 'dev' as const;
  constructor(private readonly user: string = DEV_USER) {}
  async headers(): Promise<Record<string, string>> {
    return { 'X-Dev-User': this.user };
  }
  async signIn(): Promise<void> {}
  async signOut(): Promise<void> {}
  async onUnauthorized(_sentHeaders: Record<string, string>): Promise<void> {}
}

// Same protection as the offline package keys (src/offline/crypto.ts): readable only while unlocked, never backed up
// or migrated to another device.
const SECURE_OPTS: SecureStore.SecureStoreOptions = { keychainAccessible: SecureStore.WHEN_UNLOCKED_THIS_DEVICE_ONLY };
export const ACCESS_TOKEN_KEY = 'trip.auth.access_token';

function bearerToken(headers: Record<string, string>): string | null {
  const value = headers.Authorization;
  return typeof value === 'string' && value.startsWith('Bearer ') ? value.slice('Bearer '.length) : null;
}

export class OidcAuthClient implements AuthClient {
  readonly kind = 'oidc' as const;

  async headers(): Promise<Record<string, string>> {
    const token = await SecureStore.getItemAsync(ACCESS_TOKEN_KEY, SECURE_OPTS);
    return token ? { Authorization: `Bearer ${token}` } : {};
  }

  /** Store a token obtained by signIn(). */
  async storeAccessToken(token: string): Promise<void> {
    await SecureStore.setItemAsync(ACCESS_TOKEN_KEY, token, SECURE_OPTS);
  }

  async signIn(): Promise<void> {
    // TODO(auth): implement OAuth 2.0 Authorization Code + PKCE with the chosen identity provider via
    // expo-auth-session (system browser, never an embedded web view; redirect on the app scheme). This needs a new
    // dependency and a new development build, so it lands once a provider is chosen. On success: storeAccessToken()
    // (and a refresh token, also in the secure store); validate issuer/audience server-side only.
    throw new AuthError('AUTH_PROVIDER_NOT_CONFIGURED', 'Sign-in is not available in this build yet.');
  }

  async signOut(): Promise<void> {
    await SecureStore.deleteItemAsync(ACCESS_TOKEN_KEY, SECURE_OPTS);
  }

  /** Compare-and-delete: clears the stored token only if it is the one that was rejected. */
  async onUnauthorized(sentHeaders: Record<string, string>): Promise<void> {
    const sent = bearerToken(sentHeaders);
    if (!sent) return;
    const stored = await SecureStore.getItemAsync(ACCESS_TOKEN_KEY, SECURE_OPTS);
    if (stored === sent) await SecureStore.deleteItemAsync(ACCESS_TOKEN_KEY, SECURE_OPTS);
  }
}

/** The auth client for a mode. Callers check authConfigError first (src/api/client.ts does, before every request). */
export function createAuthClient(mode: AuthMode): AuthClient {
  return mode === 'oidc' ? new OidcAuthClient() : new DevAuthClient();
}
