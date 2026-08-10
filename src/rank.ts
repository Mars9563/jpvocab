import { W_BCCWJ, W_JPDB } from './config.js';
import { openDb, resetTables, setMetric } from './db/db.js';
import { log, stage } from './util/log.js';

/** Composite frequency spine (§6.3). Geometric mean of the two rank lists with
 * tunable exponents; a word missing from a list gets a sentinel = maxRank+1 so
 * it's penalized but not eliminated; a word missing from both sorts last but is
 * still emitted. Order is invariant to the weights being tunable constants. */
export async function rank(): Promise<void> {
  const end = stage('rank');
  const db = openDb();

  const jpdb = new Map<number, number>();
  const bccwj = new Map<number, number>();
  for (const r of db.prepare('SELECT entry_id, source, rank FROM freq').iterate() as IterableIterator<{
    entry_id: number;
    source: string;
    rank: number;
  }>) {
    (r.source === 'jpdb2' ? jpdb : bccwj).set(r.entry_id, r.rank);
  }
  const maxOf = (m: Map<number, number>): number => {
    let mx = 1;
    for (const v of m.values()) if (v > mx) mx = v;
    return mx;
  };
  const maxJ = maxOf(jpdb);
  const maxB = maxOf(bccwj);
  const sentinelJ = maxJ + 1;
  const sentinelB = maxB + 1;
  log(`   jpdb entries=${jpdb.size.toLocaleString()} (sentinel ${sentinelJ}) | bccwj=${bccwj.size.toLocaleString()} (sentinel ${sentinelB})`);

  const entryIds = (db.prepare('SELECT entry_id FROM entry').all() as { entry_id: number }[]).map((r) => r.entry_id);

  interface Row {
    eid: number;
    rb: number | null;
    rj: number | null;
    composite: number;
  }
  const rows: Row[] = entryIds.map((eid) => {
    const rb = bccwj.get(eid) ?? null;
    const rj = jpdb.get(eid) ?? null;
    const rbv = rb ?? sentinelB;
    const rjv = rj ?? sentinelJ;
    // literal §6.3 formula: sqrt( rank_bccwj^w_b * rank_jpdb^w_j )
    const composite = Math.sqrt(Math.pow(rbv, W_BCCWJ) * Math.pow(rjv, W_JPDB));
    return { eid, rb, rj, composite };
  });

  // primary sort: composite asc; deterministic tiebreak: entry_id asc
  rows.sort((a, b) => a.composite - b.composite || a.eid - b.eid);

  resetTables(db, ['ranking']);
  const ins = db.prepare(
    'INSERT INTO ranking(entry_id, rank_bccwj, rank_jpdb, rank_composite, freq_position) VALUES (?,?,?,?,?)',
  );
  const tx = db.transaction(() => {
    rows.forEach((r, i) => ins.run(r.eid, r.rb, r.rj, r.composite, i + 1));
  });
  tx();

  let both = 0;
  let neither = 0;
  for (const r of rows) {
    if (r.rb !== null && r.rj !== null) both++;
    else if (r.rb === null && r.rj === null) neither++;
  }
  setMetric(db, 'rank.total', rows.length);
  setMetric(db, 'rank.with_bccwj', bccwj.size);
  setMetric(db, 'rank.with_jpdb', jpdb.size);
  setMetric(db, 'rank.with_both', both);
  setMetric(db, 'rank.with_neither', neither);
  db.close();
  log(`   ranked ${rows.length.toLocaleString()} entries | both=${both.toLocaleString()} neither=${neither.toLocaleString()}`);
  end();
}
