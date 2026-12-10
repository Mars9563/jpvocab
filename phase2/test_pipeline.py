#!/usr/bin/env python3
"""Tests for the vocabulary-image pipeline.

    python test_pipeline.py            # everything that needs no GPU service
    python test_pipeline.py --live     # also check LM Studio / ComfyUI are up

Covers the parts that are expensive to get wrong: that the curated snapshot is
the same vocabulary the deck builds, that seeds are deterministic, that the
state machine resumes rather than redoes, and that a half-written record or a
vanished image file is survivable. Uses temporary files throughout, so running
it never touches a real run's progress.
"""
from __future__ import annotations

import argparse
import json
import re
import shutil
import struct
import sys
import tempfile
from pathlib import Path

import adjectives
import annotate
import comfy
import comfy_images
import config
import curation
import enrich  # noqa: F401  (import check)
import filters
import gen_deck
import japanese
import llm
import optimize
import pngutil
import prompt_gen
import records
import selection
import verbs

PASS, FAIL = "\033[32m  ok  \033[0m", "\033[31m FAIL \033[0m"
_results = []


def check(name: str, cond: bool, detail: str = "") -> None:
    _results.append(cond)
    print(f"[{PASS if cond else FAIL}] {name}" + (f"  — {detail}" if detail and not cond else ""))


def section(title: str) -> None:
    print(f"\n── {title} " + "─" * max(0, 60 - len(title)))


def fake_png(path: Path, width: int = 512, height: int = 512) -> Path:
    """A file that passes signature + IHDR validation. Padded well past the
    33-byte minimum so the fixture itself is never what fails."""
    path.write_bytes(pngutil.SIGNATURE
                     + struct.pack(">I4sII", 13, b"IHDR", width, height)
                     + b"\0" * 64)
    return path


def fake_jpeg(path: Path) -> Path:
    """Smallest thing that passes optimize.is_jpeg: SOI, padding, EOI."""
    path.write_bytes(optimize.JPEG_SOI + b"\0" * 200 + b"\xff\xd9")
    return path


# ───────────────────────────── workflow / seeds ─────────────────────────────
def test_workflow() -> None:
    section("ComfyUI workflow (introspection is dynamic, patching is not destructive)")
    wf, info = comfy.load_workflow(config.WORKFLOW_JSON)
    n = info["nodes"]
    check("positive prompt node found", bool(n["positive_prompt"]))
    check("it is the encoder feeding KSampler.positive, not the zeroed-out one",
          wf[n["positive_prompt"]]["class_type"] == "CLIPTextEncode"
          and wf[n["sampler"]]["inputs"]["positive"][0] == n["positive_prompt"])
    check("sampler / latent / save nodes found",
          all(n[k] for k in ("sampler", "latent", "save")))
    check("model name read from the graph", info["model"] == "krea2_turbo_fp8_scaled",
          str(info["model"]))
    check("sampler settings read from the graph, not assumed",
          info["settings"]["steps"] == 4 and info["settings"]["cfg"] == 1)

    # Node ids are discovered, so a renumbered export must still work.
    renumbered = {}
    remap = {old: str(int(old) + 500) for old in wf}
    for old, node in wf.items():
        copy = json.loads(json.dumps(node))
        for key, value in copy.get("inputs", {}).items():
            if isinstance(value, list) and len(value) == 2 and value[0] in remap:
                copy["inputs"][key] = [remap[value[0]], value[1]]
        renumbered[remap[old]] = copy
    info2 = comfy.describe(renumbered)
    check("a renumbered re-export still resolves",
          info2["nodes"]["positive_prompt"] == remap[n["positive_prompt"]])

    before = json.dumps(wf, sort_keys=True)
    patched = comfy.patch(wf, info, "TEST", 42, "jpvocab/x")
    check("original workflow object untouched by patch", json.dumps(wf, sort_keys=True) == before)
    check("prompt patched", patched[n["positive_prompt"]]["inputs"]["text"] == "TEST")
    check("seed patched", patched[n["sampler"]]["inputs"][info["seed_key"]] == 42)
    check("filename_prefix patched", patched[n["save"]]["inputs"]["filename_prefix"] == "jpvocab/x")
    check("dimensions NOT patched unless asked",
          patched[n["latent"]]["inputs"]["width"] == wf[n["latent"]]["inputs"]["width"])
    check("everything else preserved (model, clip, vae, steps, cfg, sampler, scheduler)",
          all(patched[i]["inputs"] == wf[i]["inputs"]
              for i in wf if i not in (n["positive_prompt"], n["sampler"], n["save"]))
          and all(patched[n["sampler"]]["inputs"][k] == wf[n["sampler"]]["inputs"][k]
                  for k in ("steps", "cfg", "sampler_name", "scheduler", "denoise")))
    sized = comfy.patch(wf, info, "T", 1, "p", size=(768, 768))
    check("dimensions patched when explicitly requested",
          sized[n["latent"]]["inputs"]["width"] == 768)

    # a graph that cannot drive this pipeline must fail loudly, not silently
    for name, broken in (("UI-format export", {"1": {"inputs": {}}}),
                         ("no sampler", {"1": {"class_type": "SaveImage",
                                               "inputs": {"filename_prefix": "x"}}})):
        try:
            comfy.describe(broken)
            check(f"malformed workflow rejected ({name})", False, "no error raised")
        except comfy.WorkflowError:
            check(f"malformed workflow rejected ({name})", True)


def test_seeds() -> None:
    section("deterministic seeds")
    a = comfy.seed_for("1358280", "a chibi character eating")
    b = comfy.seed_for("1358280", "a chibi character eating")
    check("same note + same prompt -> same seed", a == b)
    check("15 digits or fewer, non-negative", 0 <= a < 10 ** 15)
    check("different note -> different seed",
          comfy.seed_for("1562350", "a chibi character eating") != a)
    check("changed prompt -> different seed",
          comfy.seed_for("1358280", "a chibi character running") != a)
    r1, r2 = comfy.seed_for("1358280", "a chibi character eating", 1), \
        comfy.seed_for("1358280", "a chibi character eating", 2)
    check("retry moves to a new seed instead of repeating the failure",
          len({a, r1, r2}) == 3)


# ───────────────────────────── image validation ─────────────────────────────
def test_png(tmp: Path) -> None:
    section("image validation")
    good = fake_png(tmp / "good.png")
    ihdr = struct.pack(">I4sII", 13, b"IHDR", 512, 512)
    check("valid PNG accepted, size read", pngutil.read_png_size(good) == (512, 512))
    empty = tmp / "empty.png"
    empty.write_bytes(b"")
    check("zero-byte file rejected", not pngutil.is_valid(empty))
    torn = tmp / "torn.png"
    torn.write_bytes(pngutil.SIGNATURE + ihdr[:6])
    check("truncated file rejected", not pngutil.is_valid(torn))
    notpng = tmp / "x.png"
    notpng.write_bytes(b"<html>not an image at all, but long enough to pass a size check>")
    check("non-PNG rejected", not pngutil.is_valid(notpng))
    check("missing file rejected", not pngutil.is_valid(tmp / "nope.png"))


# ──────────────────────────────── LLM output ────────────────────────────────
def test_llm_parsing() -> None:
    section("LLM output parsing and house-style enforcement")
    check("plain JSON parsed", llm.extract_json('{"scene":"a cat"}')["scene"] == "a cat")
    check("markdown fence tolerated",
          llm.extract_json('```json\n{"scene":"a cat"}\n```')["scene"] == "a cat")
    check("chatty prefix tolerated",
          llm.extract_json('Sure! {"scene":"a cat"} hope that helps')["scene"] == "a cat")
    for bad, why in (("", "empty"), ("no json here", "no object"), ("{oops", "malformed")):
        try:
            llm.extract_json(bad)
            check(f"malformed reply rejected ({why})", False, "no error raised")
        except llm.LLMOutputError:
            check(f"malformed reply rejected ({why})", True)

    scene = llm.sanitise_scene("A chibi character eating, cinematic lighting, 8k, highly detailed")
    check("style-hijacking clauses stripped",
          "cinematic" not in scene and "8k" not in scene and "eating" in scene, scene)
    check("clean scene passes untouched",
          llm.sanitise_scene("A chibi character shivering in a scarf")
          == "A chibi character shivering in a scarf")
    for bad, why in (("A chibi child next to a sign labelled '6+'", "english label"),
                     ("A character holding a placard", "placard"),
                     ("A chibi character with a speech bubble saying こんにちは", "kana speech bubble"),
                     ("A chibi character next to the kanji for water", "kanji"),
                     ("A chibi character holding a card showing 日本", "CJK glyphs"),
                     ("A chibi character beside a large numeral three", "numerals"),
                     ("A chibi character with a speech bubble", "speech bubble not marked empty"),
                     ("A chibi character holding a small bow politely", "ambiguous homograph: bow"),
                     ("A chibi character swinging a bat", "ambiguous homograph: bat"),
                     ("A chibi character holding a letter", "ambiguous homograph: letter"),
                     ("a", "too short"),
                     ("x " * 400, "too long")):
        try:
            llm.sanitise_scene(bad)
            check(f"rejected: {why}", False, "accepted")
        except llm.LLMOutputError:
            check(f"rejected: {why}", True)
    check("a hand sign is still allowed (a blank sign is not written text)",
          "peace sign" in llm.sanitise_scene("A chibi character making a peace sign"))
    check("an explicitly empty speech bubble is allowed",
          "empty speech bubble" in llm.sanitise_scene(
              "A chibi character with an empty speech bubble above their head"))
    check("the house style forbids text in the final prompt",
          "no text" in config.STYLE_SUFFIX and "no letters" in config.STYLE_SUFFIX)

    prompt = llm.compose_prompt("A chibi character eating an apple")
    check("final prompt = scene + the fixed house style",
          prompt.startswith("A chibi character eating an apple") and config.STYLE_SUFFIX in prompt)
    check("cache key changes with the model",
          llm.prompt_config_hash("a") != llm.prompt_config_hash("b"))
    check("cache key changes with the house style",
          llm.prompt_config_hash("a") != llm.prompt_config_hash("a", "different style"))
    check("cache key stable for the same setup",
          llm.prompt_config_hash("a") == llm.prompt_config_hash("a"))


def test_llm_input() -> None:
    section("what the model is actually told")
    note = {
        "expression": "食べる", "reading": "たべる", "pos_primary": "v1",
        "senses": [{"index": 1, "pos_labels": ["Ichidan verb", "transitive verb"],
                    "misc_labels": [], "field_labels": [],
                    "gloss": [{"text": "to eat"}]},
                   {"index": 2, "pos_labels": [], "misc_labels": [], "field_labels": [],
                    "gloss": [{"text": "to live on"}]}],
        "sentences": [{"jpn": "パンを食べる。", "eng": "I eat bread.",
                       "sense_index": 1, "source_tier": 1}],
    }
    msg = llm.build_user_message(note)
    for want in ("食べる", "たべる", "Ichidan verb", "meaning 1: to eat", "meaning 2:", "パンを食べる"):
        check(f"input carries {want!r}", want in msg)
    check("the card's headline sense is marked for the model", "DRAW THIS ONE" in msg)
    check("sense 1 is the one marked", msg.index("DRAW THIS ONE") > msg.index("to eat")
          and msg.index("DRAW THIS ONE") < msg.index("to live on"))
    check("the example is marked as disambiguation only", "do not draw its contents" in msg)
    check("input stays compact", len(msg) < 700, f"{len(msg)} chars")
    check("card senses = the three the deck prints", len(llm.card_senses(note)) == 2)


# ────────────────────────── record store / resume ───────────────────────────
def test_record_store(tmp: Path) -> None:
    section("record store (append-only, last-wins, crash-tolerant)")
    path = tmp / "recs.jsonl"
    store = records.RecordStore(path)
    note = {"jmdict_id": "111", "expression": "出", "reading": "で", "pos_primary": "n"}
    rec = records.new_record(note, 1)
    store.put(rec)
    rec["status"] = records.PROMPT_GENERATED
    rec["prompt"] = "a door"
    store.put(rec)
    store.close()
    check("every write is a new line", len(path.read_text().strip().splitlines()) == 2)

    reloaded = records.RecordStore(path)
    check("last write wins on reload", reloaded.get("111")["status"] == records.PROMPT_GENERATED)
    check("counts reported", reloaded.counts() == {records.PROMPT_GENERATED: 1})

    with open(path, "a", encoding="utf8") as f:      # simulate kill -9 mid-write
        f.write('{"jmdict_id": "222", "sta')
    torn = records.RecordStore(path)
    check("a torn final line does not lose the run", torn.get("111") is not None and len(torn) == 1)
    torn.compact()
    check("compaction leaves one line per note",
          len(path.read_text().strip().splitlines()) == 1)
    check("compaction preserves content",
          records.RecordStore(path).get("111")["prompt"] == "a door")


def test_resume_logic(tmp: Path) -> None:
    section("resume / cache decisions")
    key = llm.prompt_config_hash("test-model")
    base = {"jmdict_id": "1", "status": records.PROMPT_GENERATED, "prompt": "p",
            "prompt_config_hash": key}

    check("no record -> generate", prompt_gen.needs_prompt(None, key, False, False))
    check("valid cached prompt -> skip", not prompt_gen.needs_prompt(base, key, False, False))
    check("--force -> regenerate", prompt_gen.needs_prompt(base, key, True, False))
    check("different model -> stale, regenerate",
          prompt_gen.needs_prompt(base, llm.prompt_config_hash("other"), False, False))
    failed = {**base, "status": records.FAILED, "failed_stage": "prompt", "prompt": None}
    check("failed prompt left alone by default", not prompt_gen.needs_prompt(failed, key, False, False))
    check("failed prompt retried with --retry-failed",
          prompt_gen.needs_prompt(failed, key, False, True))
    check("a complete image is never re-prompted",
          not prompt_gen.needs_prompt({**base, "status": records.COMPLETE}, key, False, False))

    img = fake_png(tmp / "1.png")
    jpg = fake_jpeg(tmp / "1.jpg")
    done = {"jmdict_id": "1", "status": records.COMPLETE, "prompt": "p",
            "image_path": str(img), "media_path": str(jpg)}
    check("complete + both artifacts present -> skip", not comfy_images.needs_image(done, False, False))
    check("complete but PNG deleted -> regenerate",
          comfy_images.needs_image({**done, "image_path": str(tmp / "gone.png")}, False, False))
    check("complete but PNG corrupt -> regenerate",
          comfy_images.needs_image({**done, "image_path": str(tmp / "torn.png")}, False, False))
    lost_jpg = {**done, "media_path": str(tmp / "gone.jpg")}
    check("complete but JPEG deleted -> re-optimize, NOT regenerate",
          needs_jpeg_only := (comfy_images.needs_jpeg(lost_jpg)
                              and not comfy_images.needs_image(lost_jpg, False, False)))
    check("prompt ready -> generate",
          comfy_images.needs_image({**done, "status": records.PROMPT_GENERATED}, False, False))
    check("crashed mid-generation -> retried",
          comfy_images.needs_image({**done, "status": records.GENERATING}, False, False))
    check("no prompt yet -> not this stage's job",
          not comfy_images.needs_image({"jmdict_id": "1", "status": records.PENDING}, False, False))
    imgfail = {**done, "status": records.FAILED, "failed_stage": "image"}
    check("failed image left alone by default", not comfy_images.needs_image(imgfail, False, False))
    check("failed image retried with --retry-failed", comfy_images.needs_image(imgfail, True, False))
    check("--force regenerates a good image", comfy_images.needs_image(done, False, True))

    # Prompt freshness: the image stage must not spend GPU on a prompt written
    # under an older model or house style.
    key = llm.prompt_config_hash("test-model")
    fresh = {"jmdict_id": "1", "status": records.PROMPT_GENERATED, "prompt": "p",
             "prompt_config_hash": key}
    stale = {**fresh, "prompt_config_hash": "older"}
    check("fresh prompt -> generate", comfy_images.needs_image(fresh, False, False, key))
    check("stale prompt -> skipped, not rendered",
          not comfy_images.needs_image(stale, False, False, key))
    check("stale prompt is reported as stale", comfy_images.is_stale(stale, key)
          and not comfy_images.is_stale(fresh, key))
    check("--ignore-stale-prompts renders it anyway",
          comfy_images.needs_image(stale, False, False, None))
    check("a completed image is not re-rendered just because the prompt moved on",
          not comfy_images.needs_image({**done, "prompt_config_hash": "older"}, False, False, key))


# ─────────────────────────── JPEG optimization ──────────────────────────────
def test_jpeg(tmp: Path) -> None:
    section("optimized JPEG media")
    check("ImageMagick is available", optimize.magick_available(),
          "install imagemagick to ship optimized media")
    if not optimize.magick_available():
        return
    src = tmp / "src.png"
    # a real PNG with actual content, so the conversion has something to do
    import subprocess
    subprocess.run([config.MAGICK_BIN, "-size", "512x512", "xc:white",
                    "-fill", "red", "-draw", "circle 256,256 256,120",
                    str(src)], check=True, capture_output=True)
    dest = tmp / "out.jpg"
    got = optimize.to_jpeg(src, dest, 95)
    check("JPEG produced", dest.exists() and got["media_bytes"] > 0)
    check("JPEG is a valid JPEG (SOI + EOI)", optimize.is_jpeg(dest))
    check("dimensions preserved", optimize.jpeg_size(dest) == pngutil.read_png_size(src))
    check("digests recorded for both artifacts",
          len(got["source_sha256"]) == 64 and len(got["media_sha256"]) == 64)
    check("a PNG is not mistaken for a JPEG", not optimize.is_jpeg(src))
    truncated = tmp / "cut.jpg"
    truncated.write_bytes(dest.read_bytes()[:len(dest.read_bytes()) // 2])
    check("a truncated JPEG is rejected", not optimize.is_jpeg(truncated))
    try:
        optimize.to_jpeg(tmp / "nope.png", tmp / "x.jpg")
        check("missing source rejected", False, "no error")
    except optimize.OptimizeError:
        check("missing source rejected", True)
    check("media filename is the jmdict_id-keyed .jpg",
          config.media_filename("1358280") == "jpvocab-1358280.jpg")
    check("media file lives under the media dir, PNG under the image dir",
          config.media_path("1358280").parent == Path(config.MEDIA_DIR)
          and config.image_path("1358280").parent == Path(config.IMAGE_DIR))
    check("on-disk JPEG name == the Anki media name",
          config.media_path("1358280").name == config.media_filename("1358280"))


# ───────────────────────── deferred-not-imageable ───────────────────────────
def test_selection(tmp: Path) -> None:
    section("selection: which notes spend the image budget")
    for pos in ("suf", "pref", "conj", "n-suf", "n-pref"):
        check(f"{pos} is deferred statically",
              selection.static_defer_reason({"pos_primary": pos}) == f"pos:{pos}")
    for pos in ("n", "v1", "adj-i", "adv", "pn", "adj-pn", "ctr", "num"):
        check(f"{pos} keeps its slot",
              selection.static_defer_reason({"pos_primary": pos}) is None)
    check("non_imageable defers",
          selection.dynamic_defer_reason("non_imageable") == "llm:non_imageable")
    check("difficult does NOT defer (a difficult picture is still a picture)",
          selection.dynamic_defer_reason("difficult") is None)
    check("imageable does not defer", selection.dynamic_defer_reason("imageable") is None)

    # A budget that flows: deferring frees the slot for the next note.
    curated = tmp / "curated.jsonl"
    notes = []
    for i in range(1, 9):
        pos = "conj" if i in (2, 4) else "n"
        notes.append({"jmdict_id": str(1000 + i), "curated_rank": i,
                      "expression": f"w{i}", "reading": f"r{i}", "pos_primary": pos,
                      "primary_gloss": "x", "freq_position": i})
    curated.write_text("\n".join(json.dumps(n, ensure_ascii=False) for n in notes),
                       encoding="utf8")
    store = records.RecordStore(tmp / "sel.jsonl")
    p = selection.plan(curated, store, 4)
    ranks = [r for r, _ in p["accepted"]]
    check("deferred notes do not consume a slot", ranks == [1, 3, 5, 6], str(ranks))
    check("the budget is filled by scanning further down", len(p["accepted"]) == 4)
    check("deferral is reported", len(p["deferred"]) == 2)
    check("selection never exceeds the limit", len(p["accepted"]) <= 4)
    check("curated ordering is preserved", ranks == sorted(ranks))

    # A completed image keeps its prompt: the seed was derived from it.
    rec = records.new_record(notes[0], 1)
    rec.update({"status": records.COMPLETE, "prompt": "p", "prompt_config_hash": "old"})
    store.put(rec)
    p2 = selection.plan(curated, store, 4, cache_key="new")
    check("a completed image is not re-prompted when the style moves on",
          all(n["jmdict_id"] != "1001" for _, n in p2["todo"]))
    check("it still holds its slot", any(n["jmdict_id"] == "1001" for _, n in p2["accepted"]))
    store.close()


# ────────────────────────────── curation / deck ──────────────────────────────
def test_curation_matches_deck(sample: int = 2000) -> None:
    section(f"curated snapshot == what gen_deck.py would build (first {sample:,})")
    curated = Path(config.CURATED_JSONL)
    if not curated.exists():
        check("curated snapshot exists", False, "run curate.py first")
        return
    cfg = filters.FilterConfig()
    cfg.common_jpdb, cfg.common_bccwj = filters.build_common_rank_index(str(config.NOTES_JSONL))
    cfg.alias_groups = filters.build_alias_index(str(config.NOTES_JSONL))
    expected = [(n["jmdict_id"], n["expression"], n["reading"])
                for _, n in curation.iter_curated(config.NOTES_JSONL, cfg, sample)]
    got = []
    with open(curated, encoding="utf8") as f:
        for i, line in enumerate(f):
            if i >= sample:
                break
            n = json.loads(line)
            got.append((n["jmdict_id"], n["expression"], n["reading"]))
    check("same notes, same order, same display forms", expected == got)

    with open(curated, encoding="utf8") as f:
        first = json.loads(f.readline())
    check("snapshot is recognised as pre-curated", gen_deck.is_precurated(str(curated)))
    check("rank starts at 1", first["curated_rank"] == 1)
    check("image_eligible flag present", "image_eligible" in first)


def test_enriched_contract() -> None:
    section("enriched JSONL is a superset of the curated note")
    path = Path(config.ENRICHED_JSONL)
    if not path.exists():
        check("enriched file exists", False, "run enrich.py first")
        return
    with_image = without = None
    ranks = []
    with open(path, encoding="utf8") as f:
        for i, line in enumerate(f):
            n = json.loads(line)
            if i < 200:
                ranks.append(n["curated_rank"])
            if with_image is None and n["image_status"] == "complete":
                with_image = n
            # v4 reorders the deck, so a word past the limit can still own an image
            # from the old order (enrich.py keeps it); the deferral case to check
            # is a past-the-limit note that has none.
            if (without is None and n["curated_rank"] > config.IMAGE_GENERATION_LIMIT
                    and n["image_status"] != "complete"):
                without = n
            if with_image and without and len(ranks) >= 200:
                break
    check("curated order preserved", ranks == sorted(ranks) and ranks[0] == 1)
    if with_image:
        for field in ("jmdict_id", "expression", "reading", "furigana_html", "senses",
                      "pos_primary", "jlpt", "freq_position", "is_common", "pitch",
                      "sentences", "alt_forms", "tags_raw"):
            check(f"note with image keeps {field}", field in with_image)
        check("image fields populated",
              with_image["image_prompt"] and with_image["image_path"]
              and with_image["image_seed"] and with_image["image_media"])
        check("the deck points at the optimized JPEG",
              str(with_image["image_path"]).endswith(".jpg")
              and optimize.is_jpeg(with_image["image_path"]))
        check("the generation source PNG is recorded and still valid",
              with_image.get("image_source_path")
              and pngutil.is_valid(with_image["image_source_path"]))
        check("semantic metadata carried into the deck contract",
              with_image.get("image_imageability") in ("imageable", "difficult", "non_imageable")
              and with_image.get("image_category"))
        check("house style is in the final prompt",
              config.STYLE_SUFFIX in with_image["image_prompt"])
        check("the prompt sent to ComfyUI carries no reasoning",
              "imageability" not in with_image["image_prompt"]
              and "confusable" not in with_image["image_prompt"])
    if without:
        check("note past the limit is deferred, not failed",
              without["image_status"] == records.PENDING)
        check("deferred note has null image fields",
              without["image_prompt"] is None and without["image_path"] is None
              and without["image_seed"] is None and without["image_media"] is None)
        check("deferred note is still a full deck note",
              bool(without.get("senses")) and "freq_position" in without)


def test_deck_fields() -> None:
    section("deck rendering with and without an image")
    note = {
        "jmdict_id": "1", "expression": "食べる", "reading": "たべる", "is_kana_only": False,
        "furigana_html": "<ruby>食<rt>た</rt></ruby>べる", "freq_position": 130,
        "pos_primary": "v1",
        "senses": [{"index": 1, "pos": ["v1"], "pos_labels": ["Ichidan verb"], "misc": [],
                    "misc_labels": [], "field": [], "field_labels": [], "info": [],
                    "gloss": [{"text": "to eat"}]}],
        "sentence_count": 0, "sentences": [], "pitch": [2], "is_common": True,
        "jlpt": 5, "alt_forms": [], "alt_readings": [], "tags_raw": [],
        "image_status": "complete", "image_media": "jpvocab-1.jpg",
        "image_path": "out/media/jpvocab-1.jpg", "image_prompt": "x", "image_seed": 1,
    }
    fields = gen_deck.build_fields(note)
    check("field count matches FIELD_ORDER", len(fields) == len(gen_deck.FIELD_ORDER) == 20)
    check("the verb badge is English with the group underneath",
          "Ichidan" in fields["VerbBadge"] and "group 2" in fields["VerbBadge"],
          fields["VerbBadge"])
    check("a verb carries no adjective badge", fields["AdjBadge"] == "")
    check("a verb is tagged with its group", "verb::group2" in gen_deck.note_tags(note))

    adj = {**note, "expression": "静か", "reading": "しずか", "pos_primary": "adj-na",
           "furigana_html": "<ruby>静<rt>しず</rt></ruby>か",
           "senses": [{"index": 1, "pos": ["adj-na"], "pos_labels": ["na-adjective"],
                       "misc": [], "misc_labels": [], "field": [], "field_labels": [],
                       "info": [], "gloss": [{"text": "quiet"}]}]}
    adj.pop("verb", None); adj.pop("adjective", None)
    af = gen_deck.build_fields(adj)
    check("an adjective gets a na-adj badge", "na-adj" in af["AdjBadge"], af["AdjBadge"])
    check("an adjective carries no verb badge or forms",
          af["VerbBadge"] == "" and af["VerbFormsHTML"] == "")
    check("an adjective is tagged with its type", "na-adj" in gen_deck.note_tags(adj))
    check("the two badges are mutually exclusive on every real note",
          not (af["AdjBadge"] and af["VerbBadge"]))
    check("ImageHTML uses a bare media filename, not a path",
          'src="jpvocab-1.jpg"' in fields["ImageHTML"])
    check("existing fields still populated",
          all(fields[k] for k in ("Sort", "Expression", "Reading", "Furigana",
                                  "MeaningPrompt", "PosHint", "MeaningHTML",
                                  "MetaHTML", "PitchHTML")))
    check("note with image gets the has-image tag", "has-image" in gen_deck.note_tags(note))

    bare = {**note, "image_status": "pending", "image_media": None, "image_path": None}
    fields2 = gen_deck.build_fields(bare)
    check("note without an image renders an empty ImageHTML", fields2["ImageHTML"] == "")
    check("everything else is unchanged without an image",
          all(fields2[k] == fields[k] for k in fields if k != "ImageHTML"))
    check("no has-image tag when there is no image", "has-image" not in gen_deck.note_tags(bare))

    back = (Path(__file__).resolve().parent / "templates" / "back.html").read_text(encoding="utf8")
    check("back template guards the image with a conditional section",
          "{{#ImageHTML}}" in back and "{{/ImageHTML}}" in back)
    for tpl in ("reading_front.html", "meaning_front.html"):
        body = (Path(__file__).resolve().parent / "templates" / tpl).read_text(encoding="utf8")
        check(f"{tpl} does not leak the answer image", "ImageHTML" not in body)


# ────────────────── ruby alignment / verbs / annotation (v2) ─────────────────
def test_ruby() -> None:
    section("furigana alignment")
    cases = [
        ("食べる", "たべる", "<ruby>食<rt>た</rt></ruby>べる"),
        ("引き分け", "ひきわけ", "<ruby>引<rt>ひ</rt></ruby>き<ruby>分<rt>わ</rt></ruby>け"),
        ("取っ手", "とって", "<ruby>取<rt>と</rt></ruby>っ<ruby>手<rt>て</rt></ruby>"),
        ("お茶", "おちゃ", "お<ruby>茶<rt>ちゃ</rt></ruby>"),
        ("学校", "がっこう", "<ruby>学校<rt>がっこう</rt></ruby>"),
        ("行っ", "イッ", "<ruby>行<rt>い</rt></ruby>っ"),          # katakana reading
        ("用いる", "もちいる", "<ruby>用<rt>もち</rt></ruby>いる"),   # anchor also inside
        ("老い", "おい", "<ruby>老<rt>お</rt></ruby>い"),           # ...and one char of it
    ]
    for surface, reading, want in cases:
        got = japanese.ruby_html(surface, reading)
        check(f"{surface} / {reading}", got == want, got)
    check("kana-only word gets no ruby", japanese.ruby_html("する", "する") == "する")
    check("katakana spelled as itself gets no ruby",
          japanese.ruby_html("コーヒー", "コーヒー") == "コーヒー")
    check("empty reading is left alone", japanese.ruby_html("。", "") == "。")
    check("impossible alignment falls back to whole-word ruby",
          japanese.ruby_html("食べる", "ぜんぜんちがう")
          == "<ruby>食べる<rt>ぜんぜんちがう</rt></ruby>")
    check("ruby escapes its input", "&lt;" in japanese.ruby_html("<b>", "x"))
    # The property that matters most: stripping the markup must give the source
    # back. A sentence that renders as anything but itself is a corrupt card.
    for surface, reading, _ in cases:
        plain = re.sub(r"<[^>]+>", "", re.sub(r"<rt>.*?</rt>", "",
                                              japanese.ruby_html(surface, reading)))
        check(f"{surface} round-trips through its ruby", plain == surface, plain)


def test_verbs() -> None:
    section("verb group and ます form")

    def note(expr, reading, pos):
        return {"expression": expr, "reading": reading, "pos_primary": pos[0],
                "senses": [{"pos": list(pos)}]}

    cases = [
        ("食べる", "たべる", ["v1"], 2, "食べます", "たべます"),
        ("話す", "はなす", ["v5s"], 1, "話します", "はなします"),
        ("書く", "かく", ["v5k"], 1, "書きます", "かきます"),
        ("行く", "いく", ["v5k-s"], 1, "行きます", "いきます"),
        ("買う", "かう", ["v5u"], 1, "買います", "かいます"),
        ("待つ", "まつ", ["v5t"], 1, "待ちます", "まちます"),
        ("死ぬ", "しぬ", ["v5n"], 1, "死にます", "しにます"),
        ("遊ぶ", "あそぶ", ["v5b"], 1, "遊びます", "あそびます"),
        ("読む", "よむ", ["v5m"], 1, "読みます", "よみます"),
        ("泳ぐ", "およぐ", ["v5g"], 1, "泳ぎます", "およぎます"),
        ("入る", "はいる", ["v5r"], 1, "入ります", "はいります"),
        ("ある", "ある", ["v5r-i"], 1, "あります", "あります"),
        ("いらっしゃる", "いらっしゃる", ["v5aru"], 1, "いらっしゃいます", "いらっしゃいます"),
        ("来る", "くる", ["vk"], 3, "来ます", "きます"),          # the reading is irregular
        ("する", "する", ["vs-i"], 3, "します", "します"),
        ("察する", "さっする", ["vs-s"], 3, "察します", "さっします"),
        ("論ずる", "ろんずる", ["vz"], 3, "論じます", "ろんじます"),
        ("愛す", "あいす", ["v5s", "vs-c"], 1, "愛します", "あいします"),  # vs-c is history
    ]
    for expr, reading, pos, group, masu, masu_r in cases:
        v = verbs.verb_info(note(expr, reading, pos))
        ok = v and v["group"] == group and v["masu"] == masu and v["masu_reading"] == masu_r
        check(f"{expr} -> G{group} {masu}", bool(ok),
              f"{v['group'] if v else None}/{v['masu'] if v else None}")

    check("badge labels are English, not a bare group number",
          [verbs.GROUPS[g]["label"] for g in (1, 2, 3)]
          == ["Godan", "Ichidan", "Exception/special"])
    check("each group names its number underneath",
          [verbs.GROUPS[g]["sub"] for g in (1, 2, 3)] == ["group 1", "group 2", "group 3"])
    check("a noun is not a verb", verbs.verb_info(note("勉強", "べんきょう", ["n", "vs"])) is None)
    check("a classical verb yields no forms",
          verbs.verb_info(note("見ゆ", "みゆ", ["v2y-s"])) is None)
    check("transitivity alone is not a conjugation class",
          verbs.classify({"vt", "vi"}) is None)
    suru_noun = verbs.verb_info(note("びっくり", "びっくり", ["vs"]))
    check("a vs-primary entry cites the する form",
          suru_noun and suru_noun["dictionary"] == "びっくりする"
          and suru_noun["masu"] == "びっくりします")
    check("ます form carries its own furigana",
          verbs.verb_info(note("書く", "かく", ["v5k"]))["masu_ruby"]
          == "<ruby>書<rt>か</rt></ruby>きます")


def test_adjectives() -> None:
    section("adjective type")

    def note(expr, pos):
        return {"expression": expr, "reading": expr, "pos_primary": pos[0],
                "senses": [{"pos": list(pos)}]}

    for expr, pos, want in [
        ("高い", ["adj-i"], "i-adj"),
        ("いい", ["adj-ix"], "i-adj"),                 # the よい/いい irregular
        ("静か", ["adj-na"], "na-adj"),
        ("有名", ["adj-na", "adj-no"], "na-adj"),      # also a の-noun; still na
    ]:
        a = adjectives.adj_info(note(expr, pos))
        check(f"{expr} -> {want}", a and a["key"] == want, str(a))

    for expr, pos in [("最高", ["adj-no"]), ("この", ["adj-pn"]),
                      ("堂々", ["adj-t"]), ("主要", ["adj-f"])]:
        check(f"{expr} ({pos[0]}) is not an i/na adjective",
              adjectives.adj_info(note(expr, pos)) is None)

    check("a noun that also works as na-adj gets no badge",
          adjectives.adj_info({"expression": "元気", "reading": "げんき",
                               "pos_primary": "n",
                               "senses": [{"pos": ["n", "adj-na"]}]}) is None)
    check("a verb is not an adjective",
          adjectives.adj_info(note("食べる", ["v1"])) is None)
    # The template renders both badges into one corner; if a note could carry
    # both they would sit on top of each other.
    both = [w for w in ("adj-i", "adj-na", "v1", "v5k")
            if adjectives.classify({w}) and verbs.classify({w})]
    check("no POS code classifies as both a verb and an adjective", not both, str(both))


def test_annotation() -> None:
    section("note annotation")
    n = {"expression": "書く", "reading": "かく", "pos_primary": "v5k",
         "senses": [{"pos": ["v5k"]}],
         "sentences": [{"jpn": "手紙を書く。", "eng": "I write a letter."}]}
    annotate.annotate(n)
    check("verb data is added", n["verb"] and n["verb"]["group"] == 1)
    check("sentence furigana is added", "furigana_html" in n["sentences"][0])
    check("is_annotated agrees", annotate.is_annotated(n))

    marked = dict(n)
    marked["verb"] = {"sentinel": True}
    annotate.ensure(marked)
    check("annotation is idempotent", marked["verb"] == {"sentinel": True})

    # A stored field from an older card design must not survive into a new deck.
    old = dict(n)
    old["verb"] = {"sentinel": True}
    old["annotation_version"] = annotate.ANNOTATION_VERSION - 1
    check("a stale snapshot is not considered annotated", not annotate.is_annotated(old))
    annotate.ensure(old)
    check("a stale snapshot is re-derived, not kept",
          old["verb"] != {"sentinel": True} and old["verb"]["group"] == 1)
    check("re-derivation stamps the current version",
          old["annotation_version"] == annotate.ANNOTATION_VERSION)

    bare = {"expression": "犬", "reading": "いぬ", "pos_primary": "n",
            "senses": [{"pos": ["n"]}], "sentences": []}
    annotate.annotate(bare)
    check("a non-verb annotates to a null verb field", bare["verb"] is None)

    section("headword ruby repair")
    good = {"expression": "五月雨", "reading": "さみだれ",
            "furigana_html": "<ruby>五<rt>さ</rt></ruby><ruby>月雨<rt>みだれ</rt></ruby>"}
    check("a ruby that agrees with the reading is left alone",
          not annotate.fix_headword_furigana(good))
    kata = {"expression": "来る", "reading": "くる",
            "furigana_html": "<ruby>来<rt>ク</rt></ruby>る"}
    annotate.fix_headword_furigana(kata)
    check("katakana ruby over a hiragana reading is rewritten",
          kata["furigana_html"] == "<ruby>来<rt>く</rt></ruby>る", kata["furigana_html"])
    stacked = {"expression": "昭和", "reading": "しょうわ",
               "furigana_html": "<ruby>昭<rt>しょうわ</rt></ruby>和"}
    annotate.fix_headword_furigana(stacked)
    check("a reading stacked on the wrong kanji is rewritten",
          stacked["furigana_html"] == "<ruby>昭和<rt>しょうわ</rt></ruby>",
          stacked["furigana_html"])
    zero = {"expression": "０", "reading": "ゼロ", "furigana_html": "０"}
    annotate.fix_headword_furigana(zero)
    check("a katakana reading keeps its script",
          zero["furigana_html"] == "<ruby>０<rt>ゼロ</rt></ruby>", zero["furigana_html"])
    kana_only = {"expression": "する", "reading": "する", "furigana_html": "する"}
    check("a kana headword needs no repair",
          not annotate.fix_headword_furigana(kana_only))
    section("note annotation (cont.)")
    check("is_annotated is false before annotating",
          not annotate.is_annotated({"expression": "x", "sentences": []}))

    furi = japanese.shared()
    if furi.available:
        html_out = furi.sentence("彼は貴族の出である。")
        plain = re.sub(r"<[^>]+>", "", re.sub(r"<rt>.*?</rt>", "", html_out))
        check("a tagged sentence round-trips to its source",
              plain == "彼は貴族の出である。", plain)
        check("the compound repair fixes お母さん",
              "かあ" in furi.sentence("お母さんが来た。"),
              furi.sentence("お母さんが来た。"))
        check("a reading UniDic gets right is left alone",
              "きょう" in furi.sentence("今日は暑い。"), furi.sentence("今日は暑い。"))
    else:
        check("MeCab unavailable — sentence furigana degrades to plain text",
              furi.sentence("彼は") == "彼は")


def test_back_template() -> None:
    section("v2 answer layout")
    tpl_dir = Path(__file__).resolve().parent / "templates"
    back = (tpl_dir / "back.html").read_text(encoding="utf8")
    css = (tpl_dir / "style.css").read_text(encoding="utf8")

    for field in ("PrimaryMeaning", "SentenceMainHTML"):
        check(f"the default view shows {field}", "{{" + field + "}}" in back)
    check("the verb badge is conditional", "{{#VerbBadge}}" in back)
    check("the adjective badge is conditional", "{{#AdjBadge}}" in back)
    check("the verb forms are conditional", "{{#VerbFormsHTML}}" in back)
    check("either badge reserves room at the top of the card",
          "{{#VerbBadge}} has-badge{{/VerbBadge}}{{#AdjBadge}} has-badge{{/AdjBadge}}" in back)
    check("both badges share one corner slot",
          ".wclass {" in css and "position: absolute" in css.split(".wclass {")[1][:200])
    for cls in ("vgroup-1", "vgroup-2", "vgroup-3", "adj-i-adj", "adj-na-adj"):
        check(f"{cls} has its own colour", f".{cls} {{" in css)
    check("everything else is behind the Details disclosure",
          all(back.index("<details class=\"more\">") < back.index("{{" + f + "}}")
              for f in ("MeaningHTML", "MetaHTML", "AltFormsHTML", "SentencesHTML")))
    check("the reading line no longer carries the pitch diagram",
          "{{Reading}}{{PitchHTML}}" not in back)
    check("the furigana checkbox is present with the id the label targets",
          f'id="{gen_deck.FURI_TOGGLE_ID}"' in back)
    check("sentence ruby is hidden by default", ".sentence rt {" in css
          and "visibility: hidden" in css.split(".sentence rt {")[1][:200])
    check("the toggle reveals it", ".furi-cb:checked ~ * .sentence rt" in css)
    for tpl in ("reading_front.html", "meaning_front.html"):
        body = (tpl_dir / tpl).read_text(encoding="utf8")
        leaked = [f for f in ("PrimaryMeaning", "SentenceMainHTML", "VerbFormsHTML",
                              "VerbBadge", "MeaningHTML") if f in body]
        check(f"{tpl} does not leak answer-side fields", not leaked, str(leaked))


# ──────────────────────────────── live checks ───────────────────────────────
def test_live() -> None:
    section("live services")
    import services
    check("LM Studio server reachable", services.lms_server_up(config.LLM_ENDPOINT))
    loaded = services.lms_loaded()
    print(f"       loaded models: {loaded or '(none)'}")
    print(f"       VRAM in use  : {services.vram_used_mib()} MiB")
    print(f"       free RAM     : {services.free_ram_gib():.1f} GiB")
    up = services.comfy_up(config.COMFY_HOST)
    print(f"       ComfyUI up   : {up}")
    if up:
        client = comfy.ComfyClient(config.COMFY_HOST)
        dev = (client.system_stats().get("devices") or [{}])[0]
        check("ComfyUI is on the NVIDIA GPU", "NVIDIA" in str(dev.get("name", "")),
              str(dev.get("name")))


def main() -> int:
    ap = argparse.ArgumentParser(description="Test the vocabulary-image pipeline.")
    ap.add_argument("--live", action="store_true", help="also check the running services")
    ap.add_argument("--sample", type=int, default=2000,
                    help="how many notes to re-curate for the equivalence test")
    args = ap.parse_args()

    tmp = Path(tempfile.mkdtemp(prefix="jpvocab_test_"))
    try:
        test_workflow()
        test_seeds()
        test_png(tmp)
        test_jpeg(tmp)
        test_llm_parsing()
        test_llm_input()
        test_record_store(tmp)
        test_resume_logic(tmp)
        test_selection(tmp)
        test_curation_matches_deck(args.sample)
        test_enriched_contract()
        test_ruby()
        test_verbs()
        test_adjectives()
        test_annotation()
        test_deck_fields()
        test_back_template()
        if args.live:
            test_live()
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    failed = _results.count(False)
    print(f"\n{'═' * 64}\n  {len(_results) - failed}/{len(_results)} checks passed"
          + (f", {failed} FAILED" if failed else "") + f"\n{'═' * 64}")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
