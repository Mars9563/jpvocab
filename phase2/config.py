"""Central configuration for the vocabulary-image pipeline (Phase 3).

Everything tunable lives here so the scripts stay free of magic numbers. Every
value can be overridden by an environment variable (``JPVOCAB_*``) and most also
by a CLI flag; the CLI wins over the environment, which wins over these
defaults.

Phase 1 (../src, TypeScript) produces out/notes.jsonl. Phase 2 (gen_deck.py)
turns it into an .apkg. Phase 3 — this pipeline — sits between them:

    notes.jsonl -> curate.py -> curated_notes.jsonl
                -> prompt_gen.py (local LLM)  \\
                -> comfy_images.py (ComfyUI)   > image_prompts.jsonl (+ images/)
                -> enrich.py -> notes_with_images.jsonl -> gen_deck.py
"""
from __future__ import annotations

import os
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
OUT = ROOT / "out"


def _env(name: str, default):
    """JPVOCAB_<NAME> override, coerced to the type of `default`."""
    raw = os.environ.get(f"JPVOCAB_{name}")
    if raw is None:
        return default
    if isinstance(default, bool):
        return raw.strip().lower() in ("1", "true", "yes", "on")
    if isinstance(default, int):
        return int(raw)
    if isinstance(default, float):
        return float(raw)
    if isinstance(default, Path):
        return Path(raw).expanduser()
    return raw


# ───────────────────────────── the 10,000 limit ─────────────────────────────
# How many CURATED notes (not raw notes.jsonl lines) get an image. Raising this
# is the only change needed to extend the run to notes 10,001+: every artifact
# is keyed by jmdict_id and every stage skips work that is already done, so a
# larger limit simply adds new pending work at the end of the same queue.
IMAGE_GENERATION_LIMIT = _env("IMAGE_LIMIT", 10000)

# How many curated notes the deck contains in total (gen_deck.py's --count).
# Notes beyond IMAGE_GENERATION_LIMIT stay in the deck with deferred image
# fields.
CURATED_COUNT = _env("CURATED_COUNT", 30000)

# ───────────────────────────────── paths ────────────────────────────────────
NOTES_JSONL = _env("NOTES", OUT / "notes.jsonl")                 # read-only input
DB_PATH = _env("DB", ROOT / "data" / "jpvocab.db")                # Phase 1 database (read-only here)
JMDICT_DB = _env("JMDICT_DB", ROOT / "data" / "jpvocab.db")      # Phase 1 DB (read-only)
CURATED_JSONL = _env("CURATED", OUT / "curated_notes.jsonl")     # curated snapshot
RECORDS_JSONL = _env("RECORDS", OUT / "image_prompts.jsonl")     # prompt+image state
ENRICHED_JSONL = _env("ENRICHED", OUT / "notes_with_images.jsonl")
AUDIO_DIR = _env("AUDIO_DIR", OUT / "audio")                      # generated mp3s: w<jmdict_id>.mp3, s<tatoeba_id>.mp3
IMAGE_DIR = _env("IMAGE_DIR", OUT / "images")                    # generated PNGs (source)
MEDIA_DIR = _env("MEDIA_DIR", OUT / "media")                     # optimized JPEGs (shipped)
# Built decks live outside out/, in a gitignored artifacts directory — a single
# .apkg is over half a gigabyte. Each revision gets its own directory rather than
# overwriting the last, so a previously-imported deck stays available while a new
# one is checked:
#   v1  the original rich answer side
#   v2  simplified answer view: Details disclosure, sentence furigana, verb forms
#   v3  English verb-group badges + adjective type badges
LOCAL_GEN = _env("LOCAL_GEN", ROOT / "local_gen")
APKG_PATH = _env("APKG", LOCAL_GEN / "v4" / "kaze_jp_core.apkg")

# The PNG out of ComfyUI is the generation SOURCE — deterministic, reproducible
# from the seed, and kept. The JPEG is a derived delivery artifact: it is what
# the .apkg carries, because a 512x512 flat-shaded sticker compresses far better
# as JPEG than PNG and the deck ships 10,000 of them.
JPEG_QUALITY = _env("JPEG_QUALITY", 95)
MAGICK_BIN = _env("MAGICK", "magick")

# ComfyUI writes PNGs into its own output dir first; we copy them here under a
# deterministic jmdict_id-keyed name and never depend on ComfyUI's tree again.
COMFY_OUTPUT_DIR = _env("COMFY_OUTPUT", Path.home() / "AI" / "ComfyUI" / "output")
COMFY_PREFIX = _env("COMFY_PREFIX", "jpvocab")   # subfolder inside ComfyUI's output

WORKFLOW_JSON = _env("WORKFLOW", HERE / "workflow.json")   # ComfyUI API-format graph

# ─────────────────────────────── local LLM ──────────────────────────────────
LLM_ENDPOINT = _env("LLM_ENDPOINT", "http://127.0.0.1:1234/v1")
LLM_MODEL = _env("LLM_MODEL", "qwen3.5-9b")
LLM_TEMPERATURE = _env("LLM_TEMPERATURE", 0.4)
LLM_MAX_TOKENS = _env("LLM_MAX_TOKENS", 220)
LLM_TIMEOUT = _env("LLM_TIMEOUT", 120)           # seconds per request
LLM_RETRIES = _env("LLM_RETRIES", 3)             # attempts per note (1 + 2 retries)
# Qwen3.5 is a hybrid-reasoning model: without this it emits a long <think>
# block for every word, which costs ~5s per prompt and returns no content.
# LM Studio honours OpenAI's reasoning_effort; "none" pre-closes the think tag.
LLM_REASONING_EFFORT = _env("LLM_REASONING_EFFORT", "none")

# ────────────────────────────────  ComfyUI  ─────────────────────────────────
COMFY_HOST = _env("COMFY_HOST", "127.0.0.1:8188")
COMFY_TIMEOUT = _env("COMFY_TIMEOUT", 300)       # seconds per image
COMFY_RETRIES = _env("COMFY_RETRIES", 2)         # attempts per note

# Only patched into the graph when explicitly requested (--size); by default the
# workflow's own Empty Latent dimensions are left exactly as exported.
IMAGE_SIZE = _env("IMAGE_SIZE", "")              # e.g. "512x512"

# ──────────────────────── global visual identity (§17) ───────────────────────
# The LLM writes only the vocabulary-specific SCENE. This suffix is appended by
# the system to every prompt, so the visual identity cannot drift word to word
# no matter what the model returns. Distilled from the project's canonical
# reference image (chibi characters + こんにちは speech bubble).
STYLE_SUFFIX = _env("STYLE_SUFFIX", (
    "cute chibi anime style, minimalist vector sticker art, bold clean outlines, "
    "simple flat shapes, bright cheerful welcoming colors, high contrast, "
    "one clear central subject, uncluttered composition, clean white background, "
    "perfect for a vocabulary flashcard, "
    # Krea 2 renders Japanese glyphs as garbage (お came back with a speech
    # bubble reading "あず"), and a garbled caption actively damages the
    # mnemonic. The picture must carry the meaning by itself.
    "no text, no letters, no words, no captions"
))

# Words that would pull the image away from the flashcard style. If the model
# sneaks one into its scene description we strip the offending clause rather
# than throwing the whole generation away.
STYLE_BANNED = (
    "photorealistic", "photo-realistic", "photograph", "realistic photo", "hyperrealistic",
    "cinematic", "concept art", "oil painting", "watercolor", "3d render", "3d-render",
    "octane render", "unreal engine", "dark fantasy", "gritty", "detailed background",
    "highly detailed", "8k", "4k", "bokeh", "depth of field", "film grain",
)

# English words that name two unrelated pictures. The image model reads English
# literally, so "a small bow" came back as an archery bow (お) and a hair ribbon
# (さん). The primary defence is an instruction to the LLM; this is the safety
# net that catches it when the instruction is ignored. Kept deliberately short —
# it is a list of known hazards, not a dictionary (§11).
# Kept deliberately tight. An earlier, longer list included "light", "present",
# "well" and "match", which fired on innocent phrases ("a light blue dress",
# "as well as") and cost a full retry each time. These are the words where both
# senses are strongly picturable AND the word rarely turns up incidentally.
AMBIGUOUS_ENGLISH = (
    "bow", "bat", "seal", "crane", "trunk", "palm", "racket", "pitcher",
    "mouse", "nail", "spade",
)

# Longest scene description we accept from the model (characters). Anything
# longer is a sign it started explaining instead of describing.
MAX_CONCEPT_CHARS = _env("MAX_CONCEPT_CHARS", 320)
MIN_CONCEPT_CHARS = _env("MIN_CONCEPT_CHARS", 15)


def image_filename(jmdict_id: str) -> str:
    """Generated PNG name — the reproducible source artifact. Keyed by
    jmdict_id, NOT by curated position, which is not a stable identity (§6):
    re-curating may move a word without changing what it means, and the image
    must follow the word."""
    return f"{jmdict_id}.png"


def media_filename(jmdict_id: str) -> str:
    """Name inside the .apkg media collection. Namespaced so it cannot collide
    with media from another deck in the user's Anki collection. The optimized
    JPEG is stored under exactly this name on disk too, so nothing has to be
    renamed or staged at packaging time."""
    return f"jpvocab-{jmdict_id}.jpg"


def image_path(jmdict_id: str) -> Path:
    """The generated PNG (generation source)."""
    return Path(IMAGE_DIR) / image_filename(jmdict_id)


def media_path(jmdict_id: str) -> Path:
    """The optimized JPEG (what the deck ships)."""
    return Path(MEDIA_DIR) / media_filename(jmdict_id)
