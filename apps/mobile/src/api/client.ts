import { randomUUID } from 'expo-crypto';

// Development: set EXPO_PUBLIC_API_URL to your computer's LAN IP (never localhost on a phone).
// Any non-development build must use an explicit https:// URL; otherwise every request fails closed.
export const APP_VARIANT = process.env.EXPO_PUBLIC_APP_VARIANT ?? (__DEV__ ? 'development' : 'production');
export const API_URL = process.env.EXPO_PUBLIC_API_URL || (APP_VARIANT === 'development' ? 'http://localhost:8000' : '');

export function apiConfigError(url: string = API_URL, variant: string = APP_VARIANT): string | null {
  if (!url) return 'No server address is configured for this build.';
  if (variant !== 'development' && !url.startsWith('https://')) return 'This build requires a secure (https) server address.';
  return null;
}
// Development-only identity; the server refuses this auth mode outside development/test.
export const DEV_USER = process.env.EXPO_PUBLIC_DEV_USER || 'dev-traveler';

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
  const configError = apiConfigError();
  if (configError) throw new ApiError(0, 'CLIENT_MISCONFIGURED', configError);
  const headers: Record<string, string> = { 'X-Dev-User': DEV_USER, Accept: 'application/json' };
  if (body !== undefined) headers['Content-Type'] = 'application/json';
  if (method === 'POST' || method === 'PATCH') headers['Idempotency-Key'] = idempotencyKey ?? randomUUID();
  let res: Response;
  try {
    res = await fetch(`${API_URL}${path}`, { method, headers, body: body === undefined ? undefined : JSON.stringify(body) });
  } catch (e) {
    throw new OfflineError(e instanceof Error ? e.message : String(e));
  }
  if (!res.ok) {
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
