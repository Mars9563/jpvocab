# jpvocab

A reproducible pipeline that builds a **30,000-word Japanese vocabulary Anki
deck** from open data — JMdict, Tatoeba, BCCWJ/JPDB frequency, JLPT tags,
JmdictFurigana and Kanjium pitch accents — and gives the 10,000 most useful
words a generated chibi mnemonic image.

Everything is derived. There is no hand-curated word list, no hand-written
sentence, and no translation that a human didn't write on Tatoeba first.

```
 ┌─ Phase 1 ──────────┐   ┌─ Phase 2 ─────────┐   ┌─ Phase 3 ──────────────┐
 │ TypeScript, src/   │   │ Python, phase2/   │   │ Python, phase2/        │
 │                    │   │                   │   │                        │
 │ download → SQLite  │──▶│ curate → annotate │──▶│ local LLM → ComfyUI    │
 │ → rank → notes.jsonl│  │ → Anki .apkg      │◀──│ → one image per word   │
 └────────────────────┘   └───────────────────┘   └────────────────────────┘
      217,856 notes            30,000 notes             10,000 images
```

| | |
| --- | --- |
| Notes / cards | 30,000 / 60,000 (Recognition + Production) |
| With a mnemonic image | 9,771 |
| With an example sentence | 20,465 notes, 71,389 sentences, all with furigana |
| Verb badge + ます form | 3,328 |
| Adjective type badge | 2,110 (498 i-adj, 1,612 na-adj) |
| Deck size | 549 MB (`.apkg`, images included) |

## Documentation

| | |
| --- | --- |
| [docs/setup.md](docs/setup.md) | Install, dependencies, first run |
| [docs/pipeline.md](docs/pipeline.md) | Phase 1: sources, joins, ranking, sentence tiers |
| [docs/deck.md](docs/deck.md) | Card design, verb/adjective badges, furigana, deck generation |
| [docs/images.md](docs/images.md) | The image pipeline — **and its limitations** |
| [docs/report.md](docs/report.md) | **JLPT coverage analysis** — how far to study for N5…N1 |
| [phase2/README.md](phase2/README.md) | Operational runbook for Phases 2–3 |

**How far do I have to study?** 8,230 notes covers 90% of the published N5–N3
vocabulary lists; 10,000 covers 92.3%. 100% is not reachable at any depth —
3.5% of those lists is not in the deck, mostly on purpose. Full analysis with
per-level tables in [docs/report.md](docs/report.md).

## Quick start

Requires **Node 18+**, **Python 3.11+**, and about 6 GB of disk for the source
data. Image *generation* additionally needs an NVIDIA GPU, ComfyUI and LM Studio
— but you do not need any of that to build the deck (see below).

```bash
# Phase 1 — download, ingest, rank, export  (~30 min, ~800 MB of downloads)
npm install
npm run pipeline                     # -> out/notes.jsonl, out/manifest.json

# Phases 2-3 — Python environment
cd phase2 && ./build.sh && cd ..

# Build the deck from whatever image data exists (none is fine)
phase2/.venv/bin/python phase2/curate.py
phase2/.venv/bin/python phase2/enrich.py
phase2/.venv/bin/python phase2/gen_deck.py
```

The deck lands in `local_gen/v3/kaze_jp_core.apkg`. Import it into Anki.

To run the **whole** pipeline including image generation, one command from the
root does it all and is safe to interrupt and resume:

```bash
phase2/.venv/bin/python run.py            # run or resume everything
phase2/.venv/bin/python run.py --status   # progress, changes nothing
phase2/.venv/bin/python run.py --dry-run  # show the selection, generate nothing
```

See [docs/setup.md](docs/setup.md) for the GPU-side prerequisites and
[phase2/README.md](phase2/README.md) for stage-by-stage control.

## The cards

Two cards per word, sharing one answer side:

1. **Recognition** — the Japanese word (tap for furigana) → type the reading.
   Only for words containing kanji.
2. **Production** — the English meaning, no Japanese → type the reading.

The answer leads with just the answer — reading, mnemonic image, the primary
meaning, one example sentence — and puts pitch accent, every sense with its
part-of-speech chips, alternate forms, JLPT/frequency badges and the remaining
examples behind a **Details** disclosure.

Verbs carry a group badge (`Godan` / `Ichidan` / `Exception/special`) and their
dictionary and ます forms. Adjectives carry a type badge (`i-adj` / `na-adj`).
Example sentences carry furigana on a toggle. Full detail in
[docs/deck.md](docs/deck.md).

## Pre-generated deck artifacts

Built decks are **not** in this repository — a single `.apkg` is 549 MB, well
past what belongs in Git. They are written to `local_gen/`, which is gitignored:

| Path | What it is |
| --- | --- |
| `local_gen/v1/kaze_jp_core.apkg` | First release: rich answer side, all fields visible |
| `local_gen/v2/kaze_jp_core.apkg` | Simplified answer view, Details disclosure, toggleable sentence furigana, verb forms |
| `local_gen/v3/kaze_jp_core.apkg` | English verb-group badges, adjective type badges |

All three share the same Anki notetype id (`1980418701`) and deck ids, so
importing a newer one **updates the existing deck in place** — scheduling,
intervals and review history survive. Fields are only ever appended, never
inserted, because Anki maps fields by position.

If you clone this repository you will need to build the deck yourself. Phase 1
and the deck build are fully reproducible from open data; only the mnemonic
images require the GPU stack.

## About the mnemonic images

The 9,771 images are **AI-generated** (Krea 2 Turbo via ComfyUI, prompted by a
local LLM from each word's actual dictionary sense). They are memory hooks, not
illustrations from a dictionary.

They are useful and on-target most of the time, but **they are not always
accurate.** A picture can land on the wrong sense of a polysemous word, render an
abstract concept in a way that only makes sense once you already know the word,
or simply be odd. Treat an image as a mnemonic aid; the reading, the meanings and
the example sentences are the authoritative content on the card.

Known limitations are documented honestly in
[docs/images.md](docs/images.md#limitations) — including the measured quality
distribution, what the pipeline defends against, and what it does not.

## Repository layout

```
src/                Phase 1 — TypeScript ingest/rank/export
phase2/             Phases 2-3 — Python: curation, annotation, LLM, ComfyUI, deck
  templates/        Anki card templates + CSS
  workflow.json     ComfyUI API-format graph (introspected, never hard-coded)
docs/               Long-form documentation
run.py              One-command orchestrator for the whole pipeline
data/               Downloaded sources + SQLite store   (generated, gitignored)
out/                Pipeline artifacts                  (generated, gitignored)
local_gen/          Built .apkg files                   (generated, gitignored)
```

## Attribution

This project redistributes nothing; it downloads each source at build time and
records exact versions in `out/manifest.json`.

JMdict/EDICT © EDRDG, CC BY-SA 4.0 · Tatoeba, CC BY 2.0 FR · JPDBv2 & BCCWJ
frequency via Kuuuube/yomitan-dictionaries (BCCWJ © NINJAL) · JLPT tags ©
stephenmk, CC BY-SA 4.0 · furigana © Doublevil/JmdictFurigana, CC BY-SA 4.0 ·
pitch accents from mifunetoshiro/kanjium.

A deck built from these sources inherits their terms — JMdict and JmdictFurigana
are share-alike, so a redistributed deck must carry the same attribution.
