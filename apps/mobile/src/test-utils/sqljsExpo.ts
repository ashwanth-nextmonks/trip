/**
 * Test-only stand-in for `expo-sqlite` backed by a REAL SQLite engine (sql.js, SQLite compiled to WebAssembly).
 *
 * Mirrors the async API the app uses. Every call yields to the event loop first, the way each call crosses the
 * native bridge on a device, so concurrent callers interleave exactly as they can on Android. Transaction handling
 * follows expo-sqlite 16:
 * - `withTransactionAsync`: BEGIN / task / COMMIT, on error ROLLBACK, all on the SAME shared connection, so a store
 *   that misuses it fails here the way it failed on the emulator ("cannot start a transaction within a transaction").
 * - `withExclusiveTransactionAsync`: a SEPARATE connection. sql.js has one connection per database, so the other
 *   connection's view is modelled as on a device in WAL mode: while the exclusive transaction is open, shared-
 *   connection reads see the last committed snapshot and shared-connection writes fail with "database is locked"
 *   (as does a second exclusive transaction).
 */
import initSqlJs, { type Database, type SqlValue } from 'sql.js';

const hop = () => new Promise<void>((resolve) => setImmediate(resolve));
let enginePromise: ReturnType<typeof initSqlJs> | null = null;

type File = { db: Database; snapshot: Database | null };
const files = new Map<string, File>();

export type RunResult = { changes: number; lastInsertRowId: number };

export interface FakeDb {
  execAsync(sql: string): Promise<void>;
  runAsync(sql: string, ...params: SqlValue[]): Promise<RunResult>;
  getAllAsync<T>(sql: string, ...params: SqlValue[]): Promise<T[]>;
  getFirstAsync<T>(sql: string, ...params: SqlValue[]): Promise<T | null>;
  withTransactionAsync(task: () => Promise<void>): Promise<void>;
  withExclusiveTransactionAsync(task: (tx: FakeDb) => Promise<void>): Promise<void>;
}

function rejected(e: unknown, method: string): Error {
  const msg = e instanceof Error ? e.message : String(e);
  return new Error(`Call to function 'NativeDatabase.${method}' has been rejected.\n→ Caused by: ${msg}`);
}

const isRead = (sql: string) => /^\s*(SELECT|WITH)\b/i.test(sql);

function all<T>(db: Database, sql: string, params: SqlValue[]): T[] {
  const stmt = db.prepare(sql);
  try {
    stmt.bind(params);
    const rows: T[] = [];
    while (stmt.step()) rows.push(stmt.getAsObject() as T);
    return rows;
  } finally {
    stmt.free();
  }
}

/** `exclusive` is the transaction's own connection; otherwise the shared connection. */
function wrap(file: File, exclusive: boolean, SQL: Awaited<ReturnType<typeof initSqlJs>>): FakeDb {
  /** The engine this connection sees for a statement, or a lock error. */
  const target = (sql: string): Database => {
    if (exclusive || !file.snapshot) return file.db;
    if (isRead(sql)) return file.snapshot; // WAL: readers see the last committed state
    throw new Error('database is locked');
  };
  const api: FakeDb = {
    async execAsync(sql) {
      await hop();
      try {
        target(sql).exec(sql);
      } catch (e) {
        throw rejected(e, 'execAsync');
      }
    },
    async runAsync(sql, ...params) {
      await hop();
      try {
        const db = target(sql);
        db.run(sql, params);
        return { changes: db.getRowsModified(), lastInsertRowId: 0 };
      } catch (e) {
        throw rejected(e, 'runAsync');
      }
    },
    async getAllAsync<T>(sql: string, ...params: SqlValue[]): Promise<T[]> {
      await hop();
      try {
        return all<T>(target(sql), sql, params);
      } catch (e) {
        throw rejected(e, 'getAllAsync');
      }
    },
    async getFirstAsync<T>(sql: string, ...params: SqlValue[]): Promise<T | null> {
      return (await api.getAllAsync<T>(sql, ...params))[0] ?? null;
    },
    /** Verbatim behaviour of expo-sqlite 16 SQLiteDatabase.withTransactionAsync (shared connection). */
    async withTransactionAsync(task) {
      try {
        await api.execAsync('BEGIN');
        await task();
        await api.execAsync('COMMIT');
      } catch (e) {
        await api.execAsync('ROLLBACK');
        throw e;
      }
    },
    /** expo-sqlite 16 SQLiteDatabase.withExclusiveTransactionAsync, on a modelled separate connection. */
    async withExclusiveTransactionAsync(task) {
      await hop();
      if (file.snapshot) throw rejected(new Error('database is locked'), 'execAsync');
      file.snapshot = new SQL.Database(file.db.export()); // what other connections see until COMMIT
      const tx = wrap(file, true, SQL);
      let error: unknown;
      try {
        await tx.execAsync('BEGIN');
        await task(tx);
        await tx.execAsync('COMMIT');
      } catch (e) {
        await tx.execAsync('ROLLBACK').catch(() => undefined);
        error = e;
      } finally {
        file.snapshot.close();
        file.snapshot = null;
      }
      if (error) throw error;
    },
  };
  return api;
}

export async function openDatabaseAsync(name: string): Promise<FakeDb> {
  enginePromise ??= initSqlJs();
  const SQL = await enginePromise;
  if (!files.has(name)) files.set(name, { db: new SQL.Database(), snapshot: null });
  return wrap(files.get(name)!, false, SQL);
}

/** Drops every in-memory database (between tests). */
export function resetDatabases(): void {
  for (const f of files.values()) {
    f.snapshot?.close();
    f.db.close();
  }
  files.clear();
}
