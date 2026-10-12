import { randomUUID } from 'expo-crypto';

// For a physical phone set EXPO_PUBLIC_API_URL to your computer's LAN IP (never localhost).
export const API_URL = process.env.EXPO_PUBLIC_API_URL || 'http://localhost:8000';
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

export async function request<T>(method: Method, path: string, body?: unknown, idempotencyKey?: string): Promise<T> {
  const headers: Record<string, string> = { 'X-Dev-User': DEV_USER, Accept: 'application/json' };
  if (body !== undefined) headers['Content-Type'] = 'application/json';
  if (method === 'POST' || method === 'PATCH') headers['Idempotency-Key'] = idempotencyKey ?? randomUUID();
  let res: Response;
  try {
    res = await fetch(`${API_URL}${path}`, { method, headers, body: body === undefined ? undefined : JSON.stringify(body) });
  } catch (e) {
    throw new OfflineError(e instanceof Error ? e.message : String(e));
  }
  if (res.status === 204) return undefined as T;
  const data = await res.json().catch(() => null);
  if (!res.ok) {
    const detail = data && typeof data.detail === 'object' && data.detail !== null ? data.detail : {};
    const message = typeof detail.message === 'string' ? detail.message : `Request failed (${res.status})`;
    throw new ApiError(res.status, typeof detail.code === 'string' ? detail.code : 'HTTP_ERROR', message, detail);
  }
  return data as T;
}

export const api = {
  get: <T>(path: string) => request<T>('GET', path),
  post: <T>(path: string, body?: unknown, key?: string) => request<T>('POST', path, body ?? {}, key),
  patch: <T>(path: string, body: unknown) => request<T>('PATCH', path, body),
  del: <T>(path: string) => request<T>('DELETE', path),
};
