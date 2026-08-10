#!/usr/bin/env python3
"""jpvocab — one command, the whole production pipeline, unattended.

    python run.py                 # run (or resume) everything
    python run.py --dry-run       # show the selection and stop
    python run.py --status        # where things stand, change nothing

Runs the five stages in the only order that is safe on this machine, and is
safe to interrupt at any point: re-running the same command picks up exactly
where it stopped. Nothing valid is ever regenerated — not a prompt, not an
image, not a JPEG.

    1  select    which curated notes spend the image budget
    2  prompts   local LLM only, ComfyUI stopped
    3  images    ComfyUI only, the LLM unloaded  (+ JPEG q95)
    4  enrich    merge records into the deck's data contract
    5  deck      build the .apkg, then validate it

This is an orchestrator. All of the real work lives in phase2/ — nothing here
reimplements it.

To pause: `touch /tmp/jpvocab.stop`. The current note finishes, state is saved,
the run exits cleanly. Delete the file and run this again to continue.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
PHASE2 = ROOT / "phase2"
sys.path.insert(0, str(PHASE2))

VENV_PY = PHASE2 / ".venv" / "bin" / "python"
PY = str(VENV_PY) if VENV_PY.exists() else sys.executable

import config          # noqa: E402
import records         # noqa: E402
import selection       # noqa: E402
import services        # noqa: E402

STOP_FILE = Path(os.environ.get("JPVOCAB_STOP_FILE", "/tmp/jpvocab.stop"))
COMFY_DIR = Path(os.environ.get("JPVOCAB_COMFY_DIR", str(Path.home() / "AI" / "ComfyUI")))

# ComfyUI pins ~9.5 GiB of host RAM; the prompt model wants ~6 GiB of VRAM.
RAM_FOR_PROMPTS = 8.0
RAM_FOR_IMAGES = 11.0


def hr(title: str = "") -> None:
    print(f"\n{'=' * 74}" + (f"\n  {title}\n{'=' * 74}" if title else ""), flush=True)


def stage(n: int, title: str) -> None:
    print(f"\n─── STAGE {n}/5 — {title} " + "─" * max(0, 48 - len(title)), flush=True)


def stopping() -> bool:
    if STOP_FILE.exists():
        print(f"\nstop file {STOP_FILE} present — stopping cleanly. "
              f"Delete it and re-run to continue.")
        return True
    return False


def sh(script: str, *args: str) -> int:
    """Run a phase2 script, streaming its output."""
    cmd = [PY, str(PHASE2 / script), *args]
    print(f"$ {script} {' '.join(args)}", flush=True)
    return subprocess.run(cmd, cwd=str(PHASE2)).returncode


def load_plan(limit: int) -> tuple:
    """The current selection, computed from the record store."""
    import llm
    store = records.RecordStore(config.RECORDS_JSONL)
    store.close()
    key = llm.prompt_config_hash(config.LLM_MODEL)
    p = selection.plan(config.CURATED_JSONL, store, limit, key)
    return store, p


def curated_total() -> int:
    path = Path(config.CURATED_JSONL)
    if not path.exists():
        return 0
    with open(path, "rb") as f:
        return sum(1 for _ in f)


def print_selection(limit: int, examples: bool = True) -> dict:
    store, p = load_plan(limit)
    total = curated_total()
    print()
    for line in selection.summary_lines(p, total):
        print(f"  {line}")
    if examples and p["deferred"]:
        print("\n  deferred examples:")
        for line in selection.defer_examples(p, 12):
            print(line)
    acc = p["accepted"]
    if acc:
        first = ", ".join(f"{n['expression']}({n['jmdict_id']})" for _, n in acc[:5])
        last = ", ".join(f"{n['expression']}({n['jmdict_id']})" for _, n in acc[-5:])
        print(f"\n  first selected : {first}")
        print(f"  last selected  : {last}")
    counts = store.counts()
    done_imgs = counts.get(records.COMPLETE, 0)
    print(f"\n  record states  : {counts or '{}'}")
    print(f"  images done    : {done_imgs:,} / {len(acc):,}")
    if len(acc) > limit:
        print(f"  ERROR: selection {len(acc)} exceeds the limit {limit}", file=sys.stderr)
    return {"plan": p, "store": store, "counts": counts,
            "target": len(acc), "deferred": len(p["deferred"]),
            "curated": total, "images_done": done_imgs}


# ──────────────────────────────── stages ────────────────────────────────────
def snapshot_is_annotated() -> bool:
    """Does the curated snapshot carry the derived data the cards need?

    A snapshot written before verb forms and sentence furigana existed is still
    a valid selection, so nothing else notices it is stale — the deck would just
    quietly build without them. Checking the first note is enough: annotate.py
    writes the whole file or none of it."""
    path = Path(config.CURATED_JSONL)
    if not path.exists():
        return False
    with open(path, encoding="utf8") as f:
        for line in f:
            if line.strip():
                import annotate
                return annotate.is_annotated(json.loads(line))
    return False


def stage_select(limit: int) -> dict:
    stage(1, "selection")
    if not Path(config.CURATED_JSONL).exists():
        print("  curated snapshot missing — building it")
        if sh("curate.py", "--image-limit", str(limit)) != 0:
            raise SystemExit("curate.py failed")
    elif not snapshot_is_annotated():
        # Additive and idempotent, and it leaves curated_rank untouched — the
        # image records are keyed to that ordering, so re-curating instead
        # would risk moving words the 10,000 images are already attached to.
        print("  curated snapshot predates verb/furigana annotation — adding it")
        if sh("annotate.py", "--input", str(config.CURATED_JSONL),
              "--output", str(config.CURATED_JSONL)) != 0:
            raise SystemExit("annotate.py failed")
    return print_selection(limit)


def stage_prompts(limit: int, retry_failed: bool) -> int:
    stage(2, "image prompts (local LLM)")
    if services.comfy_up():
        print("  stopping ComfyUI so it does not hold RAM while the LLM works")
        services.comfy_stop()
        time.sleep(3)
    free = services.free_ram_gib()
    print(f"  free RAM: {free:.1f} GiB")
    if free < RAM_FOR_PROMPTS:
        print(f"  not enough RAM for the prompt model (need ~{RAM_FOR_PROMPTS} GiB). "
              f"Stopping cleanly; state is resumable.", file=sys.stderr)
        return 2

    services.lms_server_start(config.LLM_ENDPOINT)
    if config.LLM_MODEL not in services.lms_loaded():
        loaded = services.lms_loaded()
        if loaded:
            services.lms_unload_all()
        print(f"  loading {config.LLM_MODEL}...")
        took = services.lms_load(config.LLM_MODEL, "max", 4096)
        print(f"  loaded in {took:.1f}s | VRAM {services.vram_used_mib()} MiB")
    else:
        print(f"  {config.LLM_MODEL} already loaded | VRAM {services.vram_used_mib()} MiB")

    args = ["--image-limit", str(limit), "--stop-file", str(STOP_FILE)]
    if retry_failed:
        args.append("--retry-failed")
    rc = sh("prompt_gen.py", *args)
    return 0 if rc in (0, 1) else rc


def stage_images(retry_failed: bool) -> int:
    stage(3, "images (ComfyUI / Krea 2) + JPEG q95")
    loaded = services.lms_loaded()
    if loaded:
        print(f"  unloading {', '.join(loaded)} to free VRAM for ComfyUI")
        services.lms_unload_all()
        time.sleep(2)
    print(f"  VRAM before ComfyUI: {services.vram_used_mib()} MiB")
    free = services.free_ram_gib()
    print(f"  free RAM: {free:.1f} GiB")
    if free < RAM_FOR_IMAGES:
        print(f"  not enough RAM for ComfyUI (it pins ~9.5 GiB). "
              f"Stopping cleanly; state is resumable.", file=sys.stderr)
        return 2

    try:
        services.comfy_start(COMFY_DIR, config.COMFY_HOST)
    except services.ServiceError as e:
        print(f"  {e}", file=sys.stderr)
        return 2
    print(f"  ComfyUI up at {config.COMFY_HOST}")

    args = ["--stop-file", str(STOP_FILE)]
    if retry_failed:
        args.append("--retry-failed")
    rc = sh("comfy_images.py", *args)
    print("  stopping ComfyUI (it holds ~9.5 GiB of pinned RAM while up)")
    services.comfy_stop()
    return 0 if rc in (0, 1) else rc


def stage_enrich(limit: int) -> int:
    stage(4, "enrich")
    return sh("enrich.py", "--image-limit", str(limit))


def stage_deck(exam: bool) -> int:
    stage(5, "Anki deck")
    return sh("gen_deck.py", *(["--n3-exam"] if exam else []))


# ─────────────────────────────── validation ─────────────────────────────────
def validate() -> dict:
    """Re-check the built deck: media integrity, references, required fields."""
    import sqlite3, tempfile, zipfile, shutil, re
    apkg = Path(config.APKG_PATH)
    out = {"ok": False}
    if not apkg.exists():
        print("  no .apkg to validate", file=sys.stderr)
        return out
    tmp = tempfile.mkdtemp()
    try:
        with zipfile.ZipFile(apkg) as z:
            z.extractall(tmp)
        media = json.load(open(os.path.join(tmp, "media")))
        bad_jpeg = pngs = 0
        for k, v in media.items():
            data = open(os.path.join(tmp, k), "rb").read()
            if not (data[:3] == b"\xff\xd8\xff" and data[-2:] == b"\xff\xd9"):
                bad_jpeg += 1
            if data[:8] == bytes([0x89]) + b"PNG\r\n" + bytes([0x1a]) + b"\n":
                pngs += 1
        db = sqlite3.connect(os.path.join(tmp, "collection.anki2"))
        c = db.cursor()
        refs = set()
        empties = 0
        model = list(json.loads(c.execute("SELECT models FROM col").fetchone()[0]).values())[0]
        idx = {f["name"]: i for i, f in enumerate(model["flds"])}
        required = ("Expression", "Reading", "Furigana", "MeaningPrompt", "MeaningHTML",
                    "PrimaryMeaning", "SentenceMainHTML")
        for (flds,) in c.execute("SELECT flds FROM notes"):
            parts = flds.split("\x1f")
            refs.update(re.findall(r'<img src="([^"]+)"', flds))
            if any(not parts[idx[k]] for k in required):
                empties += 1
        notes = c.execute("SELECT count(*) FROM notes").fetchone()[0]
        cards = c.execute("SELECT count(*) FROM cards").fetchone()[0]
        db.close()
        broken = refs - set(media.values())
        orphan = set(media.values()) - refs
        out = {
            "ok": not (bad_jpeg or pngs or broken or orphan or empties),
            "media": len(media), "bad_jpeg": bad_jpeg, "png_in_media": pngs,
            "refs": len(refs), "broken": len(broken), "orphan": len(orphan),
            "notes": notes, "cards": cards, "empty_required_fields": empties,
            "apkg_mb": apkg.stat().st_size / 1e6,
        }
        for k, v in out.items():
            if k != "ok":
                print(f"  {k:<22} {v:,}" if isinstance(v, int) else f"  {k:<22} {v}")
        print(f"  {'validation':<22} {'PASS' if out['ok'] else 'FAIL'}")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    return out


def run_tests() -> bool:
    print("\n─── tests " + "─" * 60)
    rc = sh("test_pipeline.py")
    return rc == 0


# ──────────────────────────────── the run ───────────────────────────────────
def main() -> int:
    ap = argparse.ArgumentParser(description="Run (or resume) the whole jpvocab image pipeline.")
    ap.add_argument("--limit", type=int, default=config.IMAGE_GENERATION_LIMIT,
                    help=f"image budget (default {config.IMAGE_GENERATION_LIMIT})")
    ap.add_argument("--dry-run", action="store_true", help="show the selection and stop")
    ap.add_argument("--status", action="store_true", help="report progress and stop")
    ap.add_argument("--retry-failed", action="store_true",
                    help="re-attempt notes that failed in an earlier run")
    ap.add_argument("--skip-tests", action="store_true", help="skip the test suite at the end")
    ap.add_argument("--n3-exam", action="store_true", help="also build the JLPT subdeck")
    args = ap.parse_args()

    hr("jpvocab — production pipeline")
    print(f"  root        : {ROOT}")
    print(f"  python      : {PY}")
    print(f"  image budget: {args.limit:,}")
    print(f"  stop file   : {STOP_FILE}")
    started = time.time()

    if args.status:
        print_selection(args.limit)
        return 0

    info = stage_select(args.limit)
    if args.dry_run:
        print("\n  dry run — nothing generated.")
        return 0
    if info["target"] > args.limit:
        print("refusing to continue: selection exceeds the budget", file=sys.stderr)
        return 2

    if stopping():
        return 0
    rc = stage_prompts(args.limit, args.retry_failed)
    if rc:
        return rc

    if stopping():
        return 0
    rc = stage_images(args.retry_failed)
    if rc:
        return rc

    if stopping():
        print("  (prompts and images saved; enrich/deck will run on the next pass)")
        return 0

    if stage_enrich(args.limit) != 0:
        return 1
    if stage_deck(args.n3_exam) != 0:
        return 1

    hr("PRODUCTION COMPLETE")
    final = print_selection(args.limit, examples=False)
    print("\n─── deck validation " + "─" * 50)
    v = validate()
    tests_ok = True if args.skip_tests else run_tests()

    counts = final["counts"]
    elapsed = time.time() - started
    hr("SUMMARY")
    print(f"  Curated            : {final['curated']:,}")
    print(f"  Deferred           : {final['deferred']:,}")
    print(f"  Image target       : {final['target']:,}")
    print(f"  Prompts ready      : {counts.get(records.PROMPT_GENERATED, 0):,}")
    print(f"  Images complete    : {counts.get(records.COMPLETE, 0):,}")
    print(f"  Failed             : {counts.get(records.FAILED, 0):,}")
    print(f"  Remaining          : {max(0, final['target'] - final['images_done']):,}")
    print(f"  Deck               : {config.APKG_PATH}")
    print(f"  Deck size          : {v.get('apkg_mb', 0):.1f} MB")
    print(f"  Media (JPEG)       : {v.get('media', 0):,}  broken {v.get('broken', 0)}  "
          f"orphan {v.get('orphan', 0)}  PNG-in-media {v.get('png_in_media', 0)}")
    print(f"  Deck validation    : {'PASS' if v.get('ok') else 'FAIL'}")
    print(f"  Tests              : {'PASS' if tests_ok else 'FAIL'}")
    print(f"  Elapsed            : {elapsed / 3600:.1f} h")
    remaining = max(0, final["target"] - final["images_done"])
    if remaining:
        print(f"\n  {remaining:,} image(s) still outstanding — run this command again to continue.")
    return 0 if (v.get("ok") and tests_ok) else 1


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        print("\ninterrupted — everything finished so far is saved. "
              "Run the same command again to resume.")
        raise SystemExit(130)
