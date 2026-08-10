# Setup

Two independent environments: Node for Phase 1, Python for Phases 2–3. The GPU
stack is optional — it is only needed to *generate* mnemonic images, not to build
a deck.

## Requirements

| | Version | Needed for |
| --- | --- | --- |
| Node.js | 18+ | Phase 1 (ingest → `out/notes.jsonl`) |
| Python | 3.11+ | Phases 2–3 (curation, annotation, deck) |
| Disk | ~6 GB | downloads, SQLite store, JSONL artifacts |
| ImageMagick | 7 (`magick`) | JPEG optimisation — image generation only |
| NVIDIA GPU | 8 GB VRAM+ | image generation only |
| [ComfyUI](https://github.com/comfyanonymous/ComfyUI) | — | image generation only |
| [LM Studio](https://lmstudio.ai/) | 0.4+ with the `lms` CLI | image generation only |

The reference machine is 8 GB VRAM / 24 GB RAM / 20 cores. Nothing below assumes
more than that; the orchestrator is built around that being *tight* (see
[Resource ordering](#resource-ordering)).

## Phase 1: Node

```bash
npm install          # builds better-sqlite3 (native) + fetches the kuromoji dict
npm run pipeline     # download -> ingest -> rank -> score -> export -> report
```

Downloads (~800 MB) are cached in `data/cache/`; the SQLite store is
`data/jpvocab.db`. Every stage is independently re-runnable and idempotent — each
ingest wipes only its own tables:

```bash
npm run ingest:jmdict   ingest:tatoeba   ingest:freq   ingest:jlpt
npm run ingest:furigana ingest:pitch     ingest:tier4
npm run rank   npm run score   npm run export   npm run report
```

`npm run pipeline -- --refresh` re-downloads everything;
`-- --single-array` emits a JSON array instead of JSONL.

Outputs:

- `out/notes.jsonl` — 217,856 notes, one per JMdict entry, frequency-sorted.
  **Read-only to everything downstream.**
- `out/manifest.json` — source versions, dates, row counts, license attributions.
- `out/report.txt` — the run report.

**Keep `data/jpvocab.db`.** Phase 2 reads it (read-only) to build the JMdict
spelling→reading index that repairs compound furigana. Without it the deck still
builds; compound readings like お母さん just fall back to MeCab's per-morpheme
answer. See [deck.md](deck.md#compound-repair).

## Phases 2-3: Python

```bash
cd phase2 && ./build.sh
```

That creates `phase2/.venv` and installs `requirements.txt`:

| Package | Why |
| --- | --- |
| `genanki` | writes the `.apkg` |
| `fugashi` + `unidic-lite` | MeCab bindings + dictionary, for sentence furigana |

All three are **build-time only**. The furigana is baked into the note fields, so
Anki never runs a morphological analyser. If `fugashi` is missing the pipeline
still builds — example sentences simply carry no ruby.

Verify:

```bash
cd phase2 && .venv/bin/python test_pipeline.py     # 262 checks, no GPU needed
```

## Building a deck without the GPU stack

Image generation is one stage, and it is skippable. Notes with no image render
exactly as they would have before the image pipeline existed.

```bash
phase2/.venv/bin/python phase2/curate.py    # -> out/curated_notes.jsonl
phase2/.venv/bin/python phase2/enrich.py    # -> out/notes_with_images.jsonl
phase2/.venv/bin/python phase2/gen_deck.py  # -> local_gen/v3/kaze_jp_core.apkg
```

`enrich.py` joins whatever image records exist — an empty set is fine, and every
note comes out with null image fields. `gen_deck.py --no-images` skips media
packaging entirely.

## The GPU stack (image generation only)

Two services, never running at the same time:

**LM Studio** serves the prompt model on an OpenAI-compatible endpoint at
`http://127.0.0.1:1234/v1`. The default model is `qwen3.5-9b`
(`JPVOCAB_LLM_MODEL` to change it); see
[image-prompt-model.md](image-prompt-model.md#why-this-model) for how it was
chosen, and for the documented smaller fallback.

```bash
lms server start
lms load qwen3.5-9b --gpu max --context-length 4096
```

**ComfyUI** renders through `phase2/workflow.json`, an API-format export of a
Krea 2 Turbo graph. The graph is *introspected* — node ids are discovered by
following the wires from the sampler, never hard-coded — so re-exporting or
renumbering the workflow does not break anything. Replacing the checkpoint is
supported; nothing reads the model name except the log line.

```bash
python ~/AI/ComfyUI/main.py --listen 127.0.0.1 --port 8188
```

`run.py` starts and stops both for you. Paths and endpoints are configurable:

| Env var | Default |
| --- | --- |
| `JPVOCAB_LLM_ENDPOINT` | `http://127.0.0.1:1234/v1` |
| `JPVOCAB_LLM_MODEL` | `qwen3.5-9b` |
| `JPVOCAB_COMFY_HOST` | `127.0.0.1:8188` |
| `JPVOCAB_COMFY_OUTPUT` | `~/AI/ComfyUI/output` |
| `JPVOCAB_COMFY_DIR` | `~/AI/ComfyUI` |
| `JPVOCAB_IMAGE_LIMIT` | `10000` |

Every value in `phase2/config.py` has a `JPVOCAB_*` override; most also have a
CLI flag. CLI wins over environment, which wins over the default.

## Resource ordering

**Prompts first, then images. Never both at once.**

ComfyUI pins ~9.5 GB of host RAM at startup so it can stream 13 GB of Krea 2
weights through an 8 GB card, and the prompt model wants another ~5.7 GB of VRAM.
Running them together pushes the desktop into swap and stalls the machine — this
is not hypothetical, it happened, and it is why the orchestrator exists in its
current form. `run.py`:

- stops ComfyUI before the prompt stage,
- unloads the prompt model from VRAM before starting ComfyUI,
- refuses to start either stage without enough free RAM,
- stops ComfyUI again when the image stage ends.

One quirk worth knowing: LM Studio's HTTP server keeps running after you close
its window. That is harmless, but *server up* is not *model loaded* — the
orchestrator checks both, so a stale server never causes a silent failure.

## Pausing a long run

Image generation takes roughly a day. To stop cleanly at the next safe boundary:

```bash
touch /tmp/jpvocab.stop     # current note finishes, state is saved, run exits
rm /tmp/jpvocab.stop        # then re-run the same command to continue
```

Every stage is resumable and nothing valid is ever regenerated — not a prompt,
not an image, not a JPEG. Interrupting with Ctrl-C is equally safe.
