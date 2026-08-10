import path from 'node:path';

// Run from project root (npm sets cwd there). Everything is anchored here.
export const ROOT = process.cwd();
export const DATA_DIR = path.join(ROOT, 'data');
export const CACHE_DIR = path.join(DATA_DIR, 'cache'); // raw downloads + extracted files
export const DB_PATH = path.join(DATA_DIR, 'jpvocab.db');
export const OUT_DIR = path.join(ROOT, 'out');
export const NOTES_PATH = path.join(OUT_DIR, 'notes.jsonl');
export const MANIFEST_PATH = path.join(OUT_DIR, 'manifest.json');
export const REPORT_PATH = path.join(OUT_DIR, 'report.txt');

// --- Source definitions -----------------------------------------------------
// GitHub asset filenames are resolved at runtime via the API and matched by
// regex, so dated releases (e.g. JPDB_v2.2_Frequency_2024-10-13.zip) don't
// require a version bump here.
export const SOURCES = {
  jmdict: {
    repo: 'scriptin/jmdict-simplified',
    // examples variant = strict superset of jmdict-eng, carries Tatoeba examples.
    assetRe: /^jmdict-examples-eng-.*\.json\.zip$/,
  },
  tatoeba: {
    jpnIndices: 'https://downloads.tatoeba.org/exports/jpn_indices.tar.bz2',
    jpnSentences: 'https://downloads.tatoeba.org/exports/per_language/jpn/jpn_sentences.tsv.bz2',
    engSentences: 'https://downloads.tatoeba.org/exports/per_language/eng/eng_sentences.tsv.bz2',
    jpnEngLinks: 'https://downloads.tatoeba.org/exports/per_language/jpn/jpn-eng_links.tsv.bz2',
  },
  freq: {
    repo: 'Kuuuube/yomitan-dictionaries',
    dir: 'dictionaries',
    // Sorting-oriented JPDB v2.x: plain "_Frequency_<date>" — the "_Kana_"
    // variants fold kana-reading frequency into the sort value; exclude them.
    jpdbRe: /^JPDB_v[\d.]+_Frequency_\d{4}-\d{2}-\d{2}\.zip$/,
    bccwjRe: /^BCCWJ_SUW_LUW_combined\.zip$/,
  },
  jlpt: {
    repo: 'stephenmk/yomitan-jlpt-vocab',
    assetRe: /^jlpt\.zip$/,
  },
  furigana: {
    repo: 'Doublevil/JmdictFurigana',
    assetRe: /^JmdictFurigana\.txt$/,
  },
  pitch: {
    url: 'https://raw.githubusercontent.com/mifunetoshiro/kanjium/master/data/source_files/raw/accents.txt',
    name: 'kanjium_accents.txt',
  },
} as const;

// --- Tunables ----------------------------------------------------------------
// Composite frequency weights. w_b == w_j == 0.5 => plain geometric mean.
// Shift the balance toward written (BCCWJ) or immersion (JPDB) register here
// and re-run `rank` + `export`; no logic change required.
export const W_BCCWJ = 0.5;
export const W_JPDB = 0.5;

export const SENTENCE = {
  MIN_GOOD_LEN: 10, // chars; sentences shorter get a length penalty
  MAX_GOOD_LEN: 40, // chars; sentences longer get a length penalty
  MAX_PER_NOTE: 5, // store up to N best sentences per note
  DESIRED_PER_NOTE: 3, // report target
} as const;

// kuromoji ships its dictionary inside the package; resolved at load time.
export const KUROMOJI_DICT_PATH = 'node_modules/kuromoji/dict';
