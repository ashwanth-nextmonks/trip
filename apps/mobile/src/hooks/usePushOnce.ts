import { useRouter } from 'expo-router';
import { useCallback, useRef } from 'react';

/** router.push that ignores repeat taps on the same destination for a moment, so one tap opens one screen. */
export function usePushOnce(windowMs = 1500): (path: string) => void {
  const router = useRouter();
  const last = useRef<{ path: string; at: number } | null>(null);
  return useCallback(
    (path: string) => {
      const now = Date.now();
      if (last.current && last.current.path === path && now - last.current.at < windowMs) return;
      last.current = { path, at: now };
      router.push(path);
    },
    [router, windowMs],
  );
}
