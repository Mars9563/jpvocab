import type Database from 'better-sqlite3';

/* Internal store (§4). One row per JMdict entry in `entry`; enrichment tables
 * hang off entry_id so any single source can be re-ingested independently. */
export const SCHEMA = `
CREATE TABLE IF NOT EXISTS entry (
  entry_id     INTEGER PRIMARY KEY,          -- = Number(jmdict_id), stable across re-ingests
  jmdict_id    TEXT UNIQUE NOT NULL,         -- JMdict "id" string
  expression   TEXT NOT NULL,                -- chosen display headword (§6.2)
  reading      TEXT NOT NULL,                -- chosen display reading
  is_kana_only INTEGER NOT NULL,
  is_common    INTEGER NOT NULL,
  kanji_json   TEXT NOT NULL,                -- full kanji[] array
  kana_json    TEXT NOT NULL,                -- full kana[] array
  tags_raw_json TEXT NOT NULL                -- every raw tag code on the entry
);

CREATE TABLE IF NOT EXISTS sense (
  sense_id        INTEGER PRIMARY KEY,
  entry_id        INTEGER NOT NULL,
  sense_index     INTEGER NOT NULL,          -- 1-based, matches jpn_indices [sense]
  pos_json        TEXT NOT NULL,
  misc_json       TEXT NOT NULL,
  field_json      TEXT NOT NULL,
  dialect_json    TEXT NOT NULL,
  info_json       TEXT NOT NULL,
  gloss_json      TEXT NOT NULL,
  applies_kanji_json TEXT NOT NULL,
  applies_kana_json  TEXT NOT NULL,
  xref_json       TEXT NOT NULL,
  antonym_json    TEXT NOT NULL,
  UNIQUE(entry_id, sense_index)
);

-- Human labels for every tag code (JMdict top-level "tags" dict, §2.1).
CREATE TABLE IF NOT EXISTS tag (
  code  TEXT PRIMARY KEY,
  label TEXT NOT NULL
);

-- The universal (headword, reading) join key (§3.3). One row per written
-- surface an entry exposes for joining: each kanji form paired with each
-- applicable kana; plus a kana-written row (written==reading) for kana-only
-- entries, usually-kana ("uk") entries, and standalone kana forms — so
-- frequency lists that key such words by their kana still join.
CREATE TABLE IF NOT EXISTS form (
  entry_id INTEGER NOT NULL,
  written  TEXT NOT NULL,   -- the surface used for joining (kanji, or kana)
  reading  TEXT NOT NULL,   -- the kana reading
  key      TEXT NOT NULL    -- normTerm(written) + ' ' + normReading(reading)
);

CREATE TABLE IF NOT EXISTS sentence (
  sentence_id    INTEGER PRIMARY KEY,
  tatoeba_jpn_id INTEGER UNIQUE NOT NULL,
  jpn_text       TEXT NOT NULL,
  eng_text       TEXT NOT NULL,
  length         INTEGER NOT NULL
);

-- Content words present in a sentence (resolved to entry_id) for i+1 scoring.
-- via: 1 = from jpn_indices B-line (tatoeba stage), 4 = from kuromoji (tier4).
-- Disjoint sentence sets, so each stage deletes only its own via value.
CREATE TABLE IF NOT EXISTS sentence_word (
  sentence_id INTEGER NOT NULL,
  entry_id    INTEGER NOT NULL,
  via         INTEGER NOT NULL
);

-- entry<->sentence links. sense_id NULL when the tier can't disambiguate sense.
CREATE TABLE IF NOT EXISTS sense_sentence (
  entry_id        INTEGER NOT NULL,
  sense_id        INTEGER,
  sentence_id     INTEGER NOT NULL,
  surface_form    TEXT,
  is_good_example INTEGER NOT NULL,
  source_tier     INTEGER NOT NULL,          -- 1..4
  PRIMARY KEY (entry_id, sentence_id)        -- dedup per entry across tiers
);

CREATE TABLE IF NOT EXISTS freq (
  entry_id INTEGER NOT NULL,
  source   TEXT NOT NULL,                     -- 'jpdb2' | 'bccwj'
  rank     INTEGER NOT NULL,                  -- best (min) rank over the entry's forms
  PRIMARY KEY (entry_id, source)
);

CREATE TABLE IF NOT EXISTS ranking (
  entry_id       INTEGER PRIMARY KEY,
  rank_bccwj     INTEGER,
  rank_jpdb      INTEGER,
  rank_composite REAL NOT NULL,
  freq_position  INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS jlpt (
  entry_id INTEGER PRIMARY KEY,
  level    INTEGER NOT NULL                   -- 5..1
);

CREATE TABLE IF NOT EXISTS furigana (
  entry_id     INTEGER PRIMARY KEY,
  furigana_str TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS pitch (
  entry_id INTEGER NOT NULL,
  accent   TEXT NOT NULL
);

-- Selected best-N sentences per entry (score stage). ord 0 = best.
CREATE TABLE IF NOT EXISTS note_sentence (
  entry_id    INTEGER NOT NULL,
  sentence_id INTEGER NOT NULL,
  ord         INTEGER NOT NULL,   -- 0-based rank within the note
  score       REAL NOT NULL,      -- higher = better
  i1max       INTEGER NOT NULL,   -- max freq_position of the other content words
  PRIMARY KEY (entry_id, ord)
);

-- Metrics accumulated by stages, read by the run report.
CREATE TABLE IF NOT EXISTS metric (
  key        TEXT PRIMARY KEY,
  value_num  REAL,
  value_txt  TEXT,
  updated_at TEXT NOT NULL
);
`;

export const INDEXES = `
CREATE INDEX IF NOT EXISTS idx_sense_entry     ON sense(entry_id);
CREATE INDEX IF NOT EXISTS idx_form_key        ON form(key);
CREATE INDEX IF NOT EXISTS idx_form_entry      ON form(entry_id);
CREATE INDEX IF NOT EXISTS idx_sw_sentence     ON sentence_word(sentence_id);
CREATE INDEX IF NOT EXISTS idx_sw_entry        ON sentence_word(entry_id);
CREATE INDEX IF NOT EXISTS idx_ss_entry        ON sense_sentence(entry_id);
CREATE INDEX IF NOT EXISTS idx_ss_sentence     ON sense_sentence(sentence_id);
CREATE INDEX IF NOT EXISTS idx_ns_entry        ON note_sentence(entry_id);
`;

export function applySchema(db: Database.Database): void {
  db.exec(SCHEMA);
  db.exec(INDEXES);
}
