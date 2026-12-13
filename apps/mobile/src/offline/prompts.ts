/**
 * Session-only UI state for offline-copy questions and removal notices, shared by every screen that lists or opens
 * copies. Nothing here is persisted: "Decide later" lasts until the app restarts, and a pending question is only a
 * question (answering "Keep" is stored by the caller in the offline store).
 */
import { AccessibilityInfo } from 'react-native';

import type { Ask } from './reconcile';

export type RemovalNotice = { tripId: string; title: string | null; message: string };
export type PromptState = { asks: Ask[]; notices: RemovalNotice[] };

let state: PromptState = { asks: [], notices: [] };
/** `${tripId}|${serverKey}` the user answered "Decide later" for, this session. */
const later = new Set<string>();
const listeners = new Set<() => void>();
const laterKey = (tripId: string, serverKey: string) => JSON.stringify([tripId, serverKey]);

function set(next: PromptState) {
  state = next;
  for (const l of listeners) l();
}

function announce(message: string) {
  try {
    AccessibilityInfo.announceForAccessibility(message);
  } catch {
    // announcements are best effort; the text stays on screen
  }
}

/**
 * Focused views that show prompts: `null` shows every trip's, a trip id only that trip's. Views register on focus
 * and unregister on blur (a screen under a pushed one, e.g. the trip list under SOS, stays mounted but is not on
 * screen). A result is announced only while some focused view shows it, so a check that finishes after the user
 * left the screen that started it does not speak about something that is not on screen. The prompt itself is still
 * kept and shown wherever the user goes next, without a second announcement.
 */
const viewers = new Map<symbol, string | null>();

export function registerPromptViewer(tripId: string | null): () => void {
  const key = Symbol('prompt-viewer');
  viewers.set(key, tripId);
  return () => {
    viewers.delete(key);
  };
}

const shown = (tripId: string) => [...viewers.values()].some((v) => v === null || v === tripId);

export const subscribePrompts = (l: () => void) => {
  listeners.add(l);
  return () => {
    listeners.delete(l);
  };
};
export const getPrompts = (): PromptState => state;

export const askTitle = (a: Pick<Ask, 'title'>) => a.title ?? 'Offline copy that cannot be read on this device';
export const noticeText = (title: string | null) =>
  `Trip ${title ?? '(title unreadable)'} was deleted on the server; removed from this device.`;

/**
 * Applies the outcome of one reconciliation. `scope` limits which trips this run speaks for (a single-trip check
 * must not drop questions about other trips). Trips the server listed, answered active or confirmed deleted forget
 * their "Decide later", so a later, new problem is asked about again.
 */
export function publishOutcome(
  result: { asks: Ask[]; removed: { tripId: string; title: string | null }[]; resolved: string[] },
  scope?: ReadonlySet<string>,
) {
  for (const id of result.resolved) for (const k of [...later]) if (JSON.parse(k)[0] === id) later.delete(k);
  const inScope = (id: string) => !scope || scope.has(id);
  const visible = result.asks.filter((a) => !later.has(laterKey(a.tripId, a.serverKey)));
  const before = new Set(state.asks.map((a) => a.tripId));
  const asks = [...state.asks.filter((a) => !inScope(a.tripId)), ...visible];
  const notices = [
    ...state.notices.filter((n) => !result.removed.some((r) => r.tripId === n.tripId)),
    ...result.removed.map((r) => ({ tripId: r.tripId, title: r.title, message: noticeText(r.title) })),
  ];
  set({ asks, notices });
  for (const r of result.removed) if (shown(r.tripId)) announce(noticeText(r.title));
  const fresh = visible.filter((a) => !before.has(a.tripId) && shown(a.tripId));
  if (fresh.length === 1) announce(`Offline copy of ${askTitle(fresh[0])} needs your decision. It has not been removed.`);
  else if (fresh.length > 1) announce(`${fresh.length} offline copies need your decision. None has been removed.`);
}

/** The question is answered (Keep or Remove) or the copy is gone: stop showing it. */
export function resolveAsk(tripId: string) {
  if (state.asks.some((a) => a.tripId === tripId)) set({ ...state, asks: state.asks.filter((a) => a.tripId !== tripId) });
}

/** "Decide later": hide for this session; nothing is deleted or stored. */
export function decideLater(ask: Pick<Ask, 'tripId' | 'serverKey'>) {
  later.add(laterKey(ask.tripId, ask.serverKey));
  resolveAsk(ask.tripId);
}

export function dismissNotice(tripId: string) {
  set({ ...state, notices: state.notices.filter((n) => n.tripId !== tripId) });
}

/** The trip was seen on the server (e.g. its live screen loaded): no question about it stands. */
export function forgetTrip(tripId: string) {
  for (const k of [...later]) if (JSON.parse(k)[0] === tripId) later.delete(k);
  resolveAsk(tripId);
}

/** Every copy is gone (remove-all, account erasure). */
export function clearAllPrompts() {
  later.clear();
  if (state.asks.length || state.notices.length) set({ asks: [], notices: [] });
}

/** Test helper. */
export function resetPrompts() {
  clearAllPrompts();
}
