import { CACHE_DIR, SOURCES } from '../config.js';
import { openDb, resetTables, setMetric } from '../db/db.js';
import { download, ghLatestAsset } from '../util/download.js';
import { readLines } from '../util/fs.js';
import { formKey } from '../util/kana.js';
import { log, stage } from '../util/log.js';
import { recordProvenance } from '../util/provenance.js';

/** JmdictFurigana.txt: "<kanji>|<kana>|<furigana>" e.g. 頑張る|がんばる|0:がん;1:ば */
export async function ingestFurigana(opts: { refresh?: boolean } = {}): Promise<void> {
  const end = stage('ingest:furigana');
  const refresh = opts.refresh ?? false;
  const asset = await ghLatestAsset(SOURCES.furigana.repo, SOURCES.furigana.assetRe);
  const file = await download(asset.url, asset.name, refresh);

  // key(kanji, kana) -> furigana string
  const byKey = new Map<string, string>();
  let lines = 0;
  for await (const raw of readLines(file)) {
    const line = raw.replace(/^﻿/, '');
    if (!line) continue;
    const parts = line.split('|');
    if (parts.length < 3) continue;
    lines++;
    byKey.set(formKey(parts[0]!, parts[1]!), parts[2]!);
  }

  const db = openDb();
  resetTables(db, ['furigana']);
  const ins = db.prepare('INSERT OR REPLACE INTO furigana(entry_id, furigana_str) VALUES (?,?)');
  // Attach furigana matching each entry's chosen display (expression, reading).
  const entries = db
    .prepare('SELECT entry_id, expression, reading, is_kana_only FROM entry')
    .all() as { entry_id: number; expression: string; reading: string; is_kana_only: number }[];
  let matched = 0;
  const tx = db.transaction(() => {
    for (const e of entries) {
      const f = byKey.get(formKey(e.expression, e.reading));
      if (f !== undefined) {
        ins.run(e.entry_id, f);
        matched++;
      }
    }
  });
  tx();

  const withKanji = entries.filter((e) => !e.is_kana_only).length;
  setMetric(db, 'furigana.lines', lines);
  setMetric(db, 'furigana.entries', matched);
  setMetric(db, 'join_fail.furigana', withKanji - matched);
  recordProvenance(db, {
    source: 'furigana',
    files: [asset.name],
    version: asset.tag,
    downloadedAt: new Date().toISOString(),
    rows: matched,
    attribution: 'Furigana from Doublevil/JmdictFurigana (based on JMdict/JMnedict), CC BY-SA 4.0.',
  });
  db.close();
  log(`   furigana lines=${lines.toLocaleString()} matched=${matched.toLocaleString()} of ${withKanji.toLocaleString()} kanji entries`);
  end();
}
