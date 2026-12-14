/**
 * Storage recommendation for old offline copies (WP-OFFLINE-GAPS slice 7). Replaces the former automatic deletion
 * 30 days after a trip: the age of a trip NEVER removes its copy or key. Instead, once a readable copy's trip ended
 * more than 30 days ago, the trip list suggests (one inline card, no notification, no modal) keeping or removing it.
 *
 * Reminder policy: "Keep" hides the suggestion for 180 days, "Decide later" for 30 days; both are bound to the
 * package they were given for, so a re-download (new package_id) starts over. Locked copies never get a suggestion:
 * it would need their dates, which are sealed. Pure: no I/O.
 */
import type { CopyView } from './package';
import type { RetentionChoice } from './types';

const DAY_MS = 86_400_000;
/** A copy is suggested for review once its trip's last day is more than this many days in the past. */
export const RECOMMEND_AFTER_TRIP_DAYS = 30;
export const KEEP_REMIND_DAYS = 180;
export const LATER_REMIND_DAYS = 30;

export type RetentionAdvice = { tripId: string; packageId: string; title: string | null; endDate: string };

/** Same boundary the former deletion used: more than 30 full days after the trip's last (UTC) calendar day. */
export function tripEndedLongAgo(endDate: string, now: Date): boolean {
  const end = Date.parse(`${endDate}T00:00:00Z`);
  return Number.isFinite(end) && now.getTime() > end + (RECOMMEND_AFTER_TRIP_DAYS + 1) * DAY_MS;
}

/** When the suggestion may be shown again after `choice`, decided at `decidedAt`. */
export function remindAfter(choice: RetentionChoice['choice'], decidedAt: Date): string {
  return new Date(decidedAt.getTime() + (choice === 'keep' ? KEEP_REMIND_DAYS : LATER_REMIND_DAYS) * DAY_MS).toISOString();
}

/**
 * Copies to suggest reviewing now, oldest trip first: readable copies only, with a known end date more than 30 days
 * past, and no standing choice for that same package whose `remind_after` is still in the future.
 */
export function retentionAdvice(views: readonly CopyView[], choices: readonly RetentionChoice[], now: Date): RetentionAdvice[] {
  const byTrip = new Map(choices.map((c) => [c.trip_id, c]));
  const out: RetentionAdvice[] = [];
  for (const v of views) {
    if (v.kind !== 'readable' || !v.endDate || !tripEndedLongAgo(v.endDate, now)) continue;
    const c = byTrip.get(v.tripId);
    const standing = c && c.package_id === v.packageId && now.getTime() < Date.parse(c.remind_after);
    if (standing) continue;
    out.push({ tripId: v.tripId, packageId: v.packageId, title: v.title, endDate: v.endDate });
  }
  return out.sort((a, b) => a.endDate.localeCompare(b.endDate) || a.tripId.localeCompare(b.tripId));
}
