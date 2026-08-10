import fs from 'node:fs';
import { REPORT_PATH } from './config.js';
import { count, getMetricNum, openDb, type DB } from './db/db.js';
import { ensureDir } from './util/fs.js';
import { stage } from './util/log.js';
import path from 'node:path';

function pct(n: number, d: number): string {
  return d === 0 ? '0.0%' : `${((100 * n) / d).toFixed(1)}%`;
}

export async function report(): Promise<void> {
  const end = stage('report');
  const db = openDb();
  const L: string[] = [];
  const p = (s = '') => L.push(s);

  const N = count(db, 'entry');
  const m = (k: string) => getMetricNum(db, k);
  const one = <T>(sql: string, ...args: any[]) => db.prepare(sql).get(...args) as T;

  p('════════════════════════════════════════════════════════════════');
  p(' jpvocab Phase 1 — run report');
  p(` generated ${new Date().toISOString()}`);
  p('════════════════════════════════════════════════════════════════');
  p();
  p('CORPUS');
  p(`  entries ............... ${N.toLocaleString()}`);
  p(`  senses ................ ${count(db, 'sense').toLocaleString()}`);
  p(`  sentences (unique) .... ${count(db, 'sentence').toLocaleString()}`);
  p(`  sentence links ........ ${count(db, 'sense_sentence').toLocaleString()}`);
  p();

  // Sentence coverage per note (from selected note_sentence).
  const withSent = one<{ c: number }>('SELECT COUNT(DISTINCT entry_id) c FROM note_sentence').c;
  const with3 = one<{ c: number }>(
    'SELECT COUNT(*) c FROM (SELECT entry_id FROM note_sentence GROUP BY entry_id HAVING COUNT(*) >= 3)',
  ).c;
  const zero = N - withSent;
  p('SENTENCE COVERAGE (per note)');
  p(`  >= 3 sentences ........ ${with3.toLocaleString()}  (${pct(with3, N)})`);
  p(`  >= 1 sentence ......... ${withSent.toLocaleString()}  (${pct(withSent, N)})`);
  p(`  0 sentences ........... ${zero.toLocaleString()}  (${pct(zero, N)})`);
  p();

  // Selected sentences by tier (the actual deck) + all links by tier.
  p('SENTENCES BY TIER  (1=curated 2=~flagged 3=B-line 4=kuromoji)');
  const selByTier = db
    .prepare(
      `SELECT ss.source_tier t, COUNT(*) c FROM note_sentence ns
       JOIN sense_sentence ss ON ss.entry_id=ns.entry_id AND ss.sentence_id=ns.sentence_id
       GROUP BY ss.source_tier ORDER BY ss.source_tier`,
    )
    .all() as { t: number; c: number }[];
  const selTotal = selByTier.reduce((a, b) => a + b.c, 0);
  for (const r of selByTier) p(`  selected tier ${r.t} ...... ${r.c.toLocaleString()}  (${pct(r.c, selTotal)} of deck)`);
  const linkByTier = db
    .prepare('SELECT source_tier t, COUNT(*) c FROM sense_sentence GROUP BY source_tier ORDER BY source_tier')
    .all() as { t: number; c: number }[];
  p(`  (all links by tier: ${linkByTier.map((r) => `${r.t}:${r.c.toLocaleString()}`).join('  ')})`);
  p();

  // Frequency coverage.
  const wb = m('rank.with_bccwj') ?? 0;
  const wj = m('rank.with_jpdb') ?? 0;
  const both = m('rank.with_both') ?? 0;
  const neither = m('rank.with_neither') ?? 0;
  p('FREQUENCY COVERAGE');
  p(`  BCCWJ rank ............ ${wb.toLocaleString()}  (${pct(wb, N)})`);
  p(`  JPDB rank ............. ${wj.toLocaleString()}  (${pct(wj, N)})`);
  p(`  both .................. ${both.toLocaleString()}  (${pct(both, N)})`);
  p(`  neither ............... ${neither.toLocaleString()}  (${pct(neither, N)})`);
  p();

  // Enrichment coverage.
  const furi = count(db, 'furigana');
  const pitch = one<{ c: number }>('SELECT COUNT(DISTINCT entry_id) c FROM pitch').c;
  const jlpt = count(db, 'jlpt');
  p('ENRICHMENT COVERAGE');
  p(`  furigana .............. ${furi.toLocaleString()}  (${pct(furi, N)})`);
  p(`  pitch accent .......... ${pitch.toLocaleString()}  (${pct(pitch, N)})`);
  p(`  JLPT tag .............. ${jlpt.toLocaleString()}  (${pct(jlpt, N)})`);
  p();

  // Data-quality counters (§4, §6.7).
  p('DATA QUALITY');
  p(`  unparseable B-line tokens ......... ${(m('tatoeba.bline_tokens_failed') ?? 0).toLocaleString()}`);
  p(`  B-line tokens, written-only match . ${(m('tatoeba.tokens_written_fallback') ?? 0).toLocaleString()}  (no reading in token)`);
  p(`  B-line tokens, #id direct ref ..... ${(m('tatoeba.tokens_id_resolved') ?? 0).toLocaleString()}`);
  p('  failed (headword,reading) joins, per source:');
  p(`      tatoeba B-line ................ ${(m('join_fail.tatoeba') ?? 0).toLocaleString()}  (of ~1.4M tokens)`);
  p(`      freq jpdb2 (unmatched keys) ... ${(m('join_fail.freq_jpdb2') ?? 0).toLocaleString()}`);
  p(`      freq bccwj (unmatched keys) ... ${(m('join_fail.freq_bccwj') ?? 0).toLocaleString()}`);
  p(`      jlpt .......................... ${(m('join_fail.jlpt') ?? 0).toLocaleString()}`);
  p(`      furigana (kanji w/o match) .... ${(m('join_fail.furigana') ?? 0).toLocaleString()}`);
  const missTok = m('tier4.miss_tokens') ?? 0;
  const contentTok = m('tier4.content_tokens') ?? 0;
  p(`  kuromoji lemma -> JMdict miss rate . ${missTok.toLocaleString()}/${contentTok.toLocaleString()} = ${pct(missTok, contentTok)}`);
  p();

  p('SENTENCE SELECTION');
  p(`  candidate links scored ............ ${count(db, 'sense_sentence').toLocaleString()}`);
  p(`  tier-4 candidate sentences ........ ${(m('tier4.candidates') ?? 0).toLocaleString()}`);
  p(`  tier-4 links added ................ ${(m('tier4.links') ?? 0).toLocaleString()}`);
  p('════════════════════════════════════════════════════════════════');

  const text = L.join('\n') + '\n';
  ensureDir(path.dirname(REPORT_PATH));
  fs.writeFileSync(REPORT_PATH, text);
  console.log('\n' + text);
  db.close();
  end();
}
