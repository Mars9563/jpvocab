import path from 'node:path';
import { readFileSync } from 'node:fs';
import { CACHE_DIR, SOURCES } from '../config.js';
import { openDb, resetTables, setMetric } from '../db/db.js';
import { findFiles, unzip } from '../util/archive.js';
import { download, ghLatestAsset } from '../util/download.js';
import { formKey } from '../util/kana.js';
import { log, stage } from '../util/log.js';
import { recordProvenance } from '../util/provenance.js';
import { loadFormResolver } from './resolver.js';

export async function ingestJlpt(opts: { refresh?: boolean } = {}): Promise<void> {
  const end = stage('ingest:jlpt');
  const refresh = opts.refresh ?? false;
  const asset = await ghLatestAsset(SOURCES.jlpt.repo, SOURCES.jlpt.assetRe);
  const zip = await download(asset.url, asset.name, refresh);
  const dir = path.join(CACHE_DIR, 'jlpt');
  unzip(zip, dir);

  const db = openDb();
  const resolver = loadFormResolver(db);

  // key -> easiest level (higher N = easier, learned earlier)
  const byKey = new Map<string, number>();
  let terms = 0;
  for (const file of findFiles(dir, /term_meta_bank_\d+\.json$/)) {
    for (const [term, mode, info] of JSON.parse(readFileSync(file, 'utf8')) as [string, string, any][]) {
      if (mode !== 'freq') continue;
      const dv: string | undefined = info?.frequency?.displayValue;
      const level = dv ? Number(dv.replace(/^N/i, '')) : NaN;
      if (!(level >= 1 && level <= 5)) continue;
      terms++;
      const k = formKey(term, info.reading ?? term);
      const cur = byKey.get(k);
      if (cur === undefined || level > cur) byKey.set(k, level);
    }
  }

  const entryLevel = new Map<number, number>();
  let unmatched = 0;
  for (const [k, level] of byKey) {
    const ents = resolver.byKey.get(k);
    if (!ents || ents.length === 0) {
      unmatched++;
      continue;
    }
    for (const eid of ents) {
      const cur = entryLevel.get(eid);
      if (cur === undefined || level > cur) entryLevel.set(eid, level);
    }
  }

  resetTables(db, ['jlpt']);
  const ins = db.prepare('INSERT OR REPLACE INTO jlpt(entry_id, level) VALUES (?,?)');
  const tx = db.transaction(() => {
    for (const [eid, level] of entryLevel) ins.run(eid, level);
  });
  tx();

  setMetric(db, 'jlpt.terms', terms);
  setMetric(db, 'jlpt.entries', entryLevel.size);
  setMetric(db, 'join_fail.jlpt', unmatched);
  recordProvenance(db, {
    source: 'jlpt',
    files: [asset.name],
    version: asset.tag,
    downloadedAt: new Date().toISOString(),
    rows: entryLevel.size,
    attribution:
      "JLPT vocabulary tags from stephenmk/yomitan-jlpt-vocab (Jonathan Waller's unofficial lists). " +
      '(c) Stephen Kraus, CC BY-SA 4.0.',
  });
  db.close();
  log(`   jlpt terms=${terms.toLocaleString()} entries=${entryLevel.size.toLocaleString()} unmatched=${unmatched.toLocaleString()}`);
  end();
}
