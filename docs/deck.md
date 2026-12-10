# The deck

30,000 notes, 30,000 cards (v4: one card per word), built by `phase2/gen_deck.py` from
`out/notes_with_images.jsonl`.

## Curation

Phase 1 keeps everything; the deck view is where things get dropped, using
JMdict's own tags rather than a hand-maintained blocklist
(`phase2/filters.py`):

| Filter | Drops |
| --- | --- |
| grammar | particles, auxiliaries, copula, grammar patterns (`prt`, `aux`, `cop`, `exp`) — learned in sentences, not as flashcards |
| obscure | archaic / obsolete / rare senses (`arch`, `obs`, `obsc`, `rare`) |
| offensive | vulgar / derogatory / X-rated (`vulg`, `derog`, `X`) — 貴様, 手前 |
| interjections | `int`-primary entries (はあ, おい) |
| tighten | function-word noise, homograph frequency-leaks, and **rank aliases** (below) |
| fields | niche jargon — **off by default**; frequency already deprioritises it |

**Homograph frequency-leak** is the subtle one. と (the particle) is rank 5; the
country 土 shares the reading and inherits that rank, so an unfiltered top-10,000
is full of words nobody uses. The filter is targeted rather than heuristic: a
non-common entry whose *exact* JPDB or BCCWJ rank equals that of a common entry
sharing its reading inherited it via kana collision. Legitimately uncommon words
(お互い, いつか, おかげ) have their own ranks and never match.

**Rank aliases** (v4) are the same problem seen from the other side. Frequency
lists are keyed by kana, so a rare word that shares a reading with a common one
is handed the common word's rank on *both* corpora. Real words do not tie on two
independent corpora, so a non-common entry whose exact (JPDB, BCCWJ) pair is held
by another entry is dropped (いなご, こうのとり, ン, 稲子…; 546 entries). A common
word that borrows a particle's rank (出 held で's #8 and was card #1) is kept but
sorted as rare. Also dropped: full-width numerals (３０), and duplicate spellings
(三/さん vs 三/サン) by (expression, reading, part of speech, first gloss).
The few entries no rule can see live, with reasons, in `phase2/overrides.py`.

## Order

The deck is **not** in raw frequency order. JPDB and BCCWJ lean towards anime and
novels (殺す was #425, 犬 #905, 駅 #935, 月曜日 #9052). `order.py` blends in the
JLPT level: `key = frequency position × factor`, factor N5 0.12, N4 0.30, N3 0.60,
N2 1.0, N1 1.3, untagged 1.2. The JLPT lists are unofficial and noisy, which is
why the factors are soft: a wrong tag moves a word a little, never from #200 to
#20,000. Result: 犬 #389, 駅 #402, 電車 #661, 月曜日 #1868. `Sort` and card `due`
both carry the deck position (`curated_rank`), not the corpus frequency.

## Example sentences

Phase 1's `score.ts` ranks a word's sentences by source tier, then length, and
only last by how rare the other words are — and it only sees words its own
tokenizer linked. So the lead example for 待つ could contain 貴族. `sentences.py`
re-chooses from the Phase 1 database, difficulty first: every candidate is
tokenised (MeCab) and each content word looked up **in the deck's own order**; a
word is "hard" when it sits beyond max(1200, 2 × the card's position). Fewest hard
words wins, then sense 1, then tier, then a flashcard-sized length. Names and
numbers are not counted. For the first 1,000 cards the lead sentence has no hard
word on 988 (Phase 1's choice: 481).

## Audio

See [audio.md](audio.md). Only the word's audio (`WordAudio`) is on the card and plays on the
back. `SentenceAudio` is kept in the note but not shown, so sentence clips never play; add `{{SentenceAudio}}` to the back template if you want them. A card with no file is just silent.

For **usually-kana** words (misc `uk`, e.g. ありがとう, それ) the kana becomes the
headword — the way natives actually write them — and the pointless "read the
kanji" card is dropped.

`curation.iter_curated()` is the single implementation. `curate.py` snapshots it
and `gen_deck.py` reads the snapshot back, so the two cannot drift; the
equivalence is asserted in the test suite.

## One card, one answer side

**Recognition** — the Japanese word alone on the front (tap for furigana). Kanji
words: type the reading. Kana-only words: no typing, recall the meaning.

There is deliberately **no English-prompt (Production) card** (removed 2026-12-10):
"what is the Japanese for 'what'?" has no single answer, because every English
word is contextual (何, なん, いくら, どれ…). Do not re-add one without asking.

The back:

```
                                          ┌──────────────────┐
                                          │ Ichidan          │  verb group, or
                                          │ group 2          │  adjective type
                                          └──────────────────┘
                              た
                            食べる                        headword + furigana
                             たべる                       reading
                          ┌──────────┐
                          │  image   │                   mnemonic (if any)
                          └──────────┘
                            to eat                       sense ① only

           ┌ DICTIONARY ┐  →  ┌ ます FORM ┐               verbs only
           │   食べる    │      │  食べます  │
           └────────────┘     └───────────┘

  EXAMPLE                                   [ ふりがな ]  furigana toggle
  ┌────────────────────────────────────────────────┐
  │ もっと果物を食べるべきです。                  訳 │  tap for English
  └────────────────────────────────────────────────┘

  [ DETAILS ▾ ]   pitch accent · JLPT/frequency/class badges · every sense
                  with its POS chips · other forms · the remaining examples
```

**Only sense ① leads.** JMdict orders senses by centrality, so sense ① *is* the
main meaning; the full breakdown is under Details. The line is capped at four
glosses, because a few entries list a dozen near-synonyms and that would defeat
the point of simplifying.

**Both toggles are CSS-only** — a `<details>` disclosure and a hidden checkbox —
so they behave identically on desktop, AnkiDroid and AnkiMobile, where
JavaScript in card templates is unreliable.

**Sentence furigana is hidden, not absent.** The ruby is always in the markup and
the toggle flips `visibility`, so revealing it never reflows the sentence or
makes the card jump. Default is off: reading unaided is the point, and the toggle
is right there when it isn't.

## Word-class badges

One corner slot, filled by a verb group *or* an adjective type. A note can never
be both — both badges key off `pos_primary`, which is a single part of speech —
so they can never stack.

### Verbs

| Badge | Class | ます-form rule | Example | Notes |
| --- | --- | --- | --- | --- |
| `Godan` / group 1 | 五段 | final う-row kana → い-row | 書く → 書きます | 2,118 |
| `Ichidan` / group 2 | 一段 | drop る | 食べる → 食べます | 1,060 |
| `Exception/special` / group 3 | 不規則 | する→します, ずる→じます, 来る→来ます | 論ずる → 論じます | 150 |

The label is English rather than a bare group number, because "G1" says nothing
about how the verb behaves and 五段 is unreadable to exactly the beginner who
needs it most. The Japanese term is still one tap away, in the Details panel.

**No conjugation dataset was downloaded, and none is needed.** JMdict already
states each verb's conjugation class exactly (`v5k` = godan k-row, `v1` =
ichidan, `vk` = the 来る irregular). That is strictly better than a scraped
table — same source as the rest of the deck, complete coverage, and it cannot
disagree with the POS chips shown on the same card.

The ます-stem is the one conjugation that is completely regular *within* a class,
which is why it is the one generated: a lookup on the final kana, not a guess.
The reading is conjugated alongside the spelling, which matters for 来る — 来ます
is きます, not くます — and both forms carry their own furigana.

Anything that cannot be conjugated with certainty returns no forms rather than an
invention; classical 二段/四段 verbs and the archaic ラ変 get nothing. Two details
worth knowing:

- `vs-c` ("precursor to modern する") is deliberately *not* treated as a する
  verb. 愛す and 適す carry it alongside `v5s`, but they conjugate as ordinary
  godan す verbs today: 愛します.
- A plain noun that takes する (勉強) gets **no** badge, because it is a noun.
  Only an entry JMdict itself lists verb-first does.

### Adjectives

| Badge | Class | Inflects like | Notes |
| --- | --- | --- | --- |
| `i-adj` | 形容詞 | 高い → 高くない, 高かった, 高い人 | 498 |
| `na-adj` | 形容動詞 | 静か → 静かじゃない, 静かだった, 静かな人 | 1,612 |

Driven by JMdict's `adj-i` / `adj-ix` / `adj-na` codes (`adj-ix` is the よい/いい
irregular, which inflects as an i-adjective). Everything else JMdict labels
`adj-` is deliberately **not** one of these two:

| Code | What it actually is |
| --- | --- |
| `adj-no` | a noun that takes の (最高の) — grammatically a noun |
| `adj-pn` | pre-noun adjectival (この, その) — never inflects |
| `adj-t` | 'taru' adjective — a separate, largely literary class |
| `adj-f` | noun or verb acting prenominally |

Tagging those as i/na-adjectives would teach the wrong inflection, so they get no
type at all. As with verbs, a *noun* that also works as a na-adjective (490 of the
curated 30,000) gets no badge — it is a noun.

Consistent with the badge, adjectives are conjugation-tagged but **not**
conjugated: no adjective forms are generated. The dictionary/ます pair is a verb
feature.

### Tags

Both badges are mirrored as Anki tags, so `tag:i-adj` builds a filtered deck of
exactly the words the badge marks:

```
i-adj  na-adj                       adjective type
verb::group1  verb::group2  verb::group3
class::godan  class::ichidan  class::irregular  class::adj-i  class::adj-na
pos::verb  pos::noun  pos::adjective  pos::adverb  pos::expression
jlpt::N5 … jlpt::N1     freq::00-05k … freq::30k+
common   usually-kana   no-sentences   has-image   misc::arch  misc::col  …
```

## Furigana on example sentences

Anki has no morphological analyser, so ruby is computed at build time and baked
into the note. Two separate problems:

**Word boundaries and contextual readings.** 行った is イッ (行く) or オコナッ
(行う) depending on the sentence. That is what MeCab + UniDic (`fugashi`,
`unidic-lite`) are for. Build-time only; without them the pipeline still builds,
with plain un-ruby'd sentences.

**Alignment.** A reading has to be distributed over the *right* characters:

```
引き分け / ひきわけ   →   引[ひ]き分[わ]け      not  引き分け[ひきわけ]
```

`japanese.ruby_pairs()` treats the kana in a word as anchors that must appear
literally in the reading, and gives each kanji run the slice between them.
Alignment is all-or-nothing: if an anchor doesn't match, the whole word gets the
whole reading rather than a plausible-looking lie. Verified by round-tripping —
stripping the markup from all 71,389 sentences reproduces the source exactly,
zero mismatches.

### Compound repair

MeCab reads one morpheme at a time, so a compound whose reading isn't the sum of
its parts comes out wrong:

| | MeCab | correct |
| --- | --- | --- |
| お母さん | おははさん | おかあさん |
| 外国人 | がいこくにん | がいこくじん |
| ４月 | がつ | しがつ |
| 一週間 | いちしゅうかん | いっしゅうかん |

JMdict knows every one of these, so `lexicon.py` looks the spelling up in the
Phase 1 database rather than inventing a rule. It fires **only** when MeCab's
composed reading is not a reading JMdict lists for that spelling — that single
condition is what keeps the repair from doing damage: 今日(きょう), 大人(おとな)
and 明日(あす) are all left alone, because MeCab was right.

A span never crosses a particle, verb or auxiliary. That rule exists because the
first version did: greedy matching merged 彼+の into the dictionary word 彼の
(あの) 1,771 times, and 説明+し into 解き明かし. An ambiguous spelling is skipped
rather than guessed.

Measured on the real deck: **2,899 repairs across 869 distinct compounds**, with
529 ambiguous spans left alone.

### Reading preferences

UniDic picks the formal member of a reading pair. Both are correct Japanese, but
a beginners' deck that glosses 私 as わたくし in all 6,837 sentences it appears in
is teaching the wrong default.

| Spelling | UniDic | Deck |
| --- | --- | --- |
| 私 | わたくし | わたし |
| 日本 | にっぽん | にほん |
| 明日 | あす | あした |
| 何 before を/が/も/か | なん | なに |

Each is keyed on (spelling, UniDic's answer), so it can only fire on the exact
case it was written for. The list is deliberately tiny — these are the systematic
mismatches, not a general-purpose override table.

### Headword ruby repair

Phase 1's furigana comes from JmdictFurigana and is right for 29,882 of 30,000
notes — and better than an aligner where it differs, because it knows jukujikun
(五月雨 → さみだれ). The other 118 are two narrow defects, repaired only when the
stored ruby actually contradicts the note's own `reading` field:

```
来る  →  来[ク]る          katakana ruby over a hiragana reading  (also 行く, 私, 上げる)
昭和  →  昭[しょうわ]和    the whole reading stacked on the first kanji
３０  →  no ruby at all, so the card never says さんじゅう
```

## Note fields

Anki maps fields by **position** when it updates an existing notetype, so a field
is only ever appended — inserting one would silently shift every note's data by a
column.

| # | Field | Added |
| --- | --- | --- |
| 1–12 | `Sort` `Expression` `Reading` `Furigana` `HasKanji` `MeaningPrompt` `PosHint` `MeaningHTML` `MetaHTML` `AltFormsHTML` `PitchHTML` `SentencesHTML` | v1 |
| 13 | `ImageHTML` | images |
| 14–17 | `PrimaryMeaning` `SentenceMainHTML` `VerbBadge` `VerbFormsHTML` | v2 |
| 18 | `AdjBadge` | v3 |
| 19–20 | `WordAudio` `SentenceAudio` | v4 |

v1–v3 kept notetype id `1980418701` so importing a newer deck updated the
existing one in place. **v4 deliberately breaks that**: the notetype is
`jpvocab v4` (id `1980418706`) because Anki cannot remove the Production template
from a notetype that has cards, and the order, notes and examples all changed. It
replaced the v3 deck on 2026-12-10 (about 60 learned cards lost their history by
the user's choice; the v3 deck with scheduling is in `~/anki-backups/`). From v4
on, the append-only rule applies again and the id stays `1980418706`; the deck id
`1980418702` is unchanged.

## Derived data is versioned

`curated_notes.jsonl` is written once and re-read for months, so a stored derived
field from an older card design can silently survive into a new deck. That is not
hypothetical — the v3 build first failed on a stored verb dict that predated a
badge label change.

`annotate.ANNOTATION_VERSION` guards it: a note stamped with an older version has
every derived field re-derived, not kept. `run.py` checks the snapshot on every
run and re-annotates in place if it is stale. Re-deriving all 30,000 notes takes
about seven seconds.

Crucially this is done **in place, without re-curating** — `curated_rank` is what
the 10,000 generated images are keyed to, and re-running curation could move a
word out from under its image.

## Building

```bash
cd phase2

.venv/bin/python curate.py                 # -> out/curated_notes.jsonl (annotated)
.venv/bin/python enrich.py                 # -> out/notes_with_images.jsonl
.venv/bin/python audio.py --limit 5000     # -> out/audio/*.mp3 (needs the VOICEVOX engine)
.venv/bin/python gen_deck.py               # -> local_gen/v4/kaze_jp_core.apkg

.venv/bin/python gen_deck.py --n3-exam     # + a guaranteed N5-N3 subdeck
.venv/bin/python gen_deck.py --no-audio    # no audio files packaged
.venv/bin/python gen_deck.py --no-images   # no media at all
.venv/bin/python gen_deck.py --count 5000  # a smaller deck
```

Refresh derived card data on an existing snapshot without re-curating:

```bash
.venv/bin/python annotate.py --input ../out/curated_notes.jsonl \
                             --output ../out/curated_notes.jsonl
```

Preview real cards in a browser, images embedded, no Anki needed:

```bash
.venv/bin/python preview.py > ../out/card_preview.html
```

## Deck structure

```
Kaze JP Core         30,000 cards, one per word, in `Sort` order
└── 3 N5-N3 Exam     optional, --n3-exam
```

Since v4 there are no Reading/Meaning subdecks (`--split` still builds them, for
the old layout). Card `due` is the deck position.
