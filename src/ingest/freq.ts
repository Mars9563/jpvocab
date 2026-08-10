import path from 'node:path';
import { readFileSync } from 'node:fs';
import { CACHE_DIR, SOURCES } from '../config.js';
import { openDb, setMetric, type DB } from '../db/db.js';
import { findFiles, unzip } from '../util/archive.js';
import { download, ghContentFile } from '../util/download.js';
import { formKey } from '../util/kana.js';
import { log, stage } from '../util/log.js';
import { recordProvenance } from '../util/provenance.js';
import { loadFormResolver, type FormResolver } from './resolver.js';

/** Extract (reading, rank) from a Yomitan freq "info" payload, whose shape has
 * several revisions in the wild (§6.3): a bare number, {value}, {frequency},
 * or {reading, frequency:{value}}. `term` is the bare-form reading fallback. */
function extractFreq(term: string, info: any): { reading: string; rank: number } | null {
  let reading: string | undefined = typeof info === 'object' ? info.reading : undefined;
  const f = info && typeof info === 'object' && 'frequency' in info ? info.frequency : info;
  let rank: number;
  if (typeof f === 'number') rank = f;
  else if (f && typeof f === 'object') {
    rank = typeof f.value === 'number' ? f.value : Number(f.displayValue);
  } else rank = Number(f);
  if (!Number.isFinite(rank)) return null;
  return { reading: reading ?? term, rank: Math.round(rank) };
}

/** Parse all term_meta_bank_*.json in `dir` into a formKey -> min-rank map. */
function parseFreqDir(dir: string): { byFormKey: Map<string, number>; terms: number } {
  const byFormKey = new Map<string, number>();
  let terms = 0;
  for (const file of findFiles(dir, /term_meta_bank_\d+\.json$/)) {
    const arr = JSON.parse(readFileSync(file, 'utf8')) as [string, string, any][];
    for (const [term, mode, info] of arr) {
      if (mode !== 'freq') continue;
      terms++;
      const ex = extractFreq(term, info);
      if (!ex) continue;
      const k = formKey(term, ex.reading);
      const cur = byFormKey.get(k);
      if (cur === undefined || ex.rank < cur) byFormKey.set(k, ex.rank);
    }
  }
  return { byFormKey, terms };
}

function assignToEntries(
  byFormKey: Map<string, number>,
  resolver: FormResolver,
): { entryRank: Map<number, number>; unmatchedKeys: number } {
  const entryRank = new Map<number, number>();
  let unmatchedKeys = 0;
  for (const [k, rank] of byFormKey) {
    const ents = resolver.byKey.get(k);
    if (!ents || ents.length === 0) {
      unmatchedKeys++;
      continue;
    }
    // best (min) rank across every entry form that this key matches (§ Flag 1)
    for (const eid of ents) {
      const cur = entryRank.get(eid);
      if (cur === undefined || rank < cur) entryRank.set(eid, rank);
    }
  }
  return { entryRank, unmatchedKeys };
}

async function resolveDir(re: RegExp, subdir: string, refresh: boolean): Promise<{ name: string; dir: string }> {
  const file = await ghContentFile(SOURCES.freq.repo, SOURCES.freq.dir, re);
  const zip = await download(file.url, file.name, refresh);
  const dir = path.join(CACHE_DIR, 'freq', subdir);
  unzip(zip, dir);
  return { name: file.name, dir };
}

export async function ingestFreq(opts: { refresh?: boolean } = {}): Promise<void> {
  const end = stage('ingest:freq');
  const refresh = opts.refresh ?? false;
  const db = openDb();
  const resolver = loadFormResolver(db);

  const jpdb = await resolveDir(SOURCES.freq.jpdbRe, 'jpdb', refresh);
  const bccwj = await resolveDir(SOURCES.freq.bccwjRe, 'bccwj', refresh);

  const insFreq = db.prepare('INSERT OR REPLACE INTO freq(entry_id, source, rank) VALUES (?,?,?)');
  const doOne = (source: string, dir: string, indexTitle: string) => {
    const { byFormKey, terms } = parseFreqDir(dir);
    const { entryRank, unmatchedKeys } = assignToEntries(byFormKey, resolver);
    db.prepare('DELETE FROM freq WHERE source = ?').run(source);
    const tx = db.transaction(() => {
      for (const [eid, rank] of entryRank) insFreq.run(eid, source, rank);
    });
    tx();
    setMetric(db, `freq.${source}_terms`, terms);
    setMetric(db, `freq.${source}_keys`, byFormKey.size);
    setMetric(db, `freq.${source}_entries`, entryRank.size);
    setMetric(db, `join_fail.freq_${source}`, unmatchedKeys);
    log(
      `   ${source} (${indexTitle}): ${terms.toLocaleString()} terms, ${byFormKey.size.toLocaleString()} keys, ` +
        `${entryRank.size.toLocaleString()} entries matched, ${unmatchedKeys.toLocaleString()} keys unmatched`,
    );
    return entryRank.size;
  };

  const jpdbEntries = doOne('jpdb2', jpdb.dir, readTitle(jpdb.dir));
  const bccwjEntries = doOne('bccwj', bccwj.dir, readTitle(bccwj.dir));

  recordProvenance(db, {
    source: 'freq',
    files: [jpdb.name, bccwj.name],
    version: `${readRevision(jpdb.dir)} | ${readRevision(bccwj.dir)}`,
    downloadedAt: new Date().toISOString(),
    rows: jpdbEntries + bccwjEntries,
    attribution:
      'Frequency data via Kuuuube/yomitan-dictionaries. JPDBv2 (jpdb.io; jpdb, Kuuube, Gecko). ' +
      'BCCWJ SUW+LUW frequencies (c) National Institute for Japanese Language and Linguistics; ' +
      'Yomitan dictionary by toasted-nutbread, Kuuube. The BCCWJ combined file does not tag SUW vs ' +
      'LUW rows; per (term,reading) the best (min) rank is kept.',
  });
  db.close();
  end();
}

function readIndex(dir: string): any {
  const f = findFiles(dir, /index\.json$/)[0];
  return f ? JSON.parse(readFileSync(f, 'utf8')) : {};
}
function readTitle(dir: string): string {
  return readIndex(dir).title ?? '?';
}
function readRevision(dir: string): string {
  return readIndex(dir).revision ?? '?';
}
