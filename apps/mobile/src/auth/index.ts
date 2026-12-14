import * as SecureStore from 'expo-secure-store';

import { AuthError, type AuthClient } from './types';

export { AuthError, type AuthClient, type AuthErrorCode, type AuthKind } from './types';

/**
 * Known limitation (until OIDC lands): every build that is not the development variant uses NoAuthClient, so it
 * has no sign-in at all. Its requests carry no identity, GET /v1/session cannot verify anyone, and every offline
 * copy on such a build stays locked. See ./types.ts for the contract an OidcAuthClient must meet.
 */

// Same protection as the offline package keys (src/offline/crypto.ts): readable only while unlocked, never backed up
// or migrated to another device.
const SECURE_OPTS: SecureStore.SecureStoreOptions = { keychainAccessible: SecureStore.WHEN_UNLOCKED_THIS_DEVICE_ONLY };
export const DEV_USER_KEY = 'trip.auth.dev_user';
/** Present after an explicit sign-out, so a restart does not sign the default development user back in. */
export const DEV_SIGNED_OUT_KEY = 'trip.auth.dev_signed_out';
/** Same rule as the server's X-Dev-User header. */
export const DEV_USER_PATTERN = /^[A-Za-z0-9_-]{1,64}$/;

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

/** Every non-development build until OIDC lands: no identity, no sign-in. */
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

/** The development client exists only in the development variant; every other variant gets NoAuthClient. */
export function createAuthClient(variant: string, defaultDevUser: string): AuthClient {
  return variant === 'development' ? new DevAuthClient(defaultDevUser) : new NoAuthClient();
}

export const isDevAuthClient = (c: AuthClient): c is DevAuthClient => c instanceof DevAuthClient;
