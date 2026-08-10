/* Stage dispatcher. Each stage is a separate npm script and independently
 * re-runnable. Modules are imported lazily so a not-yet-built stage doesn't
 * break the others. Flags: --refresh (re-download), --single-array (export). */

const args = process.argv.slice(2);
const cmd = args[0];
const flags = new Set(args.slice(1).filter((a) => a.startsWith('--')));
const refresh = flags.has('--refresh');

async function main() {
  switch (cmd) {
    case 'ingest:jmdict':
      return (await import('./ingest/jmdict.js')).ingestJmdict({ refresh });
    case 'ingest:tatoeba':
      return (await import('./ingest/tatoeba.js')).ingestTatoeba({ refresh });
    case 'ingest:freq':
      return (await import('./ingest/freq.js')).ingestFreq({ refresh });
    case 'ingest:jlpt':
      return (await import('./ingest/jlpt.js')).ingestJlpt({ refresh });
    case 'ingest:furigana':
      return (await import('./ingest/furigana.js')).ingestFurigana({ refresh });
    case 'ingest:pitch':
      return (await import('./ingest/pitch.js')).ingestPitch({ refresh });
    case 'ingest:tier4':
      return (await import('./ingest/tier4.js')).ingestTier4({ refresh });
    case 'rank':
      return (await import('./rank.js')).rank();
    case 'score':
      return (await import('./score.js')).score();
    case 'export':
      return (await import('./export.js')).exportNotes({ singleArray: flags.has('--single-array') });
    case 'report':
      return (await import('./report.js')).report();
    default:
      console.error(
        `unknown command: ${cmd ?? '(none)'}\n` +
          `usage: tsx src/cli.ts <ingest:jmdict|ingest:tatoeba|ingest:freq|ingest:jlpt|` +
          `ingest:furigana|ingest:pitch|ingest:tier4|rank|score|export|report> [--refresh] [--single-array]`,
      );
      process.exit(1);
  }
}

main().catch((e) => {
  console.error(e);
  process.exit(1);
});
