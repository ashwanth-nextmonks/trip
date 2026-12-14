import * as SecureStore from 'expo-secure-store';

import { AuthError, type AuthClient } from './types';

export { AuthError, type AuthClient, type AuthErrorCode, type AuthKind } from './types';

/**
 * The one AuthClient factory (createAuthClient below). Which client a build gets depends on its variant
 * (src/api/client.ts resolveAppVariant) and on EXPO_PUBLIC_AUTH_MODE:
 * - unset: the development variant gets DevAuthClient; every other variant gets NoAuthClient (no sign-in at all).
 * - 'dev': the same, and a non-development variant also reports CLIENT_MISCONFIGURED (authConfigError).
 * - 'oidc': OidcAuthClient (Authorization: Bearer from the secure store). No identity provider is chosen yet, so its
 *   signIn() refuses and nothing ever stores a token: an OIDC build is signed out and fails closed.
 * - anything else: NoAuthClient and CLIENT_MISCONFIGURED.
 * Known limitation (until a real OIDC provider lands): every non-development build has no working sign-in, so its
 * requests carry no identity, GET /v1/session cannot verify anyone and every offline copy stays locked. See ./types.ts
 * for the contract an OIDC sign-in must meet.
 */
export type AuthMode = 'dev' | 'oidc';
export const AUTH_MODES: readonly AuthMode[] = ['dev', 'oidc'];
/** EXPO_PUBLIC_AUTH_MODE as built; '' when unset (the variant decides, see above). */
export const AUTH_MODE: string = process.env.EXPO_PUBLIC_AUTH_MODE ?? '';

export function isAuthMode(mode: string): mode is AuthMode {
  return (AUTH_MODES as readonly string[]).includes(mode);
}

/**
 * Null when this build may use its auth mode; otherwise a user-facing reason (CLIENT_MISCONFIGURED, checked before
 * every request in src/api/client.ts). Development sign-in needs the development variant; a release bundle only
 * resolves to that variant when it is an explicitly flagged local test build (resolveAppVariant), and
 * plugins/withReleaseAuthGuard.js refuses production and preview builds that ask for it.
 */
export function authConfigError(mode: string, variant: string): string | null {
  if (mode === '') return null;
  if (!isAuthMode(mode)) return 'This build has an unknown sign-in mode.';
  if (mode === 'dev' && variant !== 'development') {
    return 'This build uses development sign-in, which is only allowed in development builds.';
  }
  return null;
}

// Same protection as the offline package keys (src/offline/crypto.ts): readable only while unlocked, never backed up
// or migrated to another device.
const SECURE_OPTS: SecureStore.SecureStoreOptions = { keychainAccessible: SecureStore.WHEN_UNLOCKED_THIS_DEVICE_ONLY };
export const DEV_USER_KEY = 'trip.auth.dev_user';
/** Present after an explicit sign-out, so a restart does not sign the default development user back in. */
export const DEV_SIGNED_OUT_KEY = 'trip.auth.dev_signed_out';
/**
 * Same rule as the server's X-Dev-User header: 1-64 of [A-Za-z0-9_-], and never the `oidc_` prefix (any case), which
 * the server reserves for verified sign-ins.
 */
export const DEV_USER_PATTERN = /^(?![oO][iI][dD][cC]_)[A-Za-z0-9_-]{1,64}$/;

export type KeyValueStore = {
  get(key: string): Promise<string | null>;
  set(key: string, value: string): Promise<void>;
  del(key: string): Promise<void>;
};

export const secureKeyValueStore: KeyValueStore = {
  get: (k) => SecureStore.getItemAsync(k, SECURE_OPTS),
  set: (k, v) => SecureStore.setItemAsync(k, v, SECURE_OPTS),
  del: (k) => SecureStore.deleteItemAsync(k, SECURE_OPTS),
};

/**
 * Development sign-in (X-Dev-User). Constructed only for the development variant (createAuthClient). The server
 * accepts this header only with AUTH_MODE=dev. The selected user id is persisted in the secure store; on a first
 * launch with nothing stored and no explicit sign-out, `defaultUser` (EXPO_PUBLIC_DEV_USER) is used so the existing
 * development and pilot flows keep working.
 */
export class DevAuthClient implements AuthClient {
  readonly kind = 'dev' as const;
  private user: string | null = null;
  private pending: string | null = null;
  private loaded: Promise<void> | null = null;
  private rejecting = false;

  constructor(
    private readonly defaultUser: string,
    private readonly store: KeyValueStore = secureKeyValueStore,
  ) {}

  private load(): Promise<void> {
    this.loaded ??= (async () => {
      try {
        // The signed-out marker wins: a user id left behind by a partially failed sign-out never signs back in.
        if (await this.store.get(DEV_SIGNED_OUT_KEY)) {
          this.user = null;
          return;
        }
        const stored = await this.store.get(DEV_USER_KEY);
        if (stored && DEV_USER_PATTERN.test(stored)) {
          this.user = stored;
          return;
        }
        this.user = DEV_USER_PATTERN.test(this.defaultUser) ? this.defaultUser : null;
      } catch {
        this.user = null; // secure store unreadable: nobody is signed in (fail closed)
      }
    })();
    return this.loaded;
  }

  private loadedOnce = false;

  async headers(): Promise<Record<string, string>> {
    await this.load();
    this.loadedOnce = true;
    return this.current();
  }

  peekHeaders(): Record<string, string> | null {
    return this.loadedOnce ? this.current() : null;
  }

  /** The headers signIn() would make current (selected user, else the current one, else the default), if loaded. */
  peekNextHeaders(): Record<string, string> | null {
    if (!this.loadedOnce) return null;
    const next = this.pending ?? this.user ?? this.defaultUser;
    return DEV_USER_PATTERN.test(next) ? { 'X-Dev-User': next } : null;
  }

  private current(): Record<string, string> {
    if (this.rejecting || !this.user) return {};
    return { 'X-Dev-User': this.user };
  }

  /** The development user id that will be (or is) sent; for the development account screen only. */
  async selectedUser(): Promise<string | null> {
    await this.load();
    return this.pending ?? this.user;
  }

  /** Development only: chooses which user the next signIn() signs in as. */
  selectUser(id: string): void {
    if (!DEV_USER_PATTERN.test(id)) {
      throw new AuthError('INVALID_DEV_USER', 'Use 1–64 letters, digits, "-" or "_".');
    }
    this.pending = id;
  }

  async signIn(): Promise<void> {
    await this.load();
    const next = this.pending ?? this.user ?? this.defaultUser;
    if (!DEV_USER_PATTERN.test(next)) throw new AuthError('INVALID_DEV_USER', 'Use 1–64 letters, digits, "-" or "_".');
    await this.store.set(DEV_USER_KEY, next);
    await this.store.del(DEV_SIGNED_OUT_KEY);
    this.user = next;
    this.pending = null;
  }

  async signOut(): Promise<void> {
    await this.load();
    this.user = null; // in memory first: no request after this point carries the identity
    this.pending = null;
    // The user id goes first, then the marker; any failure is thrown to the caller (session.signOut surfaces it).
    await this.store.del(DEV_USER_KEY);
    await this.store.set(DEV_SIGNED_OUT_KEY, '1');
  }

  async onUnauthorized(_sentHeaders: Record<string, string>): Promise<void> {
    // Nothing to clear: the development user id is not a credential.
  }

  /** Development/test only: send no identity, so the server answers a REAL 401. */
  simulateRejection(on: boolean): void {
    this.rejecting = on;
  }
}

/** Every non-development build until a sign-in provider lands: no identity, no sign-in. */
export class NoAuthClient implements AuthClient {
  readonly kind = 'none' as const;
  async headers(): Promise<Record<string, string>> {
    return {};
  }
  peekHeaders(): Record<string, string> {
    return {};
  }
  async signIn(): Promise<void> {
    throw new AuthError('AUTH_PROVIDER_NOT_CONFIGURED', 'Sign-in is not available in this build yet.');
  }
  async signOut(): Promise<void> {}
  async onUnauthorized(_sentHeaders: Record<string, string>): Promise<void> {}
}

export const ACCESS_TOKEN_KEY = 'trip.auth.access_token';

function bearerToken(headers: Record<string, string>): string | null {
  const value = headers.Authorization;
  return typeof value === 'string' && value.startsWith('Bearer ') ? value.slice('Bearer '.length) : null;
}

/**
 * OIDC bearer-token client (EXPO_PUBLIC_AUTH_MODE=oidc). A seam only: no identity provider is chosen, so signIn()
 * refuses and nothing stores a token; until then it sends no identity. The future sign-in must follow the contract
 * in ./types.ts and docs/AUTH_INTEGRATION.md (authorization code + PKCE in the system browser, tokens only in the
 * secure store, credentialSubject persisted with them).
 */
export class OidcAuthClient implements AuthClient {
  readonly kind = 'oidc' as const;
  /** The token headers() last read (undefined = not read yet), so peekHeaders() can answer synchronously. */
  private cached: string | null | undefined = undefined;
  /**
   * Token store operations run one at a time, in call order (architecture/code review): a read that started before a
   * sign-out cannot put the old token back into memory, and compare-and-delete cannot delete a token stored between
   * its read and its delete.
   */
  private chain: Promise<unknown> = Promise.resolve();

  constructor(private readonly store: KeyValueStore = secureKeyValueStore) {}

  private serial<T>(op: () => Promise<T>): Promise<T> {
    const run = this.chain.then(op, op);
    this.chain = run.catch(() => undefined);
    return run;
  }

  private headersFor(token: string | null): Record<string, string> {
    return token ? { Authorization: `Bearer ${token}` } : {};
  }

  /**
   * Throws when the secure store cannot be read (e.g. iOS before first unlock). That is "cannot tell", not "signed
   * out": the request goes without identity and a 401 for it cannot be matched to the current credential, so it
   * locks nothing (src/api/client.ts handleUnauthorized); a session check reports an error, never a rejection.
   */
  async headers(): Promise<Record<string, string>> {
    return this.serial(async () => {
      this.cached = undefined;
      const token = await this.store.get(ACCESS_TOKEN_KEY);
      this.cached = token;
      return this.headersFor(token);
    });
  }

  peekHeaders(): Record<string, string> | null {
    return this.cached === undefined ? null : this.headersFor(this.cached);
  }

  /** The identity provider decides who signs in next: unknown, so the session locks the previous owner first. */
  peekNextHeaders(): null {
    return null;
  }

  /**
   * Null until a real sign-in persists the subject (a non-secret hash of the ID token's iss + sub) with the tokens.
   * Until then a cold start restores no offline binding and copies stay locked until GET /v1/session answers.
   */
  async credentialSubject(): Promise<string | null> {
    return null;
  }

  /** Test seam (and the future signIn()'s last step): store an access token obtained from the identity provider. */
  async storeAccessToken(token: string): Promise<void> {
    await this.serial(async () => {
      await this.store.set(ACCESS_TOKEN_KEY, token);
      this.cached = token;
    });
  }

  async signIn(): Promise<void> {
    // TODO(auth): OAuth 2.0 authorization code + PKCE with the chosen identity provider in the system browser (never
    // an embedded web view), redirect on the app scheme, state and nonce checked. Needs a new dependency and a new
    // development build, so it lands once a provider is chosen. Tokens are validated server-side only.
    throw new AuthError('AUTH_PROVIDER_NOT_CONFIGURED', 'Sign-in is not available in this build yet.');
  }

  async signOut(): Promise<void> {
    this.cached = null; // in memory first: no request after this point carries the token
    await this.serial(async () => {
      this.cached = null;
      await this.store.del(ACCESS_TOKEN_KEY); // a failure is thrown to the caller (session.signOut surfaces it)
    });
  }

  /** Compare-and-delete: clears the stored token only if it is the one that was rejected. */
  async onUnauthorized(sentHeaders: Record<string, string>): Promise<void> {
    const sent = bearerToken(sentHeaders);
    if (!sent) return;
    await this.serial(async () => {
      const stored = await this.store.get(ACCESS_TOKEN_KEY);
      if (stored === sent) {
        this.cached = null;
        await this.store.del(ACCESS_TOKEN_KEY);
      }
    });
  }
}

/**
 * The one AuthClient for this build (see the rules at the top). Development sign-in exists only in the development
 * variant; an unknown or disallowed mode gets NoAuthClient, never a guessed identity.
 */
export function createAuthClient(variant: string, defaultDevUser: string, mode: string = AUTH_MODE): AuthClient {
  if (mode === 'oidc') return new OidcAuthClient();
  if ((mode === '' || mode === 'dev') && variant === 'development') return new DevAuthClient(defaultDevUser);
  return new NoAuthClient();
}

export const isDevAuthClient = (c: AuthClient): c is DevAuthClient => c instanceof DevAuthClient;
