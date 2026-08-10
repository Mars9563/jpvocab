/* Full pipeline: download -> ingest (all sources) -> rank -> score -> export
 * -> report. Reproducible end-to-end from a clean checkout via `npm run
 * pipeline`. Pass --refresh to re-download all cached sources. Each stage is
 * also runnable on its own (see package.json scripts) and is idempotent. */
import { ingestJmdict } from './ingest/jmdict.js';
import { ingestTatoeba } from './ingest/tatoeba.js';
import { ingestFreq } from './ingest/freq.js';
import { ingestJlpt } from './ingest/jlpt.js';
import { ingestFurigana } from './ingest/furigana.js';
import { ingestPitch } from './ingest/pitch.js';
import { ingestTier4 } from './ingest/tier4.js';
import { rank } from './rank.js';
import { score } from './score.js';
import { exportNotes } from './export.js';
import { report } from './report.js';
import { log } from './util/log.js';

async function main() {
  const flags = new Set(process.argv.slice(2).filter((a) => a.startsWith('--')));
  const refresh = flags.has('--refresh');
  const singleArray = flags.has('--single-array');
  const t0 = Date.now();

  // Order matters: jmdict builds entries/forms (needed by every join); tatoeba
  // and freq/jlpt/furigana/pitch enrich; tier4 needs tiers 1-3 to know which
  // entries are still short of sentences; rank precedes score (i+1 needs
  // freq_position); export/report last.
  await ingestJmdict({ refresh });
  await ingestTatoeba({ refresh });
  await ingestFreq({ refresh });
  await ingestJlpt({ refresh });
  await ingestFurigana({ refresh });
  await ingestPitch({ refresh });
  await ingestTier4({ refresh });
  await rank();
  await score();
  await exportNotes({ singleArray });
  await report();

  log(`\n✓ pipeline complete in ${((Date.now() - t0) / 1000 / 60).toFixed(1)} min`);
}

main().catch((e) => {
  console.error(e);
  process.exit(1);
});
