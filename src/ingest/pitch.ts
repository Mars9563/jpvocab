import path from 'node:path';
import { CACHE_DIR, SOURCES } from '../config.js';
import { openDb, resetTables, setMetric } from '../db/db.js';
import { download } from '../util/download.js';
import { readLines } from '../util/fs.js';
import { formKey } from '../util/kana.js';
import { log, stage } from '../util/log.js';
import { recordProvenance } from '../util/provenance.js';

/** kanjium accents.txt: "<word>\t<reading>\t<accent>" e.g. １０月 じゅうがつ 4,0
 * accent is a comma-separated list of mora positions (0 = heiban). */
export async function ingestPitch(opts: { refresh?: boolean } = {}): Promise<void> {
  const end = stage('ingest:pitch');
  const refresh = opts.refresh ?? false;
  const file = await download(SOURCES.pitch.url, SOURCES.pitch.name, refresh);

  const byKey = new Map<string, string>();
  let lines = 0;
  for await (const raw of readLines(file)) {
    const line = raw.replace(/^﻿/, '');
    if (!line) continue;
    const t = line.split('\t');
    if (t.length < 3) continue;
    lines++;
    const accent = t[2]!.trim();
    if (!accent) continue;
    byKey.set(formKey(t[0]!, t[1]!), accent); // (word, reading)
  }

  const db = openDb();
  resetTables(db, ['pitch']);
  const ins = db.prepare('INSERT INTO pitch(entry_id, accent) VALUES (?,?)');
  const entries = db
    .prepare('SELECT entry_id, expression, reading FROM entry')
    .all() as { entry_id: number; expression: string; reading: string }[];
  let matched = 0;
  const tx = db.transaction(() => {
    for (const e of entries) {
      // prefer the display (expression, reading); fall back to (reading, reading)
      const acc = byKey.get(formKey(e.expression, e.reading)) ?? byKey.get(formKey(e.reading, e.reading));
      if (acc !== undefined) {
        ins.run(e.entry_id, acc);
        matched++;
      }
    }
  });
  tx();

  setMetric(db, 'pitch.lines', lines);
  setMetric(db, 'pitch.entries', matched);
  setMetric(db, 'join_fail.pitch', entries.length - matched);
  recordProvenance(db, {
    source: 'pitch',
    files: [SOURCES.pitch.name],
    downloadedAt: new Date().toISOString(),
    rows: matched,
    attribution: 'Pitch-accent data from mifunetoshiro/kanjium (accents.txt). See repo for licensing.',
  });
  db.close();
  log(`   pitch lines=${lines.toLocaleString()} matched=${matched.toLocaleString()} entries`);
  end();
}
