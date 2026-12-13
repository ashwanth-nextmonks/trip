import { useCallback, useEffect, useRef, useState } from 'react';

import { ApiError, OfflineError } from '../api/client';
import { getAccessContext } from '../auth/session';
import { useAccessContext } from '../auth/useAccess';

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

/**
 * Loads data for a screen. The session generation (src/auth/session.ts) is an implicit dependency: a sign-out or
 * account switch reloads, data loaded under an older generation is never shown, and a result that arrives after
 * the generation changed is dropped.
 */
export function useLoad<T>(loader: () => Promise<T>, deps: unknown[]): LoadState<T> {
  const { generation } = useAccessContext();
  const [loaded, setData] = useState<{ value: T; generation: number } | null>(null);
  const data = loaded && loaded.generation === generation ? loaded.value : null;
  const [error, setError] = useState<string | null>(null);
  const [offline, setOffline] = useState(false);
  const [loading, setLoading] = useState(true);
  const alive = useRef(true);
  // Only the most recent request may write state; an older one resolving later must not replace newer data.
  const seq = useRef(0);
  // eslint-disable-next-line react-hooks/exhaustive-deps
  const run = useCallback(loader, [...deps, generation]);

  const reload = useCallback(async () => {
    const id = ++seq.current;
    const startGeneration = getAccessContext().generation;
    const current = () => alive.current && id === seq.current && getAccessContext().generation === startGeneration;
    // Must stay before the first await: callers (TripListScreen's pull indicator) rely on loading=true being set in
    // the same batch as their own state update.
    setLoading(true);
    try {
      const value = await run();
      if (!current()) return;
      setData({ value, generation: startGeneration });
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
