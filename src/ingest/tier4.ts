import path from 'node:path';
import kuromoji from 'kuromoji';
import { CACHE_DIR, KUROMOJI_DICT_PATH, ROOT, SENTENCE, SOURCES } from '../config.js';
import { openDb, setMetric } from '../db/db.js';
import { findFiles, untarBz2 } from '../util/archive.js';
import { download } from '../util/download.js';
import { readLines } from '../util/fs.js';
import { kataToHira, normTerm } from '../util/kana.js';
import { log, progress, stage } from '../util/log.js';
import { recordProvenance } from '../util/provenance.js';
import { loadFormResolver } from './resolver.js';

const CONTENT_POS = new Set(['名詞', '動詞', '形容詞', '副詞']);

function buildTokenizer(): Promise<kuromoji.Tokenizer<kuromoji.IpadicFeatures>> {
  const dicPath = path.resolve(ROOT, KUROMOJI_DICT_PATH);
  return new Promise((resolve, reject) => {
    kuromoji.builder({ dicPath }).build((err, tk) => (err ? reject(err) : resolve(tk)));
  });
}

/** Tier 4 (§6.4): mine Tatoeba sentences with NO jpn_indices entry. kuromoji
 * links are entry-level only (sense_index NULL). We only add links for entries
 * that are still short of MAX_PER_NOTE sentences from tiers 1-3, so common words
 * aren't flooded with machine-linked candidates. */
export async function ingestTier4(opts: { refresh?: boolean } = {}): Promise<void> {
  const end = stage('ingest:tier4');
  const refresh = opts.refresh ?? false;

  // jpn_indices coverage set (these sentences are handled by tiers 2/3).
  const idxTar = await download(SOURCES.tatoeba.jpnIndices, 'jpn_indices.tar.bz2', refresh);
  const idxDir = path.join(CACHE_DIR, 'tatoeba');
  untarBz2(idxTar, idxDir);
  const idxCsv = findFiles(idxDir, /jpn_indices\.csv$/)[0]!;
  const covered = new Set<number>();
  for await (const line of readLines(idxCsv)) {
    const tab = line.indexOf('\t');
    if (tab > 0) covered.add(Number(line.slice(0, tab)));
  }
  log(`   jpn_indices covered sentences: ${covered.size.toLocaleString()}`);

  const db = openDb();
  const resolver = loadFormResolver(db);

  // entries already well-served by human-linked tiers -> skip for tier 4
  const satisfied = new Set<number>();
  for (const r of db
    .prepare('SELECT entry_id FROM sense_sentence WHERE source_tier < 4 GROUP BY entry_id HAVING COUNT(*) >= ?')
    .iterate(SENTENCE.MAX_PER_NOTE) as IterableIterator<{ entry_id: number }>)
    satisfied.add(r.entry_id);
  log(`   entries already satisfied (>=${SENTENCE.MAX_PER_NOTE} human links): ${satisfied.size.toLocaleString()}`);

  db.prepare('DELETE FROM sense_sentence WHERE source_tier = 4').run();
  db.prepare('DELETE FROM sentence_word WHERE via = 4').run();

  const candidates = (
    db.prepare('SELECT sentence_id, jpn_text FROM sentence').all() as { sentence_id: number; jpn_text: string }[]
  ).filter((s) => !covered.has(s.sentence_id));
  log(`   tier-4 candidate sentences (not in jpn_indices): ${candidates.length.toLocaleString()}`);

  const tokenizer = await buildTokenizer();
  log('   kuromoji tokenizer ready');

  const insWord = db.prepare('INSERT INTO sentence_word(sentence_id, entry_id, via) VALUES (?,?,4)');
  const upsLink = db.prepare(
    `INSERT INTO sense_sentence(entry_id, sense_id, sentence_id, surface_form, is_good_example, source_tier)
     VALUES (?,?,?,?,0,4)
     ON CONFLICT(entry_id, sentence_id) DO UPDATE SET
       sense_id=excluded.sense_id, surface_form=excluded.surface_form,
       is_good_example=excluded.is_good_example, source_tier=excluded.source_tier
     WHERE excluded.source_tier < sense_sentence.source_tier`,
  );

  let contentTokens = 0;
  let missTokens = 0;
  let linkedSentences = 0;
  let links = 0;
  const prog = progress('tier4 tokenized', 20_000);

  const BATCH = 3000;
  const processBatch = db.transaction((slice: { sentence_id: number; jpn_text: string }[]) => {
    for (const s of slice) {
      prog.tick();
      const matched = new Map<number, string>(); // entryId -> a surface form
      for (const tok of tokenizer.tokenize(s.jpn_text)) {
        if (!CONTENT_POS.has(tok.pos)) continue;
        const lemma = tok.basic_form;
        if (!lemma || lemma === '*') continue;
        contentTokens++;
        let ents: number[] = [];
        // non-inflected (surface==lemma) gives a usable lemma reading -> (headword,reading)
        if (tok.surface_form === lemma && tok.reading && tok.reading !== '*') {
          ents = resolver.matchKey(lemma, kataToHira(tok.reading));
        }
        if (ents.length === 0) ents = resolver.byWritten.get(normTerm(lemma)) ?? [];
        if (ents.length === 0) {
          missTokens++;
          continue;
        }
        for (const eid of ents) if (!matched.has(eid)) matched.set(eid, tok.surface_form);
      }
      if (matched.size === 0) continue;
      const underserved = [...matched.keys()].filter((eid) => !satisfied.has(eid));
      if (underserved.length === 0) continue; // no note needs this sentence
      for (const eid of matched.keys()) insWord.run(s.sentence_id, eid);
      for (const eid of underserved) {
        upsLink.run(eid, null, s.sentence_id, matched.get(eid) ?? null);
        links++;
      }
      linkedSentences++;
    }
  });
  for (let i = 0; i < candidates.length; i += BATCH) processBatch(candidates.slice(i, i + BATCH));
  prog.done();

  const missRate = contentTokens ? missTokens / contentTokens : 0;
  setMetric(db, 'tier4.candidates', candidates.length);
  setMetric(db, 'tier4.linked_sentences', linkedSentences);
  setMetric(db, 'tier4.links', links);
  setMetric(db, 'tier4.content_tokens', contentTokens);
  setMetric(db, 'tier4.miss_tokens', missTokens);
  setMetric(db, 'tier4.miss_rate', missRate);
  setMetric(db, 'join_fail.tier4', missTokens);
  recordProvenance(db, {
    source: 'tier4-kuromoji',
    files: ['kuromoji/dict (IPADIC)'],
    downloadedAt: new Date().toISOString(),
    rows: links,
    attribution: 'Tier-4 links generated by kuromoji morphological analysis (IPADIC). Machine-linked, entry-level only.',
  });
  db.close();
  log(
    `   candidates=${candidates.length.toLocaleString()} linkedSentences=${linkedSentences.toLocaleString()} ` +
      `links=${links.toLocaleString()} | lemma miss ${missTokens.toLocaleString()}/${contentTokens.toLocaleString()} = ${(missRate * 100).toFixed(1)}%`,
  );
  end();
}
