import Database from 'better-sqlite3';
import { DB_PATH, DATA_DIR } from '../config.js';
import { ensureDir } from '../util/fs.js';
import { applySchema } from './schema.js';

export type DB = Database.Database;

export function openDb(): DB {
  ensureDir(DATA_DIR);
  const db = new Database(DB_PATH);
  db.pragma('journal_mode = WAL');
  db.pragma('synchronous = NORMAL');
  db.pragma('temp_store = MEMORY');
  db.pragma('cache_size = -262144'); // ~256 MB page cache
  db.pragma('foreign_keys = OFF'); // surrogate keys, we manage integrity
  applySchema(db);
  return db;
}

/** Idempotency helper: wipe a stage's own tables before re-ingesting. */
export function resetTables(db: DB, tables: string[]): void {
  const tx = db.transaction(() => {
    for (const t of tables) db.prepare(`DELETE FROM ${t}`).run();
  });
  tx();
}

export function setMetric(db: DB, key: string, value: number | string): void {
  const isNum = typeof value === 'number';
  db.prepare(
    `INSERT INTO metric(key, value_num, value_txt, updated_at)
     VALUES (@k, @n, @t, @u)
     ON CONFLICT(key) DO UPDATE SET value_num=@n, value_txt=@t, updated_at=@u`,
  ).run({
    k: key,
    n: isNum ? (value as number) : null,
    t: isNum ? null : (value as string),
    u: new Date().toISOString(),
  });
}

export function getMetricNum(db: DB, key: string): number | null {
  const row = db.prepare('SELECT value_num FROM metric WHERE key=?').get(key) as { value_num: number } | undefined;
  return row?.value_num ?? null;
}

export function count(db: DB, table: string, where = ''): number {
  const sql = `SELECT COUNT(*) AS c FROM ${table} ${where}`;
  return (db.prepare(sql).get() as { c: number }).c;
}
