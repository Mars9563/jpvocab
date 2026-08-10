import { SENTENCE } from './config.js';
import { openDb, resetTables, setMetric } from './db/db.js';
import { log, progress, stage } from './util/log.js';

/** Sentence scoring + top-N selection (§6.4). Precedence is strictly tier
 * first, then length band [10,40], then i+1-ness (minimize the max freq_position
 * of the other content words). The persisted `score` is monotonic with that
 * ordering (higher = better); `ord` (0 = best) is authoritative. */
const BASE = 5e9;
function lengthPenalty(len: number): number {
  if (len < SENTENCE.MIN_GOOD_LEN) return SENTENCE.MIN_GOOD_LEN - len;
  if (len > SENTENCE.MAX_GOOD_LEN) return len - SENTENCE.MAX_GOOD_LEN;
  return 0;
}
function cost(tier: number, len: number, i1max: number): number {
  return tier * 1e9 + lengthPenalty(len) * 1e4 + i1max;
}

export async function score(): Promise<void> {
  const end = stage('score');
  const db = openDb();

  // Per sentence, the top-2 freq_positions among its content words, so for any
  // target entry we can exclude itself in O(1): if it is the argmax, use max2.
  const smax = new Map<number, { m1v: number; m1e: number; m2v: number }>();
  {
    const prog = progress('sentence_word scanned', 500_000);
    const it = db
      .prepare(
        `SELECT sw.sentence_id AS sid, sw.entry_id AS eid, r.freq_position AS fp
         FROM sentence_word sw JOIN ranking r ON r.entry_id = sw.entry_id`,
      )
      .iterate() as IterableIterator<{ sid: number; eid: number; fp: number }>;
    for (const row of it) {
      prog.tick();
      const cur = smax.get(row.sid);
      if (!cur) smax.set(row.sid, { m1v: row.fp, m1e: row.eid, m2v: 0 });
      else if (row.fp > cur.m1v) {
        cur.m2v = cur.m1v;
        cur.m1v = row.fp;
        cur.m1e = row.eid;
      } else if (row.fp > cur.m2v) cur.m2v = row.fp;
    }
    prog.done();
  }
  log(`   sentences with content words: ${smax.size.toLocaleString()}`);

  resetTables(db, ['note_sentence']);
  const ins = db.prepare('INSERT INTO note_sentence(entry_id, sentence_id, ord, score, i1max) VALUES (?,?,?,?,?)');

  interface Cand {
    sid: number;
    tier: number;
    len: number;
    i1max: number;
  }
  interface Sel {
    eid: number;
    sid: number;
    ord: number;
    score: number;
    i1max: number;
  }
  const selections: Sel[] = [];
  let curEntry = -1;
  let cands: Cand[] = [];
  let notesWithSentences = 0;
  const prog = progress('candidates scanned', 500_000);

  // Cannot write while the read cursor is open, so buffer top-N per entry and
  // flush all selections in one transaction after iteration completes.
  const selectEntry = (eid: number, list: Cand[]) => {
    if (list.length === 0) return;
    list.sort((a, b) => cost(a.tier, a.len, a.i1max) - cost(b.tier, b.len, b.i1max) || a.sid - b.sid);
    const top = list.slice(0, SENTENCE.MAX_PER_NOTE);
    top.forEach((c, ord) => {
      selections.push({ eid, sid: c.sid, ord, score: BASE - cost(c.tier, c.len, c.i1max), i1max: c.i1max });
    });
    notesWithSentences++;
  };

  const it = db
    .prepare(
      `SELECT ss.entry_id AS eid, ss.sentence_id AS sid, ss.source_tier AS tier, s.length AS len
       FROM sense_sentence ss JOIN sentence s ON s.sentence_id = ss.sentence_id
       ORDER BY ss.entry_id`,
    )
    .iterate() as IterableIterator<{ eid: number; sid: number; tier: number; len: number }>;
  for (const row of it) {
    prog.tick();
    if (row.eid !== curEntry) {
      if (curEntry !== -1) selectEntry(curEntry, cands);
      curEntry = row.eid;
      cands = [];
    }
    const sm = smax.get(row.sid);
    const i1max = !sm ? 0 : sm.m1e === row.eid ? sm.m2v : sm.m1v;
    cands.push({ sid: row.sid, tier: row.tier, len: row.len, i1max });
  }
  if (curEntry !== -1) selectEntry(curEntry, cands);
  prog.done();

  const writeAll = db.transaction(() => {
    for (const s of selections) ins.run(s.eid, s.sid, s.ord, s.score, s.i1max);
  });
  writeAll();
  const totalSelected = selections.length;

  setMetric(db, 'score.notes_with_sentences', notesWithSentences);
  setMetric(db, 'score.total_selected', totalSelected);
  db.close();
  log(`   notes with >=1 sentence: ${notesWithSentences.toLocaleString()} | selected sentences: ${totalSelected.toLocaleString()}`);
  end();
}
