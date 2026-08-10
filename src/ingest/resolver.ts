import type { DB } from '../db/db.js';
import { formKey, normTerm } from '../util/kana.js';

/** In-memory (written, reading) -> entry_id index built from the `form` table.
 * This is the single place the §3.3 join is implemented. */
export interface FormResolver {
  byKey: Map<string, number[]>; // formKey(written, reading) -> entry_ids
  byWritten: Map<string, number[]>; // normTerm(written) -> entry_ids
  entryIds: Set<number>; // every entry_id (for validating direct refs)
  /** Strict (term, reading) match only. Used by frequency/JLPT/etc. */
  matchKey(term: string, reading: string): number[];
  /** B-line/tokenizer match: prefer (headword, reading); fall back to
   * headword-only when the token carries no reading. */
  resolve(headword: string, reading: string | null): { entries: number[]; how: 'key' | 'written' | 'miss' };
}

export function loadFormResolver(db: DB): FormResolver {
  const byKey = new Map<string, number[]>();
  const byWritten = new Map<string, number[]>();
  const push = (m: Map<string, number[]>, k: string, v: number) => {
    const a = m.get(k);
    if (a) {
      if (a[a.length - 1] !== v) a.push(v);
    } else m.set(k, [v]);
  };
  const rows = db.prepare('SELECT entry_id, written, key FROM form ORDER BY key').iterate() as IterableIterator<{
    entry_id: number;
    written: string;
    key: string;
  }>;
  for (const r of rows) {
    push(byKey, r.key, r.entry_id);
    push(byWritten, normTerm(r.written), r.entry_id);
  }
  const entryIds = new Set<number>();
  for (const r of db.prepare('SELECT entry_id FROM entry').iterate() as IterableIterator<{ entry_id: number }>)
    entryIds.add(r.entry_id);

  const matchKey = (term: string, reading: string): number[] => byKey.get(formKey(term, reading)) ?? [];

  const resolve = (headword: string, reading: string | null) => {
    if (reading) {
      const e = byKey.get(formKey(headword, reading));
      if (e && e.length) return { entries: e, how: 'key' as const };
    }
    const w = byWritten.get(normTerm(headword));
    if (w && w.length) return { entries: w, how: 'written' as const };
    return { entries: [] as number[], how: 'miss' as const };
  };

  return { byKey, byWritten, entryIds, matchKey, resolve };
}
