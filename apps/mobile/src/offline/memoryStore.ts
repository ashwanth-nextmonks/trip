import type { PackageRow, PackageStore, PartName } from './types';

/** In-memory PackageStore with the same contract as the SQLite one (used by unit tests). */
export function memoryStore(): PackageStore & { parts: Map<string, string>; rows: Map<string, PackageRow> } {
  const rows = new Map<string, PackageRow>();
  const parts = new Map<string, string>();
  const rk = (t: string, p: string) => `${t}|${p}`;
  const pk = (t: string, p: string, n: string) => `${t}|${p}|${n}`;
  const dropPackage = (t: string, p: string) => {
    rows.delete(rk(t, p));
    for (const k of [...parts.keys()]) if (k.startsWith(`${t}|${p}|`)) parts.delete(k);
  };
  return {
    rows,
    parts,
    async getPackages(tripId) {
      return [...rows.values()].filter((r) => r.trip_id === tripId).map((r) => ({ ...r }));
    },
    async listAll() {
      return [...rows.values()].map((r) => ({ ...r }));
    },
    async putStaging(r) {
      if (!rows.has(rk(r.trip_id, r.package_id))) {
        rows.set(rk(r.trip_id, r.package_id), { ...r, state: 'staging', activated_at: null, last_checked_at: null });
      }
    },
    async getPart(t, p, n: PartName) {
      return parts.get(pk(t, p, n)) ?? null;
    },
    async putPart(t, p, n, payload) {
      if (rows.get(rk(t, p))?.state !== 'staging') return false;
      parts.set(pk(t, p, n), payload);
      return true;
    },
    async readActive(t) {
      const row = [...rows.values()].find((r) => r.trip_id === t && r.state === 'active');
      if (!row) return null;
      const out: Partial<Record<PartName, string>> = {};
      for (const n of ['itinerary', 'places', 'bookings'] as PartName[]) {
        const v = parts.get(pk(t, row.package_id, n));
        if (v !== undefined) out[n] = v;
      }
      return { row: { ...row }, parts: out };
    },
    async deletePackage(t, p) {
      dropPackage(t, p);
    },
    async activate(t, p, at) {
      const target = rows.get(rk(t, p));
      if (!target || target.state !== 'staging') throw new Error('activation target missing');
      for (const r of [...rows.values()]) if (r.trip_id === t && r.state === 'active') dropPackage(t, r.package_id);
      rows.set(rk(t, p), { ...target, state: 'active', activated_at: at, last_checked_at: at });
    },
    async touch(t, p, at) {
      const r = rows.get(rk(t, p));
      if (r) rows.set(rk(t, p), { ...r, last_checked_at: at });
    },
    async deleteTrip(t) {
      for (const r of [...rows.values()]) if (r.trip_id === t) dropPackage(t, r.package_id);
      for (const k of [...parts.keys()]) if (k.startsWith(`${t}|`)) parts.delete(k);
    },
    async deleteOrphans() {
      let n = 0;
      for (const k of [...parts.keys()]) {
        const [t, p] = k.split('|');
        if (!rows.has(rk(t, p))) {
          parts.delete(k);
          n += 1;
        }
      }
      return n;
    },
    async deleteAll() {
      rows.clear();
      parts.clear();
    },
  };
}
