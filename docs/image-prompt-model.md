# Image-prompt model — selection, benchmark, runtime

The local model that turns a Japanese vocabulary note into a visual mnemonic
scene. It does **not** generate images; it writes the sentence that ComfyUI's
Krea 2 graph draws.

---

## Selected model

|                       |                                                                |
| --------------------- | -------------------------------------------------------------- |
| **Model**             | Qwen3.5-9B (instruct)                                           |
| **Quantization**      | UD-Q4_K_XL (Unsloth Dynamic 4-bit)                              |
| **File**              | `Qwen3.5-9B-UD-Q4_K_XL.gguf`, 5.97 GB                           |
| **Hugging Face repo** | [`unsloth/Qwen3.5-9B-GGUF`](https://huggingface.co/unsloth/Qwen3.5-9B-GGUF) |
| **Location**          | `~/AI/models/Qwen3.5-9B-GGUF/`                                  |
| **Exposed to LM Studio via** | `~/.lmstudio/models/unsloth/Qwen3.5-9B-GGUF` → symlink to the above |
| **LM Studio key**     | `qwen3.5-9b`                                                    |
| **Runtime**           | LM Studio 0.4.20, llama.cpp CUDA 12 backend (`llama.cpp-linux-x86_64-nvidia-cuda12-avx2-2.27.1`) |
| **Context length**    | 4096 (prompts are ~150 tokens; this is generous)                |
| **GPU offload**       | `--gpu max` — all layers on the GPU                             |

Downloaded with:

```bash
hf download unsloth/Qwen3.5-9B-GGUF Qwen3.5-9B-UD-Q4_K_XL.gguf \
    --local-dir ~/AI/models/Qwen3.5-9B-GGUF
ln -sfn ~/AI/models/Qwen3.5-9B-GGUF ~/.lmstudio/models/unsloth/Qwen3.5-9B-GGUF
```

Load it (the pipeline does this for you, but by hand it is):

```bash
lms server start
lms load qwen3.5-9b --gpu max -c 4096 -y
```

---

## Why this model

The workload is not translation. It is: *read a JMdict sense, decide which
meaning is the everyday one, and describe a picture that makes that meaning
obvious.* That needs real Japanese semantics and disciplined instruction
following, in about 30 output tokens. Four candidates were benchmarked on the
**same 20 curated words**, drawn evenly across the first 10,000 notes so each
model saw the same mix of concrete nouns and awkward abstractions.

| Model | Quant | VRAM peak | Steady s/prompt | tok/s | JSON ok | Verdict |
| --- | --- | ---: | ---: | ---: | ---: | --- |
| **Qwen3.5-9B** | UD-Q4_K_XL | **5,753 MiB** | **0.90** | 36.6 | 20/20 | **selected** |
| Qwen3.5-4B | UD-Q5_K_XL | 3,683 MiB | 0.55 | 52.0 | 20/20 | strong runner-up |
| Meta-Llama-3.1-8B | Q4_K_M | 5,211 MiB | 0.59 | 46.4 | 20/20 | rejected — weak Japanese |
| Gemma-4-E2B | Q4_K_M | 2,931 MiB | 0.41 | 94.3 | 20/20 | rejected — style drift |

All four met the ≤2 s target, so speed did not decide it. **Semantic accuracy on
abstract vocabulary did.** A second head-to-head on 24 deliberately hard,
polysemous words (気, 遠慮, 我慢, 面倒, 仕方, 都合, 立場, 微妙, せっかく, つい …)
separated them:

```
静か   4B: "sits perfectly still in a plain room"
       9B: "stands still with a finger pressed firmly to their lips"   ← the real mnemonic

微妙   4B: "a barely visible smile and eyes slightly narrowed"          (that is 微笑)
       9B: "carefully comparing two nearly identical pictures"          ← correct

空く   4B: "standing alone in a large, empty room"
       9B: "stands alone in a large, mostly empty train car"            ← the canonical usage

我慢   4B: "holding a heavy rock while smiling bravely"
       9B: "standing still while holding an ice cube that is melting"   ← more distinctive
```

The 9B won roughly five of these and lost two (面倒, where it drifted to sense 2;
気, where the 4B was cleaner). Since the whole point of the image is to be a
*memorable* mnemonic, and abstract words are exactly where a flashcard image
earns its keep, the quality edge decided it.

The cost of that choice is small in context: at 0.90 s/prompt the LLM stage is
about **2.5 hours for 10,000 notes**, against roughly **20 hours** for the same
10,000 images in ComfyUI. The prompt model is nowhere near the bottleneck, so
spending 0.35 s/word on better semantics is close to free.

### Why the others were rejected

- **Qwen3.5-4B (UD-Q5_K_XL, 3.25 GB)** — genuinely good and 1.6× faster, with
  2 GB more VRAM headroom. It is the documented fallback: set
  `JPVOCAB_LLM_MODEL=qwen3.5-4b` (it is already installed at
  `~/AI/models/Qwen3.5-4B-GGUF/`, hard-linked from the copy in `~/Projects/Jarvis`
  so it costs no extra disk). Choose it if you need the VRAM or want the run to
  finish sooner.
- **Meta-Llama-3.1-8B-Instruct (Q4_K_M)** — weakest Japanese of the four. It read
  皆さん ("everyone") as a bowing character (that is あいさつ), turned なるべく into
  a sign reading "（）", and answered a trivial preflight instruction with a
  hallucinated tool call. Its scenes were also the thinnest ("a chibi character
  shivering"), which makes for forgettable flashcards.
- **Gemma-4-E2B (Q4_K_M)** — fastest by a wide margin and fine on concrete nouns,
  but it kept dropping the chibi character ("A person…", "A stream of water…",
  "A simple geometric shape…"), which works against the single most important
  requirement: that 10,000 images look like one coherent collection.
- **Qwen3.6-35B-A3B (Q4_K_M, 22 GB)** — already installed, and excluded on
  hardware grounds. It cannot fit in 8 GB of VRAM, so it would have to offload to
  CPU on a machine with 24 GB of RAM that also has to run ComfyUI.

---

## Prompt revision 2 — semantics pass

The first production instruction produced 13 good / 15 weak / 4 broken images on
a 32-word review. The rewrite adds a classification step (the model commits to a
category before it writes the scene), per-category visual strategies, an
explicit homograph rule, a total ban on in-image text, and an `imageability`
self-assessment. Result on the same 32 words: **17 good / 14 weak / 1 broken**.

That extra structure cost latency, and the cost had to be paid back:

| revision | output tokens | steady mean | retries / 20 |
| --- | ---: | ---: | ---: |
| rev 1 (scene + meaning) | 29.1 | 1.09 s | 1 |
| rev 2 first cut (6 fields incl. free-text `why`) | 84.9 | 2.48 s | 1 |
| rev 2 first cut, `why` removed | 82.5 | 4.09 s | 9 |
| **rev 2 final** | **65.4** | **1.98 s** | **1** |

The middle row is the interesting one: removing a field made it *slower*. The
retries were the cost, not the tokens. Instrumenting the validator showed why —
15 of 27 rejections were "scene too long" (the longer, more analytical
instruction made the model write 340–430 character paragraphs), 9 were the model
echoing "no text" back into the scene and being rejected by our own text guard,
and 4 were an over-broad homograph list firing on "a light blue dress". The
fixes were to trim an over-long scene to its opening sentence instead of
re-asking, strip the model's own "no text" agreement before checking, and cut
the homograph list to words that are genuinely dangerous and rarely incidental.

## Benchmark (selected model, final configuration)

`python bench_llm.py --model qwen3.5-9b --sample 30`, 30 curated words spread
across the first 10,000 notes:

```
model load time        4.15 s     (one-off, not per-prompt)
first call             1.92 s     (excluded from the average)
steady-state mean      1.98 s/prompt
steady-state median    1.77 s/prompt
min / max              1.57 s / 5.51 s
mean output            65.4 tokens
throughput             34.9 tok/s
successes              19/20      (the failure is recorded and retryable)
retries used           1
VRAM peak              5,757 MiB of 8,188 MiB
GPU utilisation        84 % mean, 100 % peak
```

**≤ 2 s/prompt target: met**, though with much less headroom than prompt
revision 1 (1.09 s), which bought only a fraction of the semantic quality. The
32-note regeneration run measured 1.94 s mean / 1.66 s min. At this rate the
prompt stage is roughly **5.5 hours for 10,000 notes**, against ~20 hours for the
images — still not the bottleneck.

If that headroom matters, the fallback is Qwen3.5-4B
(`JPVOCAB_LLM_MODEL=qwen3.5-4b`), which runs the same instruction at roughly
half the latency with somewhat weaker abstract-word semantics.

### GPU verification (measured, not assumed)

```
nvidia-smi compute app : llama-server, 5,692 MiB          ← the model is on the 4060
llama-server RSS       : 1.46 GiB vs a 5.97 GB model file ← weights are NOT in system RAM
CPU during 15 prompts  : 14 CPU-seconds over 15 s wall on 20 cores (~1 core)
                         = the llama.cpp host thread, not CPU matmul
GPU utilisation        : 81 % mean / 100 % peak during generation
Intel iGPU             : not used for inference (kwin_wayland only, 7 MiB)
```

So: fully resident on the NVIDIA RTX 4060, no CPU offload, ~2.4 GB of VRAM to
spare.

---

## Runtime settings that matter

**Reasoning must be off.** Qwen3.5 is a hybrid-reasoning model. Left alone it
emits a long `<think>` block for every word — ~5 s and *no* content, because the
answer never arrives before the token limit. LM Studio honours OpenAI's
`reasoning_effort`, and `"none"` pre-closes the think tag:

```json
{"model": "qwen3.5-9b", "reasoning_effort": "none", ...}
```

`chat_template_kwargs: {"enable_thinking": false}` is **not** honoured by LM
Studio 0.4.20, and neither is `reasoning: {enabled: false}` — both were tried and
both still produced full reasoning traces. This is `config.LLM_REASONING_EFFORT`.

**Structured output.** Requests carry a `json_schema` response format
(`{meaning, scene}`), so sampling is constrained and malformed JSON is
essentially impossible. The parser still tolerates markdown fences and chatty
preambles, and a bad reply is re-asked with a stricter instruction before the
note is marked failed.

**Sampling.** `temperature 0.4`, `max_tokens 220`. Low enough to keep the model
literal about the sense it was given, high enough that scenes are not identical
boilerplate.

**The house style is not the model's job.** The model writes only the *scene*;
`config.STYLE_SUFFIX` is appended by the system. Style words the model emits
anyway (cinematic, 8k, photorealistic …) are stripped, and scenes that ask for
written text in the picture are rejected and re-asked. See `llm.py`.

---

## Reproducing this comparison

```bash
lms server start
for m in qwen3.5-9b qwen3.5-4b meta-llama-3.1-8b-instruct google/gemma-4-e2b; do
    lms unload --all
    lms load "$m" --gpu max -c 4096 --identifier bench -y
    python bench_llm.py --model bench --sample 20 --json-out "bench_$m.json"
done
```

`bench_llm.py` samples deterministically across the first 10,000 curated notes,
so every model sees the same words; it reports load time, first-call latency and
steady-state latency separately, and samples VRAM and GPU utilisation from
`nvidia-smi` while it runs.
