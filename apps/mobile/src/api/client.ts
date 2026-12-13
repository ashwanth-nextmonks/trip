import { randomUUID } from 'expo-crypto';

import { AUTH_MODE, type AuthClient, authConfigError, createAuthClient, isAuthMode } from '../auth';

// Development: set EXPO_PUBLIC_API_URL to your computer's LAN IP (never localhost on a phone).
// Any non-development build must use an explicit https:// URL; otherwise every request fails closed.
export const APP_VARIANT = process.env.EXPO_PUBLIC_APP_VARIANT ?? (__DEV__ ? 'development' : 'production');
export const API_URL = process.env.EXPO_PUBLIC_API_URL || (APP_VARIANT === 'development' ? 'http://localhost:8000' : '');

export function apiConfigError(url: string = API_URL, variant: string = APP_VARIANT): string | null {
  if (!url) return 'No server address is configured for this build.';
  if (variant !== 'development' && !url.startsWith('https://')) return 'This build requires a secure (https) server address.';
  return null;
}

export { DEV_USER } from '../auth';

// Built from EXPO_PUBLIC_AUTH_MODE on first use; tests inject their own.
let authClient: AuthClient | null = null;

export function setAuthClient(client: AuthClient | null): void {
  authClient = client;
}

/** The client's auth, or null when this build's auth mode is unknown (reported as CLIENT_MISCONFIGURED). */
export function getAuthClient(): AuthClient | null {
  if (!authClient && isAuthMode(AUTH_MODE)) authClient = createAuthClient(AUTH_MODE);
  return authClient;
}

/** Why this build must not send requests at all, or null. Release builds never send the development identity. */
export function clientConfigError(variant: string = APP_VARIANT): string | null {
  return apiConfigError(API_URL, variant) ?? authConfigError(getAuthClient()?.kind ?? AUTH_MODE, variant);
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

async function send(method: Method, path: string, body?: unknown, idempotencyKey?: string): Promise<Response> {
  const configError = clientConfigError();
  const auth = getAuthClient();
  if (configError || !auth) throw new ApiError(0, 'CLIENT_MISCONFIGURED', configError ?? 'This build has an unknown sign-in mode.');
  const authHeaders = await auth.headers();
  const headers: Record<string, string> = { ...authHeaders, Accept: 'application/json' };
  if (body !== undefined) headers['Content-Type'] = 'application/json';
  if (method === 'POST' || method === 'PATCH') headers['Idempotency-Key'] = idempotencyKey ?? randomUUID();
  let res: Response;
  try {
    res = await fetch(`${API_URL}${path}`, { method, headers, body: body === undefined ? undefined : JSON.stringify(body) });
  } catch (e) {
    throw new OfflineError(e instanceof Error ? e.message : String(e));
  }
  if (!res.ok) {
    // Forget the rejected credential; a failure to do so must not hide the server's answer.
    // Only the credential this request carried is cleared (a newer sign-in during the request is kept).
    if (res.status === 401) await auth.onUnauthorized(authHeaders).catch(() => undefined);
    const data = await res.json().catch(() => null);
    const detail = data && typeof data.detail === 'object' && data.detail !== null ? data.detail : {};
    const message = typeof detail.message === 'string' ? detail.message : `Request failed (${res.status})`;
    throw new ApiError(res.status, typeof detail.code === 'string' ? detail.code : 'HTTP_ERROR', message, detail);
  }
  return res;
}

export async function request<T>(method: Method, path: string, body?: unknown, idempotencyKey?: string): Promise<T> {
  const res = await send(method, path, body, idempotencyKey);
  if (res.status === 204) return undefined as T;
  return (await res.json().catch(() => null)) as T;
}

/** Exact response text (no JSON round-trip), for content that is verified against a checksum. */
async function requestText(path: string): Promise<string> {
  const res = await send('GET', path);
  try {
    return await res.text();
  } catch (e) {
    throw new OfflineError(e instanceof Error ? e.message : String(e));
  }
}

export const api = {
  get: <T>(path: string) => request<T>('GET', path),
  getText: (path: string) => requestText(path),
  post: <T>(path: string, body?: unknown, key?: string) => request<T>('POST', path, body ?? {}, key),
  patch: <T>(path: string, body: unknown) => request<T>('PATCH', path, body),
  del: <T>(path: string) => request<T>('DELETE', path),
};
