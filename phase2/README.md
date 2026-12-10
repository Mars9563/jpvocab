# Phases 2–3 — runbook

Operational reference for the Python half of the project: curation, annotation,
image generation, deck build. For the *why* behind any of it see:

| | |
| --- | --- |
| [../docs/setup.md](../docs/setup.md) | install, dependencies, GPU prerequisites |
| [../docs/deck.md](../docs/deck.md) | card design, badges, furigana, curation |
| [../docs/images.md](../docs/images.md) | image pipeline and its limitations |
| [../docs/image-prompt-model.md](../docs/image-prompt-model.md) | model choice, benchmarks |
| [../docs/report.md](../docs/report.md) | JLPT coverage analysis |

```
                        out/notes.jsonl            (Phase 1 — never modified)
                              │
                        curate.py                  filters.py curation
                              │  + annotate.py     verb/adjective data, furigana
                              │
                        out/curated_notes.jsonl    30,000 notes, deterministic order
                              │
             ┌────────────────┴────────────────┐
             ▼                                 ▼
      image budget (10,000)            the rest of the deck
             │                                 │
      prompt_gen.py   (local LLM)              │  no image
             │                                 │
      comfy_images.py (ComfyUI / Krea 2)       │
             │                                 │
      out/images/<jmdict_id>.png               │
      out/image_prompts.jsonl  ◄── state ──────┘
             │
        enrich.py
             │
      out/notes_with_images.jsonl
             │
        gen_deck.py
             │
      local_gen/v4/kaze_jp_core.apkg  +  media
```

## One command

From the project root, safe to interrupt and re-run:

```bash
phase2/.venv/bin/python run.py            # run, or resume, everything
phase2/.venv/bin/python run.py --dry-run  # show the selection, generate nothing
phase2/.venv/bin/python run.py --status   # where things stand, change nothing
```

`run.py` is an orchestrator only — every stage is a script in here. It selects
image targets, generates prompts (LM Studio only), generates images and JPEGs
(ComfyUI only), enriches, builds the deck, validates it, and runs the tests.

To pause: `touch /tmp/jpvocab.stop`. The current note finishes, state is saved,
the run exits. Delete the file and run again.

First time only: `./build.sh` to create the venv.

## Stage by stage

```bash
cd phase2

# 1. curated snapshot (once; re-run only if notes.jsonl or the filters change)
.venv/bin/python curate.py

# 2. prompts for the image budget           (~5.5 h for 10,000, LM Studio only)
.venv/bin/python run_pipeline.py --stage prompts

# 3. images for everything with a prompt    (~20 h for 10,000, ComfyUI only)
.venv/bin/python run_pipeline.py --stage images

# 4. merge + build
.venv/bin/python run_pipeline.py --stage enrich
.venv/bin/python run_pipeline.py --stage deck

# or all five in order, unattended:
.venv/bin/python run_pipeline.py
```

**Prompts before images, never both at once** — `run_pipeline.py` enforces it.
The reasoning is in [../docs/setup.md](../docs/setup.md#resource-ordering).

**Resume:** run the same command again; every stage skips finished work. Add
`--retry-failed` to also re-attempt failures.

**Rebuild just the deck** (no GPU work):

```bash
.venv/bin/python enrich.py && .venv/bin/python gen_deck.py
.venv/bin/python gen_deck.py --n3-exam     # + the JLPT subdeck
.venv/bin/python gen_deck.py --no-images   # no media at all
```

**Refresh derived card data** on an existing snapshot without re-curating (so
`curated_rank`, which the images are keyed to, cannot move):

```bash
.venv/bin/python annotate.py --input ../out/curated_notes.jsonl \
                             --output ../out/curated_notes.jsonl
```

`run.py` does this automatically when the snapshot is stale.

**Preview cards** in a browser, images embedded, no Anki needed:

```bash
.venv/bin/python preview.py > ../out/card_preview.html
```

**Tests:**

```bash
.venv/bin/python test_pipeline.py           # 262 checks, no GPU needed
.venv/bin/python test_pipeline.py --live    # also checks the running services
```

## Files

| File | What it does |
| --- | --- |
| `config.py` | Every tunable: paths, the image limit, endpoints, the house style. All overridable via `JPVOCAB_*`. |
| `filters.py` | The curation rules — what does not belong on a flashcard. |
| `curation.py` | The single definition of "the curated deck", shared by `curate.py` and `gen_deck.py` so they cannot drift. |
| `curate.py` | Writes `out/curated_notes.jsonl`, annotated. |
| `annotate.py` | Bakes derived card data into a note: verb forms, adjective type, sentence furigana, headword ruby repair. Versioned and idempotent. |
| `japanese.py` | Kana conversion, the ruby aligner, MeCab-backed sentence furigana. |
| `lexicon.py` | JMdict spelling→reading index from the Phase 1 DB, used to repair compound readings. |
| `verbs.py` | Verb group and ます form from JMdict POS codes. |
| `adjectives.py` | i-adj / na-adj type from JMdict POS codes. |
| `selection.py` | Which notes spend the image budget; deferral and its reasons. |
| `llm.py` | Note → structured input → local LLM → validated scene → final prompt. |
| `prompt_gen.py` | Stage 1: prompts, cached and resumable. |
| `comfy.py` | ComfyUI graph introspection, patching, deterministic seeds, HTTP client. |
| `comfy_images.py` | Stage 2: one image per note, validated and filed by `jmdict_id`. |
| `optimize.py` | PNG → JPEG q95 via ImageMagick, with format validation. |
| `pngutil.py` | Dependency-free PNG validation. |
| `records.py` | The append-only per-note state log. |
| `enrich.py` | Stage 3: curated notes + image records → the deck's data contract. |
| `gen_deck.py` | Stage 4: the `.apkg`. |
| `services.py` | LM Studio / ComfyUI lifecycle — the handover between the two GPU stages. |
| `run_pipeline.py` | Stage orchestrator (the root `run.py` wraps it). |
| `bench_llm.py` | Model benchmark: latency, VRAM, GPU utilisation. |
| `jlpt_coverage.py` | How far into the deck each JLPT level is covered — regenerates [../docs/report.md](../docs/report.md). |
| `test_pipeline.py` | The test suite. |
| `preview.py` | Self-contained HTML card preview. |
| `templates/` | Anki card templates and CSS. |
| `workflow.json` | ComfyUI API-format graph. Introspected, never hard-coded. |

## Artifacts

| Path | Contents |
| --- | --- |
| `out/notes.jsonl` | **Phase 1 input. Never written to.** |
| `out/curated_notes.jsonl` | 30,000 curated notes + `curated_rank`, `image_eligible`, `verb`, `adjective`, `sentences[].furigana_html`, `annotation_version`. |
| `out/image_prompts.jsonl` | One record per note: prompt, sense used, category, imageability, seed, image path, status, retries. |
| `out/images/<jmdict_id>.png` | 512×512 generation source. |
| `out/media/jpvocab-<jmdict_id>.jpg` | The optimised JPEG the deck ships. |
| `out/notes_with_images.jsonl` | The deck's data contract: curated notes + all `image_*` fields. |
| `local_gen/v4/kaze_jp_core.apkg` | The deck, with images in the media collection. |
| `out/card_preview.html` | Browser preview of real cards. |

`out/` and `local_gen/` are generated and gitignored.

## Deck contents

| | |
| --- | --- |
| Notes / cards | 30,000 / 30,000 (one Recognition card per word) |
| With a mnemonic image | 9,964 |
| With a verb badge and ます form | 3,341 |
| With an adjective badge | 2,112 |
| With an example sentence | 20,443 notes, 71,336 sentences, all with ruby |
| With pitch accent | 23,427 |
| Audio | a word clip for every card; a sentence clip where the lead example exists (~68%) |
| Media | 9,964 JPEGs (~563 MB) + mp3s |
