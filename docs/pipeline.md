# Phase 1 — data pipeline

Ingests JMdict + Tatoeba + frequency/JLPT/furigana/pitch into SQLite, joins and
ranks everything, and emits **one note per JMdict entry** as JSON Lines.

`download → parse → normalize → SQLite → export`. The database is the internal
store; the JSONL is the deliverable. Sources update on different cadences, so
each ingest wipes only its own tables and can be re-run without rebuilding the
rest.

Commands are in [setup.md](setup.md#phase-1-node).

## Stable identity

Key ids are **natural and deterministic**, so re-ingesting any stage keeps
references stable:

```
entry_id    = Number(jmdict_id)
sense_id    = entry_id * 1000 + sense_index
sentence_id = tatoeba_id
```

This is what lets Phase 3 key an image to `jmdict_id` and have it survive
re-curation, re-ranking, or a JMdict update that moves the word.

## The (headword, reading) join

All enrichment joins go through one composite key
(`src/util/kana.ts:formKey`, NFKC + katakana→hiragana). The `form` table holds
every `(written, reading)` pair an entry exposes: each kanji form × applicable
kana, plus a kana-written row for kana-only, usually-kana (`uk`) and standalone
kana forms.

That last part matters: a frequency list that keys a usually-kana word (する,
こと) by its kana still joins to the kanji entry. **Nothing ever joins on
headword alone** — 生 alone is a dozen different words.

## Sentence tiers (best first)

1. JMdict-examples embedded — hand-curated, sense-linked, `~`-flagged.
2. Tatoeba `jpn_indices` B-line, `~`-flagged token.
3. Tatoeba `jpn_indices` B-line, unflagged token.
4. kuromoji-tokenised non-`jpn_indices` sentences — **entry-level only,
   `sense_index: null`** — added only for entries still short of 5 human links.

Every sentence has a real Tatoeba English translation and carries its
`tatoeba_id`. Nothing is generated, translated or synthesised.

Within the candidate pool, selection precedence is: tier, then length band
[10, 40] characters, then i+1-ness — minimising the maximum `freq_position` of
the *other* content words, so an example for a common word doesn't teach it with
three rare ones.

## Frequency spine

```
composite = sqrt(rank_bccwj ^ W_BCCWJ  ×  rank_jpdb ^ W_JPDB)
```

Weights are in `src/config.ts`, default 0.5/0.5. Per entry the best (minimum)
rank across its forms is used. Missing from one list → sentinel of maxRank+1;
missing from both → sorted last, but still emitted. `notes.jsonl` is sorted by
the resulting `freq_position`.

## Deliberate decisions

- **BCCWJ** ships as a combined SUW+LUW file with the units untagged; per
  `(term, reading)` the best rank is kept.
- **JPDB** uses the sorting-oriented variant (no kana reading folded into sort).
- Low-quality entries (arch/obs/rare/vulg/…) are **tagged, never dropped** — raw
  codes are in each note's `tags_raw` and per-sense `misc`. Dropping is a Phase 2
  decision, because "what belongs on a flashcard" is a deck question, not a data
  question. See [deck.md](deck.md#curation).
- Tier-4 uses IPADIC lemmas; nouns match on `(lemma, reading)`, inflected words
  fall back to lemma-only. The lemma→JMdict miss rate is reported.
- The pipeline downloads canonical Tatoeba exports rather than reading any local
  file, so it reproduces from a clean checkout.

## The note contract

Each line of `out/notes.jsonl` is one JMdict entry. The fields Phase 2 depends
on:

| Field | |
| --- | --- |
| `jmdict_id` | stable identity — never the array position |
| `expression`, `reading` | headword and its kana reading |
| `is_kana_only` | drives whether a Recognition card is generated |
| `furigana_html` | ruby markup from JmdictFurigana |
| `senses[]` | `pos`, `pos_labels`, `misc`, `field`, `gloss[]`, `info` |
| `pos_primary` | first POS of the first sense — drives verb/adjective badges |
| `sentences[]` | `jpn`, `eng`, `tatoeba_id`, `source_tier`, `is_good_example` |
| `pitch[]` | accent positions from Kanjium |
| `jlpt`, `is_common`, `rank_jpdb`, `rank_bccwj`, `freq_position` | |
| `tags_raw[]` | every raw JMdict code, un-filtered |

Phase 2 adds fields to its own copies and **never writes to `notes.jsonl`.**

## What Phase 2 changes afterwards

Phase 1 ranks words by blended corpus frequency and picks each word's sentences by
source tier, length and the rarity of the other words. Phase 2 deliberately
overrides both for the deck: the **order** is JLPT-weighted (`phase2/order.py`)
and the **example sentences** are re-chosen difficulty-first against that order
(`phase2/sentences.py`). `out/notes.jsonl` is never modified. See
[deck.md](deck.md#order).
