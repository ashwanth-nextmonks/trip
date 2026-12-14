import { randomUUID } from 'expo-crypto';

import { AUTH_MODE, type AuthClient, authConfigError, createAuthClient } from '../auth';

// Development: set EXPO_PUBLIC_API_URL to your computer's LAN IP (never localhost on a phone).
// Any non-development build must use an explicit https:// URL; otherwise every request fails closed.
/**
 * A release bundle (not __DEV__) is `development` only when it is explicitly a local test build
 * (EXPO_PUBLIC_LOCAL_TEST_BUILD=1, docs/acceptance/offline-gaps): a variant of `development` inherited from a
 * developer's .env must never ship development sign-in in a sideloaded release build. It becomes `production` (no
 * sign-in, https only) instead.
 */
export function resolveAppVariant(requested: string | undefined, isDev: boolean, localTestBuild: string | undefined): string {
  const variant = requested ?? (isDev ? 'development' : 'production');
  return variant === 'development' && !isDev && localTestBuild !== '1' ? 'production' : variant;
}
export const APP_VARIANT = resolveAppVariant(process.env.EXPO_PUBLIC_APP_VARIANT, __DEV__, process.env.EXPO_PUBLIC_LOCAL_TEST_BUILD);
export const API_URL = process.env.EXPO_PUBLIC_API_URL || (APP_VARIANT === 'development' ? 'http://localhost:8000' : '');

export function apiConfigError(url: string = API_URL, variant: string = APP_VARIANT): string | null {
  if (!url) return 'No server address is configured for this build.';
  if (variant !== 'development' && !url.startsWith('https://')) return 'This build requires a secure (https) server address.';
  return null;
}
// Default development user (first launch of a development build only); the server refuses this auth mode outside
// development/test. Requests take their identity from the current AuthClient, never from this constant directly.
export const DEV_USER = process.env.EXPO_PUBLIC_DEV_USER || 'dev-traveler';

/** Why this build must not send requests at all, or null. Release builds never send the development identity. */
export function clientConfigError(variant: string = APP_VARIANT, mode: string = AUTH_MODE): string | null {
  return apiConfigError(API_URL, variant) ?? authConfigError(mode, variant);
}

let authClient: AuthClient | null = null;

/** The AuthClient that supplies request headers (created on first use for this build's variant). */
export function getAuthClient(): AuthClient {
  authClient ??= createAuthClient(APP_VARIANT, DEV_USER);
  return authClient;
}

export function setAuthClient(client: AuthClient): void {
  authClient = client;
}

/**
 * Error codes with which a 403 means "this credential is no longer accepted" (part of the server/OIDC contract in
 * ADR 0004). Any other 403 (CONSENT_REQUIRED, CURATION_FORBIDDEN, a missing role, ...) is a permission answer about
 * one request: it never locks the session or clears the credential.
 */
export const AUTH_REJECTION_CODES: readonly string[] = ['UNAUTHENTICATED', 'SESSION_REVOKED', 'ACCOUNT_DISABLED'];

/** An authoritative rejection of the credential: any 401, or a 403 whose code is in AUTH_REJECTION_CODES. */
export const isAuthRejection = (status: number, code: string | null | undefined) =>
  status === 401 || (status === 403 && typeof code === 'string' && AUTH_REJECTION_CODES.includes(code));

/** Called when the CURRENT credential was rejected (isAuthRejection); registered by src/auth/session.ts. */
let unauthorizedListener: (() => void) | null = null;
export function setUnauthorizedListener(fn: (() => void) | null): void {
  unauthorizedListener = fn;
}

/** The session verification route: the only request allowed while the session is locked (it is how sign-in unlocks). */
export const SESSION_PATH = '/v1/session';

/**
 * True while no identity is established: the session is rejected, signed out or `none` (registered by
 * src/auth/session.ts, the one authority; until it registers every request counts as locked). Every request except
 * GET /v1/session is then refused before it is sent, and a read that completes after the lock is discarded: a 200
 * from a private endpoint never shows private data or restores the session.
 */
let sessionLocked: (() => boolean) | null = null;
export function setSessionLockCheck(fn: (() => boolean) | null): void {
  sessionLocked = fn;
}

/** A private request refused (or its late answer discarded) because the session is rejected or signed out. */
export class SessionLockedError extends Error {
  constructor() {
    super('Your sign-in is not confirmed. Sign in, or try again when you are online.');
  }
}

function assertSessionOpen(method: Method, path: string): void {
  if (method === 'GET' && path === SESSION_PATH) return;
  if (!sessionLocked || sessionLocked()) throw new SessionLockedError();
}

const sameHeaders = (a: Record<string, string>, b: Record<string, string>) => {
  const ka = Object.keys(a).sort();
  const kb = Object.keys(b).sort();
  return ka.length === kb.length && ka.every((k, i) => k === kb[i] && a[k] === b[k]);
};

/**
 * An auth rejection (isAuthRejection) locks the session only if the request was sent by the current client with the headers it would send
 * now: a stale request from before a sign-out or account switch must not lock the identity that replaced it.
 */
async function handleUnauthorized(client: AuthClient, sent: Record<string, string>): Promise<void> {
  let current = false;
  try {
    current = client === getAuthClient() && sameHeaders(sent, await client.headers());
  } catch {
    current = false; // cannot tell whether it was the current credential: do not lock on a maybe-stale answer
  }
  if (!current) return;
  try {
    await client.onUnauthorized(sent);
  } catch {
    // clearing the credential is best effort; the session is still locked below
  }
  unauthorizedListener?.();
}

export class ApiError extends Error {
  constructor(
    public status: number,
    public code: string,
    message: string,
    public detail: Record<string, unknown> = {},
  ) {
    super(message);
  }
}

/** The server could not be reached. Callers fall back to cached, read-only data. */
export class OfflineError extends Error {}

type Method = 'GET' | 'POST' | 'PATCH' | 'DELETE';

async function send(method: Method, path: string, body?: unknown, idempotencyKey?: string, signal?: AbortSignal): Promise<Response> {
  const configError = clientConfigError();
  if (configError) throw new ApiError(0, 'CLIENT_MISCONFIGURED', configError);
  assertSessionOpen(method, path);
  const client = getAuthClient();
  let authHeaders: Record<string, string>;
  try {
    authHeaders = client.peekHeaders?.() ?? (await client.headers());
  } catch {
    authHeaders = {}; // identity unreadable: send none (the server answers 401), never a guessed one
  }
  const headers: Record<string, string> = { ...authHeaders, Accept: 'application/json' };
  if (body !== undefined) headers['Content-Type'] = 'application/json';
  if (method === 'POST' || method === 'PATCH') headers['Idempotency-Key'] = idempotencyKey ?? randomUUID();
  let res: Response;
  try {
    res = await fetch(`${API_URL}${path}`, {
      method,
      headers,
      body: body === undefined ? undefined : JSON.stringify(body),
      ...(signal ? { signal } : {}),
    });
  } catch (e) {
    throw new OfflineError(e instanceof Error ? e.message : String(e));
  }
  if (!res.ok) {
    const data = await res.json().catch(() => null);
    const detail = data && typeof data.detail === 'object' && data.detail !== null ? data.detail : {};
    const message = typeof detail.message === 'string' ? detail.message : `Request failed (${res.status})`;
    const code = typeof detail.code === 'string' ? detail.code : 'HTTP_ERROR';
    // Forget the rejected credential (compare-and-delete: only the one this request carried, and only if it is still
    // current) and lock the session; a failure to clear it must not hide the server's answer.
    if (isAuthRejection(res.status, code)) await handleUnauthorized(client, authHeaders);
    throw new ApiError(res.status, code, message, detail);
  }
  // A read that completes after the session locked is discarded. A write the server already answered is returned:
  // it was sent under the established identity, and hiding its outcome would misreport it (review M-2).
  if (method === 'GET') assertSessionOpen(method, path);
  return res;
}

export async function request<T>(method: Method, path: string, body?: unknown, idempotencyKey?: string, signal?: AbortSignal): Promise<T> {
  const res = await send(method, path, body, idempotencyKey, signal);
  if (res.status === 204) return undefined as T;
  const data = (await res.json().catch(() => null)) as T;
  if (method === 'GET') assertSessionOpen(method, path);
  return data;
}

/** Exact response text (no JSON round-trip), for content that is verified against a checksum. */
async function requestText(path: string): Promise<string> {
  const res = await send('GET', path);
  let text: string;
  try {
    text = await res.text();
  } catch (e) {
    throw new OfflineError(e instanceof Error ? e.message : String(e));
  }
  assertSessionOpen('GET', path);
  return text;
}

export const api = {
  get: <T>(path: string) => request<T>('GET', path),
  getText: (path: string) => requestText(path),
  post: <T>(path: string, body?: unknown, key?: string) => request<T>('POST', path, body ?? {}, key),
  patch: <T>(path: string, body: unknown) => request<T>('PATCH', path, body),
  del: <T>(path: string) => request<T>('DELETE', path),
};

/** How long a trip-status check may take before it counts as "server unreachable" (never as "deleted"). */
export const STATUS_TIMEOUT_MS = 10_000;

/**
 * The server's answer about one trip, from GET /v1/trips/{id}/status. Only `active` and `deleted` are positive
 * answers, and only they carry the server instance id. Everything else is a reason we could not find out.
 */
export type TripStatusResult =
  | { kind: 'active'; serverInstanceId: string }
  | { kind: 'deleted'; serverInstanceId: string; deletedAt: string }
  | { kind: 'not_found' } // 404 TRIP_NOT_FOUND: never existed here, another owner, reset database, purged, erased
  | { kind: 'unauthorized' } // 401, or 403 with an AUTH_REJECTION_CODES code (another 403 is 'error')
  | { kind: 'unreachable' } // network error or timeout
  | { kind: 'error' }; // 5xx, other statuses, malformed or mismatched body, misconfigured client

const nonEmpty = (v: unknown): v is string => typeof v === 'string' && v.trim() !== '';

/** Strict: the body must be exactly about `tripId`, with a known state and a consistent `deleted_at`. */
export function parseTripStatus(body: unknown, tripId: string): TripStatusResult {
  if (!body || typeof body !== 'object' || Array.isArray(body)) return { kind: 'error' };
  const b = body as Record<string, unknown>;
  if (b.trip_id !== tripId || !nonEmpty(b.server_instance_id)) return { kind: 'error' };
  if (b.state === 'active' && b.deleted_at === null) return { kind: 'active', serverInstanceId: b.server_instance_id };
  if (b.state === 'deleted' && nonEmpty(b.deleted_at) && !Number.isNaN(Date.parse(b.deleted_at))) {
    return { kind: 'deleted', serverInstanceId: b.server_instance_id, deletedAt: b.deleted_at };
  }
  return { kind: 'error' };
}

/** Never throws: any failure is reported as a kind of "could not find out". */
export async function getTripStatus(tripId: string, timeoutMs: number = STATUS_TIMEOUT_MS): Promise<TripStatusResult> {
  const ctl = new AbortController();
  let timer: ReturnType<typeof setTimeout> | undefined;
  // Abort the request, and also stop waiting even if the platform ignores the abort (e.g. a stalled body read).
  const timeout = new Promise<never>((_, reject) => {
    timer = setTimeout(() => {
      ctl.abort();
      reject(new OfflineError('Trip status check timed out'));
    }, timeoutMs);
  });
  try {
    const body = await Promise.race([
      request<unknown>('GET', `/v1/trips/${encodeURIComponent(tripId)}/status`, undefined, undefined, ctl.signal),
      timeout,
    ]);
    return parseTripStatus(body, tripId);
  } catch (e) {
    if (e instanceof OfflineError) return { kind: 'unreachable' };
    if (e instanceof ApiError) {
      if (e.status === 404 && e.code === 'TRIP_NOT_FOUND') return { kind: 'not_found' };
      if (isAuthRejection(e.status, e.code)) return { kind: 'unauthorized' };
    }
    return { kind: 'error' };
  } finally {
    clearTimeout(timer);
  }
}
