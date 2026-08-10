import type { DB } from '../db/db.js';
import { setMetric } from '../db/db.js';

export interface SourceProvenance {
  source: string; // logical name, e.g. 'jmdict'
  files: string[]; // asset/file names used
  version?: string; // release tag / revision
  dictDate?: string; // upstream dictionary date if any
  downloadedAt: string; // ISO timestamp of this run's fetch/use
  rows?: number; // rows ingested from this source
  attribution: string; // license + credit string (a license condition)
  [k: string]: unknown;
}

/** Persist a source's provenance so export/manifest can assemble it later. */
export function recordProvenance(db: DB, p: SourceProvenance): void {
  setMetric(db, `prov:${p.source}`, JSON.stringify(p));
}

export function readAllProvenance(db: DB): SourceProvenance[] {
  const rows = db
    .prepare(`SELECT value_txt FROM metric WHERE key LIKE 'prov:%' ORDER BY key`)
    .all() as { value_txt: string }[];
  return rows.map((r) => JSON.parse(r.value_txt) as SourceProvenance);
}
