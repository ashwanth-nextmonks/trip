import { useCallback, useEffect, useRef, useState } from 'react';

import { ApiError, OfflineError } from '../api/client';

export type LoadState<T> = {
  data: T | null;
  error: string | null;
  offline: boolean;
  loading: boolean;
  reload: () => Promise<void>;
};

export function describeError(e: unknown): string {
  if (e instanceof OfflineError) return 'Cannot reach the trip server. Check your connection and EXPO_PUBLIC_API_URL.';
  if (e instanceof ApiError) return e.message;
  return e instanceof Error ? e.message : String(e);
}

export function useLoad<T>(loader: () => Promise<T>, deps: unknown[]): LoadState<T> {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [offline, setOffline] = useState(false);
  const [loading, setLoading] = useState(true);
  const alive = useRef(true);
  // Only the most recent request may write state; an older one resolving later must not replace newer data.
  const seq = useRef(0);
  // eslint-disable-next-line react-hooks/exhaustive-deps
  const run = useCallback(loader, deps);

  const reload = useCallback(async () => {
    const id = ++seq.current;
    const current = () => alive.current && id === seq.current;
    // Must stay before the first await: callers (TripListScreen's pull indicator) rely on loading=true being set in
    // the same batch as their own state update.
    setLoading(true);
    try {
      const value = await run();
      if (!current()) return;
      setData(value);
      setError(null);
      setOffline(false);
    } catch (e) {
      if (!current()) return;
      setError(describeError(e));
      setOffline(e instanceof OfflineError);
    } finally {
      if (current()) setLoading(false);
    }
  }, [run]);

  useEffect(() => {
    alive.current = true;
    reload();
    return () => {
      alive.current = false;
    };
  }, [reload]);

  return { data, error, offline, loading, reload };
}
