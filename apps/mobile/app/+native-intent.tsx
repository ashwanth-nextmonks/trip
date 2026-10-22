import { safeSystemPath } from '../src/lib/routeParams';

// Runs on every incoming OS link before expo-router parses it. Oversized links open the trip list instead.
export function redirectSystemPath({ path }: { path: string; initial: boolean }): string {
  try {
    return safeSystemPath(path);
  } catch {
    return '/';
  }
}
