# The mnemonic image pipeline

A local LLM reads each word's actual dictionary sense and writes a scene; a
ComfyUI Krea 2 Turbo graph draws it. One image per word, 512×512, in a single
consistent visual style.

> **These images are AI-generated.** They are memory hooks, not dictionary
> illustrations, and they are not always accurate. Read
> [Limitations](#limitations) before relying on them.

Model selection, benchmarks and runtime settings are in
[image-prompt-model.md](image-prompt-model.md).

```
curated_notes.jsonl
      │
      ├─ selection.plan()      which notes spend the image budget
      │
      ▼
 prompt_gen.py    local LLM     ──► image_prompts.jsonl   (prompt, category,
      │           LM Studio only                            imageability, seed)
      ▼
 comfy_images.py  ComfyUI       ──► out/images/<jmdict_id>.png     (source)
      │           Krea 2 Turbo  ──► out/media/jpvocab-<id>.jpg     (shipped)
      ▼
 enrich.py                      ──► notes_with_images.jsonl
```

The two GPU stages **never run at the same time** — see
[setup.md](setup.md#resource-ordering).

## Which notes get an image

The budget is 10,000 **useful** images, not the first 10,000 notes. Curated
ordering is untouched; what changes is which notes spend a slot. When a note is
deferred, its slot flows to the next note down, so the target is always exactly
10,000.

Two filters, both deliberately conservative — a word the model calls `difficult`
still earns a slot:

- **Static, by part of speech** (`selection.STATIC_DEFER_POS`): `suf`, `pref`,
  `n-suf`, `n-pref`, `conj`. Grammatical operators with no referent — さん, たち,
  的, お, ご, よう, 以上, でも, しかし, だから. Costs no LLM call.
- **Dynamic**, the model's own verdict: only `non_imageable` defers.

Measured on the real run: **323 notes deferred** (251 by part of speech, 72 the
model turned down) while filling the 10,000, scanning 10,162 curated notes.

A deferred note is a completely normal deck note — same rank, same two cards,
same everything. It simply has no image, and carries `image_status: "deferred"`
plus `image_defer_reason` so the decision is auditable.

The principle: **a bad mnemonic is worse than no mnemonic.**

### Going past 10,000

`IMAGE_GENERATION_LIMIT` in `config.py` (or `JPVOCAB_IMAGE_LIMIT`). Nothing else
changes — every artifact is keyed by `jmdict_id` and every stage skips completed
work, so raising the limit adds new pending notes to the end of the same queue.
Existing prompts and images are untouched.

## How a prompt is built

The model classifies before it draws. It commits to a `category` **first** — the
JSON schema puts the field before `scene`, so constrained decoding forces the
order — and each category carries its own visual strategy:

| Category | Strategy |
| --- | --- |
| `existence` (inanimate) | show the *object*, not a person |
| `negation` | show the expected thing conspicuously missing |
| `demonstrative` | encode the spatial relationship, not a generic pointing pose |
| `discourse_connector` | show the two things being connected |
| `social_marker` | show the social situation, not the word |

Category distribution across the 10,000:

```
abstract_concept 2,554   concrete_object 2,502   action 1,834   quality 740
state 671   location 627   person 579   emotion 173   discourse_connector 143
demonstrative 80   relationship 79   existence 62   social_marker 15   other 13
```

It also records `imageability` and `confusable_with`. None of this reaches
ComfyUI — it is metadata, carried into the enriched JSONL and the deck contract.

### The house style is enforced, not requested

The LLM writes **only** the scene. `config.STYLE_SUFFIX` is appended by the
system to every prompt, so the visual identity cannot drift word to word no
matter what the model returns: *cute chibi anime, minimalist vector sticker art,
bold clean outlines, flat shapes, bright colours, high contrast, one clear
central subject, clean white background.*

Style-hijacking clauses the model emits anyway (cinematic, 8k, photorealistic,
bokeh …) are stripped rather than thrown away.

### No text in any image

Krea 2 cannot render kana — an early build produced a speech bubble reading
"あず" — and a garbled caption actively damages the mnemonic. So nothing written
is allowed: no kana, kanji, romaji, letters, numerals, labels, captions or
signboards. A speech bubble is permitted only if the scene says it is empty; a
*hand* sign (peace sign, sign language) still is, and the act of writing or
reading is allowed as long as the scene never says what it says.

Enforced twice: in the instruction, and by `llm.sanitise_scene()`.

### English homographs

The image model reads English literally. Asked for "a small bow" it produced an
archery bow for お and a hair ribbon for さん. The primary defence is an
instruction to the LLM; `config.AMBIGUOUS_ENGLISH` is the safety net that catches
it when the instruction is ignored.

That list is deliberately short — an earlier, longer version included "light",
"present", "well" and "match", which fired on innocent phrases ("a light blue
dress", "as well as") and cost a full retry each time. It lists words where both
senses are strongly picturable *and* the word rarely turns up incidentally.

## Reproducibility

**Identity is `jmdict_id`, never list position.** Images are
`out/images/<jmdict_id>.png`, media is `jpvocab-<jmdict_id>.jpg`. Multiple JMdict
entries share a spelling, and positions move when curation changes; `jmdict_id`
does not.

**Seeds are deterministic.** `seed = sha256(jmdict_id + ":" + prompt) mod 10^15`.
The same note with the same prompt reproduces the same image byte-for-byte —
tested by deleting a PNG and regenerating it, same SHA-256. A retry salts with
`retry_count`, so a failure explores a new sample instead of re-rolling the same
one forever.

**The ComfyUI graph is introspected, not hard-coded.** Node ids are discovered by
following wires from the sampler; a renumbered re-export still resolves (asserted
in the test suite). Patching deep-copies the graph and touches only the prompt,
the seed and the filename prefix — never the model, sampler, steps, cfg or
dimensions.

**Nothing is regenerated by accident.** A cached prompt is reused unless the
model or the house style changed (`prompt_config_hash`) or you pass `--force`. A
completed image is reused unless the file is missing or unreadable.

**Prompts and images are versioned together.** Once the model or house style
changes, existing prompts are stale, and the image stage *refuses to render a
stale prompt* — otherwise a style change would quietly produce thousands of
images from the previous instruction.

**States:** `pending → prompt_generated → generating → complete | failed`, plus
`deferred`. A `generating` record left by a crash is retried; a `complete` record
whose file has vanished is regenerated; a `failed` record stays retryable via
`--retry-failed`. The store is append-only with last-wins semantics, so a crash
mid-write costs one record, not the run.

**PNG is the source, JPEG is the delivery.** After a PNG is generated and
validated it is converted with `magick <src>.png -quality 95 <dst>.jpg`, and the
deck ships only the JPEG — 4:4:4, no chroma subsampling at q95, PSNR 45–54 dB
against the source, 59% smaller. Deleting a JPEG re-runs ImageMagick, not Krea 2.

## Limitations

**The images are AI-generated and are not always accurate.** Most are useful and
on-target; a meaningful minority are weak, and a few are wrong. This is an
honest account of what was measured.

### Measured quality

A 32-word sample was reviewed image by image, before and after the prompt
instruction was rewritten:

| | good | weak | broken |
| --- | ---: | ---: | ---: |
| Prompt revision 1 | 13 | 15 | 4 |
| Prompt revision 2 | **17** | **14** | **1** |

"Weak" means the picture is related to the word but would not, on its own,
recover the meaning. "Broken" means it depicts something else.

**This is a 32-word sample, not an audit of all 9,771 images.** Extrapolating it
literally would suggest a few hundred poor images across the deck. Treat the
ratio as indicative, not exact.

### The model's own verdict

Each word carries a self-assessed `imageability`. Across the 10,000:

```
imageable       4,825      a picture can carry this meaning
difficult       5,179      a picture can gesture at it; may need the gloss too
non_imageable      72      deferred, no image generated
```

**More than half the deck is `difficult` by the model's own assessment.** That is
the honest shape of the problem: a large fraction of common Japanese vocabulary
is abstract, and no illustration of 場合 or 都合 is going to be self-evident.
Those images are still worth having as a hook, but they are not definitions.

### Known failure modes

- **Sense drift.** A polysemous word can be drawn in a sense that isn't the one
  the card teaches. The prompt is built from the card's actual first sense to
  reduce this, but the model still occasionally picks a later sense.
- **Abstract words rendered literally.** Some scenes only make sense *after* you
  know the word — they work as recall hooks on review 5, not as an explanation on
  review 1.
- **English homograph leakage.** Guarded (see above) but not eliminated; the
  guard is a list of known hazards, not a dictionary.
- **Stray marks that look like text.** Text is banned and the guard is
  aggressive, but the image model sometimes produces glyph-like decoration.
- **Style outliers.** The suffix keeps the collection coherent, but composition
  and framing still vary.

### What this means for study

Treat an image as a mnemonic aid. **The reading, the meanings, the part-of-speech
information and the example sentences are the authoritative content on the card;
the picture is not.** If an image seems to contradict the gloss, the gloss is
right.

Images are also entirely optional — `gen_deck.py --no-images` builds the same
deck without them, and 20,229 of the 30,000 notes have no image anyway.

### What is *not* a limitation

These were verified rather than assumed:

- Deterministic regeneration — same note, same prompt, byte-identical image.
- No absolute filesystem paths in the deck; media is referenced by bare filename
  through Anki's media collection.
- No broken or orphaned media references (0 of 9,771).
- No PNGs smuggled into the media collection; every shipped file is a valid JPEG.
