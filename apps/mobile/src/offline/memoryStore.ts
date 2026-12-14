import type { KeepDecision, PackageRow, PackageStore, PartName, RetentionChoice } from './types';

/** In-memory PackageStore with the same contract as the SQLite one (used by unit tests). */
export function memoryStore(): PackageStore & {
  parts: Map<string, string>;
  rows: Map<string, PackageRow>;
  decisions: Map<string, KeepDecision>;
  retention: Map<string, RetentionChoice>;
} {
  const rows = new Map<string, PackageRow>();
  const parts = new Map<string, string>();
  const decisions = new Map<string, KeepDecision>();
  const retention = new Map<string, RetentionChoice>();
  const rk = (t: string, p: string) => `${t}|${p}`;
  const pk = (t: string, p: string, n: string) => `${t}|${p}|${n}`;
  const dk = (t: string, s: string) => JSON.stringify([t, s]);
  const dropPackage = (t: string, p: string) => {
    rows.delete(rk(t, p));
    for (const k of [...parts.keys()]) if (k.startsWith(`${t}|${p}|`)) parts.delete(k);
  };
  const dropDecisions = (t: string, s?: string) => {
    for (const [k, d] of [...decisions.entries()]) if (d.trip_id === t && (s === undefined || d.server_key === s)) decisions.delete(k);
  };
  return {
    rows,
    parts,
    decisions,
    retention,
    async getPackages(tripId) {
      return [...rows.values()].filter((r) => r.trip_id === tripId).map((r) => ({ ...r }));
    },
    async listAll() {
      return [...rows.values()].map((r) => ({ ...r }));
    },
    async putStaging(r) {
      if (!rows.has(rk(r.trip_id, r.package_id))) {
        rows.set(rk(r.trip_id, r.package_id), {
          ...r,
          state: 'staging',
          activated_at: null,
          last_checked_at: null,
          api_base_url: r.api_base_url ?? null,
          owner_id: r.owner_id ?? null,
          server_instance_id: r.server_instance_id ?? null,
        });
      }
    },
    async sizeBytes(t) {
      let n = 0;
      for (const r of rows.values()) if (r.trip_id === t) n += r.manifest_sealed.length;
      for (const [k, v] of parts) if (k.startsWith(`${t}|`)) n += v.length;
      return n;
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
    async activate(t, p, at, identity) {
      const target = rows.get(rk(t, p));
      if (!target || target.state !== 'staging') throw new Error('activation target missing');
      for (const r of [...rows.values()]) if (r.trip_id === t && r.state === 'active') dropPackage(t, r.package_id);
      rows.set(rk(t, p), {
        ...target,
        state: 'active',
        activated_at: at,
        last_checked_at: at,
        api_base_url: identity.api_base_url,
        owner_id: identity.owner_id,
        server_instance_id: identity.server_instance_id,
      });
    },
    async touch(t, p, at) {
      const r = rows.get(rk(t, p));
      if (r) rows.set(rk(t, p), { ...r, last_checked_at: at });
    },
    async backfillInstance(t, p, instanceId, apiBaseUrl, ownerId) {
      const r = rows.get(rk(t, p));
      if (r && r.server_instance_id === null && r.api_base_url === apiBaseUrl && r.owner_id === ownerId) {
        rows.set(rk(t, p), { ...r, server_instance_id: instanceId });
      }
    },
    async bindLegacyIdentity(t, p, id) {
      const r = rows.get(rk(t, p));
      if (!r || r.state !== 'active') return false;
      const fields = ['api_base_url', 'owner_id', 'server_instance_id'] as const;
      if (!fields.some((f) => r[f] === null)) return false;
      if (!fields.every((f) => r[f] === null || r[f] === id[f])) return false;
      rows.set(rk(t, p), { ...r, api_base_url: id.api_base_url, owner_id: id.owner_id, server_instance_id: id.server_instance_id });
      return true;
    },
    async deleteTrip(t) {
      for (const r of [...rows.values()]) if (r.trip_id === t) dropPackage(t, r.package_id);
      for (const k of [...parts.keys()]) if (k.startsWith(`${t}|`)) parts.delete(k);
      dropDecisions(t);
      retention.delete(t);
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
      decisions.clear();
      retention.clear();
    },
    async getRetentionChoices() {
      return [...retention.values()].map((c) => ({ ...c }));
    },
    async putRetentionChoice(c) {
      if (rows.get(rk(c.trip_id, c.package_id))?.state === 'active') retention.set(c.trip_id, { ...c });
    },
    async deleteRetentionChoice(t) {
      retention.delete(t);
    },
    async getDecisions() {
      return [...decisions.values()].map((d) => ({ ...d }));
    },
    async putDecision(d) {
      if ([...rows.values()].some((r) => r.trip_id === d.trip_id)) decisions.set(dk(d.trip_id, d.server_key), { ...d });
    },
    async deleteDecision(t, s) {
      dropDecisions(t, s);
    },
  };
}
