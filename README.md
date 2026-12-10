# jpvocab

**A 30,000-word Japanese vocabulary deck for Anki, built from open data and
ordered for people who want to read, pass the JLPT and live in Japan.**

Every word has the reading to type, the primary meaning, an easy example sentence
with toggleable furigana, pitch accent, native-sounding audio, and (for the first
~10,000 words) a mnemonic picture. Everything is derived from open sources by a
reproducible pipeline; nothing is hand-curated and no sentence or translation was
written for this project.

<p align="center">
  <img src="docs/img/front-kanji.png" alt="Front of a kanji card: the word 食べる, type the reading" width="260">
  &nbsp;
  <img src="docs/img/back-verb.png" alt="Back of a verb card: reading, ます form, mnemonic image, example" width="260">
  &nbsp;
  <img src="docs/img/back-image.png" alt="Back of a noun card: 犬 with its mnemonic image and example" width="260">
</p>
<p align="center"><sub>Front → back of a verb on a phone (left, centre) and a noun (right). The same cards on desktop: <a href="docs/img/back-desktop.png">wide layout</a>.</sub></p>

## What you get

| | |
| --- | --- |
| Cards | **30,000** — one per word, no duplicates |
| Order | JLPT-weighted frequency (see [below](#a-study-order-that-puts-useful-words-first)) |
| Example sentences | 71,336 sentences on 20,443 words, each chosen to use only words you will already have met, all with furigana |
| Pitch accent | 23,427 words, drawn on the card |
| Audio | all 30,000 words (pitch-accented), plus the example sentence on all 20,443 words that have one — 48,984 clips |
| Verbs | group badge (`Ichidan` / `Godan` / `Exception`), dictionary → ます form |
| Adjectives | `i-adj` / `na-adj` badge |
| JLPT tags | 7,282 words tagged N5–N1 (unofficial lists) |
| Mnemonic images | 9,964 (AI-generated, see [the caveat](#about-the-mnemonic-images)) |

**How far do I have to study?** 8,230 words cover 90% of the published N5–N3
vocabulary lists; 10,000 cover 92.3%. Full analysis in [docs/report.md](docs/report.md).

## Get the deck

**Easiest:** download `kaze_jp_core.apkg` from the
[Releases](../../releases) page and open it in Anki (File → Import). The deck is
`Kaze JP Core`, note type `jpvocab v4`. The file is about 1.2 GB because it carries
every picture and audio clip. Recommended settings are in
[docs/using-the-deck.md](docs/using-the-deck.md).

**Or build it yourself**, which is fully reproducible from open data (below).

## The cards

One card per word — the **Recognition** card.

- **Front:** only the word. For words with kanji you type the reading (tap the
  word to peek at the furigana); for kana-only words you just recall the meaning.
- **Back:** the reading, the primary meaning, the mnemonic image, one example
  sentence, and the audio. Everything else — pitch accent diagram, all meanings,
  alternate spellings, JLPT/frequency badges, more examples — is behind a
  **Details** button, so the answer stays quick to read.

There is deliberately **no English → Japanese card.** "What is the Japanese for
*what*?" has no single answer (何, なん, いくら, どれ…), so every review starts from
the Japanese you will actually meet.

<p align="center">
  <img src="docs/img/front-kana.png" alt="Front of a kana-only card: ちょっと" width="260">
  &nbsp;
  <img src="docs/img/back-adjective.png" alt="Back of a na-adjective card with its type badge" width="260">
</p>

Full detail: [docs/deck.md](docs/deck.md).

## A study order that puts useful words first

Corpus frequency alone is a poor order for a learner. JPDB and BCCWJ lean towards
anime and novels, so a raw frequency list teaches 殺す (to kill) before 犬 (dog)
and 駅 (station). jpvocab blends in the JLPT level, so exam and everyday words are
pulled forward without ever ignoring how common a word really is:

| Word | Raw frequency rank | jpvocab position |
| --- | ---: | ---: |
| 犬 dog | 905 | **389** |
| 駅 station | 935 | **402** |
| 電車 train | 1,851 | **661** |
| 月曜日 Monday | 9,052 | **1,868** |
| 殺す to kill | 425 | 759 |

The deck is also cleaned of junk that frequency lists introduce: entries that
inherited another word's rank (いなご, こうのとり), full-width numerals, particles,
duplicate spellings. See [docs/deck.md](docs/deck.md#curation).

## Example sentences you can actually read

The example is chosen so that every other word in it sits inside the part of the
deck you have already studied (measured in *deck order*, not corpus frequency).
For the first 1,000 cards the lead sentence has no hard word on 988 of them. A
frequency-first choice managed 481. Method: [docs/deck.md](docs/deck.md#example-sentences).

## Audio

Each card's back plays the word, then the example sentence. It is generated
locally with the open-source [VOICEVOX](https://voicevox.hiroshiba.jp/) engine.
For words, the engine's guessed pitch accent is **replaced with the dictionary's
accent** (Kanjium) wherever one is known, so the audio matches the pitch diagram
on the card. Details and limits: [docs/audio.md](docs/audio.md).

> Audio voice: **VOICEVOX:春日部つむぎ**

## Build it yourself

Requires **Node 18+**, **Python 3.11+** and about 6 GB of disk for the source
data. Image and audio *generation* are optional and need extra tools (see
[docs/setup.md](docs/setup.md)); the deck builds without them.

```bash
# Phase 1 — download, ingest, rank, export  (~30 min, ~800 MB of downloads)
npm install
npm run pipeline                     # -> out/notes.jsonl

# Phases 2-3 — Python environment, then curate, order and build the deck
cd phase2 && ./build.sh
.venv/bin/python curate.py           # filter, order, choose example sentences
.venv/bin/python enrich.py           # attach images, if you have any
.venv/bin/python audio.py --limit 5000   # optional: needs a local VOICEVOX engine
.venv/bin/python gen_deck.py         # -> ../local_gen/v4/kaze_jp_core.apkg
```

The pipeline's test suite needs no GPU: `phase2/.venv/bin/python phase2/test_pipeline.py`
(260 checks).

```
 ┌─ Phase 1 ───────────┐   ┌─ Phase 2 ──────────────┐   ┌─ Optional ─────────────┐
 │ TypeScript, src/    │   │ Python, phase2/        │   │ Python, phase2/        │
 │                     │   │                        │   │                        │
 │ download → SQLite   │──▶│ curate → order →       │◀──│ local LLM → ComfyUI    │
 │ → rank → notes.jsonl│   │ examples → annotate →  │◀──│  = mnemonic images     │
 └─────────────────────┘   │ Anki .apkg             │◀──│ VOICEVOX = audio       │
        217,856 notes      └────────────────────────┘   └────────────────────────┘
                                 30,000 notes
```

## Documentation

| | |
| --- | --- |
| [docs/using-the-deck.md](docs/using-the-deck.md) | Import, recommended Anki settings, how to study with it |
| [docs/setup.md](docs/setup.md) | Install, dependencies, first run |
| [docs/deck.md](docs/deck.md) | Card design, curation, order, examples, badges, furigana |
| [docs/audio.md](docs/audio.md) | How the audio is made, pitch accent, running the engine |
| [docs/pipeline.md](docs/pipeline.md) | Phase 1: sources, joins, ranking, sentence tiers |
| [docs/images.md](docs/images.md) | The image pipeline — **and its limitations** |
| [docs/report.md](docs/report.md) | JLPT coverage analysis: how far to study for N5…N1 |
| [phase2/README.md](phase2/README.md) | Runbook for Phases 2–3 |
| [CREDITS.md](CREDITS.md) | **Every source, tool and voice this project stands on** |

## About the mnemonic images

The 9,964 images are **AI-generated** (Krea 2 Turbo via ComfyUI, prompted by a
local LLM from each word's dictionary sense). They are memory hooks, not
dictionary illustrations, and **they are not always accurate**: a picture can land
on the wrong sense of a polysemous word or render an abstract idea oddly. Treat an
image as an aid; the reading, meanings and example sentences are the authoritative
content. Measured quality and known limitations: [docs/images.md](docs/images.md#limitations).

## Repository layout

```
src/                Phase 1 — TypeScript ingest/rank/export
phase2/             Python: curation, order, examples, audio, images, deck
  templates/        Anki card templates + CSS
  audio.py          VOICEVOX audio generator
  screenshots.py    renders the README screenshots from the real templates
docs/               Long-form documentation (+ docs/img screenshots)
run.py              Orchestrator for the image pipeline
data/ out/ local_gen/   Generated: sources, artifacts, built decks (gitignored)
```

## Credits and licence

This project stands on a lot of other people's work — dictionaries, sentences,
frequency lists, pitch data, a voice and several tools. **See
[CREDITS.md](CREDITS.md) for every source with its licence.** In short: the data
comes from JMdict (EDRDG), Tatoeba, JPDB/BCCWJ frequency lists, JmdictFurigana,
Kanjium and the unofficial JLPT lists; the voice is VOICEVOX:春日部つむぎ.

The **code** in this repository is under the [MIT licence](LICENSE). A built deck
contains data from the sources above and inherits their terms: several are
**CC BY-SA**, so a redistributed deck must carry the same attribution and be
shared alike. This repository itself redistributes none of that data — it
downloads each source at build time.
