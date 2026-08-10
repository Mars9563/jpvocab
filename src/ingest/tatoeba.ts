import path from 'node:path';
import { CACHE_DIR, SOURCES } from '../config.js';
import { openDb, setMetric, type DB } from '../db/db.js';
import { bunzip2, findFiles, untarBz2 } from '../util/archive.js';
import { download } from '../util/download.js';
import { readLines } from '../util/fs.js';
import { log, progress, stage } from '../util/log.js';
import { recordProvenance } from '../util/provenance.js';
import { parseBline } from './bline.js';
import { loadFormResolver } from './resolver.js';
import { senseIdOf } from './jmdict.js';

/** Split "id\tlang\ttext" keeping tabs inside text intact. */
function idAndText(line: string): { id: number; text: string } | null {
  const a = line.indexOf('\t');
  if (a < 0) return null;
  const b = line.indexOf('\t', a + 1);
  if (b < 0) return null;
  const id = Number(line.slice(0, a));
  if (!Number.isSafeInteger(id)) return null;
  return { id, text: line.slice(b + 1) };
}

export async function ingestTatoeba(opts: { refresh?: boolean } = {}): Promise<void> {
  const end = stage('ingest:tatoeba');
  const refresh = opts.refresh ?? false;

  const idxTar = await download(SOURCES.tatoeba.jpnIndices, 'jpn_indices.tar.bz2', refresh);
  const jpnBz = await download(SOURCES.tatoeba.jpnSentences, 'jpn_sentences.tsv.bz2', refresh);
  const engBz = await download(SOURCES.tatoeba.engSentences, 'eng_sentences.tsv.bz2', refresh);
  const linkBz = await download(SOURCES.tatoeba.jpnEngLinks, 'jpn-eng_links.tsv.bz2', refresh);

  const idxDir = path.join(CACHE_DIR, 'tatoeba');
  untarBz2(idxTar, idxDir);
  const idxCsv = findFiles(idxDir, /jpn_indices\.csv$/)[0];
  if (!idxCsv) throw new Error('jpn_indices.csv not found after extraction');
  const jpnTsv = bunzip2(jpnBz, 'jpn_sentences.tsv');
  const engTsv = bunzip2(engBz, 'eng_sentences.tsv');
  const linkTsv = bunzip2(linkBz, 'jpn-eng_links.tsv');

  const db = openDb();

  // 1) jp -> eng translation id (first link wins).
  const jpnToEng = new Map<number, number>();
  for await (const line of readLines(linkTsv)) {
    const t = line.split('\t');
    if (t.length < 2) continue;
    const jp = Number(t[0]);
    const en = Number(t[1]);
    if (Number.isSafeInteger(jp) && Number.isSafeInteger(en) && !jpnToEng.has(jp)) jpnToEng.set(jp, en);
  }
  log(`   jp->eng links: ${jpnToEng.size.toLocaleString()}`);

  // 2) jpn_indices: B-lines + prefer the curated Tanaka eng pairing.
  const bLines = new Map<number, string>();
  for await (const line of readLines(idxCsv)) {
    const t = line.split('\t');
    if (t.length < 3) continue;
    const jp = Number(t[0]);
    const en = Number(t[1]);
    if (!Number.isSafeInteger(jp)) continue;
    bLines.set(jp, t[2]!);
    if (Number.isSafeInteger(en) && en > 0) jpnToEng.set(jp, en); // curated pairing overrides
  }
  log(`   jpn_indices sentences: ${bLines.size.toLocaleString()}`);

  // 3) which eng texts we actually need.
  const neededEng = new Set<number>(jpnToEng.values());

  // 4) stream eng_sentences, keep only needed texts.
  const engText = new Map<number, string>();
  {
    const prog = progress('eng scanned', 500_000);
    for await (const line of readLines(engTsv)) {
      prog.tick();
      const p = idAndText(line);
      if (p && neededEng.has(p.id)) engText.set(p.id, p.text);
    }
    prog.done();
  }
  log(`   eng texts loaded: ${engText.size.toLocaleString()}`);

  // 5) stream jpn_sentences, insert eligible (jp has an eng translation) rows.
  const insSentence = db.prepare(
    `INSERT OR IGNORE INTO sentence(sentence_id, tatoeba_jpn_id, jpn_text, eng_text, length) VALUES (?,?,?,?,?)`,
  );
  const flushSentences = db.transaction((rows: { id: number; jpn: string; eng: string }[]) => {
    for (const r of rows) insSentence.run(r.id, r.id, r.jpn, r.eng, [...r.jpn].length);
  });
  let eligible = 0;
  {
    const buf: { id: number; jpn: string; eng: string }[] = [];
    const prog = progress('jpn scanned', 100_000);
    for await (const line of readLines(jpnTsv)) {
      prog.tick();
      const p = idAndText(line);
      if (!p) continue;
      const en = jpnToEng.get(p.id);
      if (en === undefined) continue;
      const eng = engText.get(en);
      if (eng === undefined) continue; // no real translation text -> ineligible
      buf.push({ id: p.id, jpn: p.text, eng });
      eligible++;
      if (buf.length >= 5000) flushSentences(buf.splice(0, buf.length));
    }
    if (buf.length) flushSentences(buf.splice(0, buf.length));
    prog.done();
  }
  log(`   eligible jp sentences (with eng): ${eligible.toLocaleString()}`);

  // Authoritative eligible set = everything now in `sentence` (incl. tier-1).
  const haveSentence = new Set<number>();
  for (const r of db.prepare('SELECT sentence_id FROM sentence').iterate() as IterableIterator<{ sentence_id: number }>)
    haveSentence.add(r.sentence_id);
  const senseIds = new Set<number>();
  for (const r of db.prepare('SELECT sense_id FROM sense').iterate() as IterableIterator<{ sense_id: number }>)
    senseIds.add(r.sense_id);

  // 6) B-line -> tier 2/3 links + sentence_word (via=1) for i+1 scoring.
  db.prepare('DELETE FROM sense_sentence WHERE source_tier IN (2,3)').run();
  db.prepare('DELETE FROM sentence_word WHERE via = 1').run();
  const resolver = loadFormResolver(db);
  const insWord = db.prepare('INSERT INTO sentence_word(sentence_id, entry_id, via) VALUES (?,?,1)');
  const upsLink = db.prepare(
    `INSERT INTO sense_sentence(entry_id, sense_id, sentence_id, surface_form, is_good_example, source_tier)
     VALUES (?,?,?,?,?,?)
     ON CONFLICT(entry_id, sentence_id) DO UPDATE SET
       sense_id=excluded.sense_id, surface_form=excluded.surface_form,
       is_good_example=excluded.is_good_example, source_tier=excluded.source_tier
     WHERE excluded.source_tier < sense_sentence.source_tier`,
  );

  let failedTokens = 0;
  let unresolved = 0;
  let writtenFallback = 0;
  let idResolved = 0;
  let goodTokens = 0;
  const prog = progress('bline sentences', 25_000);

  const entries = [...bLines.entries()].filter(([jp]) => haveSentence.has(jp));
  const BATCH = 3000;
  const processBatch = db.transaction((slice: [number, string][]) => {
    for (const [jpnId, bline] of slice) {
      const { tokens, failed } = parseBline(bline);
      failedTokens += failed;
      const seenEntries = new Set<number>();
      for (const tok of tokens) {
        // A "(#ent_seq)" token references a JMdict entry directly and exactly.
        let ents: number[];
        let unambiguous: boolean;
        if (tok.entryRef !== null && resolver.entryIds.has(tok.entryRef)) {
          ents = [tok.entryRef];
          unambiguous = true;
          idResolved++;
        } else {
          const rr = resolver.resolve(tok.headword, tok.reading);
          if (rr.how === 'miss') {
            unresolved++;
            continue;
          }
          if (rr.how === 'written') writtenFallback++;
          ents = rr.entries;
          unambiguous = rr.entries.length === 1;
        }
        if (tok.good) goodTokens++;
        const tier = tok.good ? 2 : 3;
        for (const eid of ents) {
          if (!seenEntries.has(eid)) {
            insWord.run(jpnId, eid);
            seenEntries.add(eid);
          }
          // trust the sense number only when the entry is unambiguously identified
          let senseId: number | null = null;
          if (tok.sense && unambiguous) {
            const cand = senseIdOf(eid, tok.sense);
            if (senseIds.has(cand)) senseId = cand;
          }
          upsLink.run(eid, senseId, jpnId, tok.surface, tok.good ? 1 : 0, tier);
        }
      }
      prog.tick();
    }
  });
  for (let i = 0; i < entries.length; i += BATCH) processBatch(entries.slice(i, i + BATCH));
  prog.done();

  const tierCounts = db
    .prepare('SELECT source_tier, COUNT(*) c FROM sense_sentence GROUP BY source_tier')
    .all() as { source_tier: number; c: number }[];
  const sentenceTotal = db.prepare('SELECT COUNT(*) c FROM sentence').get() as { c: number };

  setMetric(db, 'tatoeba.sentences', sentenceTotal.c);
  setMetric(db, 'tatoeba.eligible_jp', eligible);
  setMetric(db, 'tatoeba.bline_tokens_failed', failedTokens);
  setMetric(db, 'tatoeba.tokens_unresolved', unresolved);
  setMetric(db, 'tatoeba.tokens_written_fallback', writtenFallback);
  setMetric(db, 'tatoeba.tokens_id_resolved', idResolved);
  setMetric(db, 'tatoeba.good_tokens', goodTokens);
  setMetric(db, 'join_fail.tatoeba', unresolved);
  recordProvenance(db, {
    source: 'tatoeba',
    files: ['jpn_indices.csv', 'jpn_sentences.tsv', 'eng_sentences.tsv', 'jpn-eng_links.tsv'],
    downloadedAt: new Date().toISOString(),
    rows: sentenceTotal.c,
    attribution:
      'Example sentences from the Tatoeba Project (https://tatoeba.org). Licensed under CC BY 2.0 FR. ' +
      'jpn_indices derived from the Tanaka Corpus.',
  });
  db.close();
  log(
    `   sentences=${sentenceTotal.c.toLocaleString()} | tiers ${tierCounts
      .map((t) => `${t.source_tier}:${t.c.toLocaleString()}`)
      .join(' ')} | idRef=${idResolved} writtenFallback=${writtenFallback} unresolved=${unresolved} failedTok=${failedTokens}`,
  );
  end();
}
