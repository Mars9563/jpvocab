#!/usr/bin/env python3
"""The whole Phase 3 pipeline, in the only order that is safe on this machine.

    python run_pipeline.py --limit 5      # small end-to-end run
    python run_pipeline.py                # the full first 10,000
    python run_pipeline.py --stage images # just one stage

    curate  ->  PROMPTS (LM Studio only)  ->  IMAGES (ComfyUI only)  ->  enrich  ->  deck

The two GPU stages are strictly sequential and never overlap. ComfyUI pins
around 9.5 GB of host RAM at startup to stream the 13 GB Krea 2 weights through
an 8 GB card; the prompt model wants ~6 GB of VRAM on top of that. Running them
at the same time on a 24 GB / 8 GB laptop drives the whole desktop into swap.
So this script:

  1. stops ComfyUI before the prompt stage, and unloads the prompt model
     before the image stage;
  2. checks free RAM before each heavy stage and refuses to start if there
     isn't enough;
  3. is resumable — every stage skips work that is already done, so re-running
     after an interruption picks up exactly where it stopped.

LM Studio's HTTP server stays up after its window is closed. That is fine and
expected: the server being up is not the same as a model being loaded, and this
script checks (and fixes) both.
"""
from __future__ import annotations

import argparse
import subprocess
import sys
import time
from pathlib import Path

import config
import services

HERE = Path(__file__).resolve().parent
PY = sys.executable

STAGES = ("curate", "prompts", "images", "enrich", "deck")


def run(script: str, *args: str) -> int:
    cmd = [PY, str(HERE / script), *args]
    print(f"\n$ {' '.join(cmd[1:])}\n", flush=True)
    return subprocess.run(cmd, cwd=str(HERE)).returncode


def banner(text: str) -> None:
    print(f"\n{'═' * 72}\n  {text}\n{'═' * 72}", flush=True)


def require_ram(gib: float, what: str, force: bool) -> None:
    free = services.free_ram_gib()
    print(f"  free RAM: {free:.1f} GiB (need ~{gib:.1f} GiB for {what})")
    if free < gib and not force:
        raise SystemExit(
            f"error: only {free:.1f} GiB of RAM available; {what} needs about {gib:.1f} GiB.\n"
            f"  Close some applications, or pass --force-memory to try anyway.")


def main() -> int:
    ap = argparse.ArgumentParser(description="Run the vocabulary-image pipeline in order.")
    ap.add_argument("--stage", choices=("all",) + STAGES, default="all")
    ap.add_argument("--limit", type=int, default=0,
                    help="process at most N notes in the prompt and image stages "
                         "(0 = everything outstanding). Use a small number for a test run.")
    ap.add_argument("--image-limit", type=int, default=config.IMAGE_GENERATION_LIMIT,
                    help=f"how many curated notes get images at all (default {config.IMAGE_GENERATION_LIMIT})")
    ap.add_argument("--model", default=config.LLM_MODEL)
    ap.add_argument("--context", type=int, default=4096)
    ap.add_argument("--comfy-dir", default=str(Path.home() / "AI" / "ComfyUI"))
    ap.add_argument("--keep-comfy", action="store_true",
                    help="leave ComfyUI running when the pipeline finishes")
    ap.add_argument("--keep-model", action="store_true",
                    help="leave the prompt model loaded after the prompt stage "
                         "(NOT recommended: it holds VRAM the image stage needs)")
    ap.add_argument("--retry-failed", action="store_true",
                    help="re-attempt notes that failed in an earlier run")
    ap.add_argument("--force-memory", action="store_true",
                    help="skip the free-RAM check before each heavy stage")
    ap.add_argument("--stop-file", default="",
                    help="create this file to pause a long run: the current note is "
                         "finished, progress is saved, and the stage exits cleanly")
    ap.add_argument("--n3-exam", action="store_true", help="pass through to gen_deck.py")
    args = ap.parse_args()

    want = STAGES if args.stage == "all" else (args.stage,)
    limit = ["--limit", str(args.limit)] if args.limit else []
    retry = ["--retry-failed"] if args.retry_failed else []
    stop = ["--stop-file", args.stop_file] if args.stop_file else []
    t_all = time.time()

    # ── 1. curated snapshot ──────────────────────────────────────────────────
    if "curate" in want:
        banner("STAGE 1/5 — curate")
        if Path(config.CURATED_JSONL).exists() and args.stage == "all":
            print(f"  {config.CURATED_JSONL} exists — reusing it "
                  f"(delete it to re-curate from notes.jsonl)")
        elif run("curate.py", "--image-limit", str(args.image_limit)) != 0:
            return 1

    # ── 2. prompts: LM Studio only, ComfyUI must be down ─────────────────────
    if "prompts" in want:
        banner("STAGE 2/5 — image prompts (local LLM)")
        if services.comfy_up():
            print("  ComfyUI is running — stopping it so it does not hold RAM "
                  "while the LLM works.")
            services.comfy_stop()
            time.sleep(3)
        require_ram(8.0, "the prompt model", args.force_memory)

        services.lms_server_start(config.LLM_ENDPOINT)
        print(f"  LM Studio server: up at {config.LLM_ENDPOINT}")
        loaded = services.lms_loaded()
        if args.model not in loaded:
            if loaded:
                print(f"  unloading {', '.join(loaded)} first")
                services.lms_unload_all()
            print(f"  loading {args.model} (--gpu max, ctx {args.context})...")
            took = services.lms_load(args.model, "max", args.context)
            print(f"  loaded in {took:.1f}s | VRAM now {services.vram_used_mib()} MiB")
        else:
            print(f"  {args.model} already loaded | VRAM {services.vram_used_mib()} MiB")

        rc = run("prompt_gen.py", "--image-limit", str(args.image_limit),
                 "--model", args.model, *limit, *retry, *stop)
        if rc not in (0, 1):          # 1 = some notes failed, which is survivable
            return rc

    # ── 3. images: ComfyUI only, the LLM must be out of VRAM ─────────────────
    if "images" in want:
        banner("STAGE 3/5 — images (ComfyUI / Krea 2)")
        if not args.keep_model:
            loaded = services.lms_loaded()
            if loaded:
                print(f"  unloading {', '.join(loaded)} to free VRAM for ComfyUI")
                services.lms_unload_all()
                time.sleep(2)
        print(f"  VRAM before ComfyUI: {services.vram_used_mib()} MiB")
        require_ram(11.0, "ComfyUI (it pins ~9.5 GiB)", args.force_memory)

        services.comfy_start(Path(args.comfy_dir), config.COMFY_HOST)
        print(f"  ComfyUI: up at {config.COMFY_HOST}")
        rc = run("comfy_images.py", *limit, *retry, *stop)
        if rc not in (0, 1):
            return rc
        if not args.keep_comfy:
            print("\n  stopping ComfyUI (it holds ~9.5 GiB of pinned RAM while up)")
            services.comfy_stop()

    # ── 4. enrich ────────────────────────────────────────────────────────────
    if "enrich" in want:
        banner("STAGE 4/5 — enrich")
        if run("enrich.py", "--image-limit", str(args.image_limit)) != 0:
            return 1

    # ── 5. deck ──────────────────────────────────────────────────────────────
    if "deck" in want:
        banner("STAGE 5/5 — Anki deck")
        if run("gen_deck.py", *(["--n3-exam"] if args.n3_exam else [])) != 0:
            return 1

    banner(f"pipeline finished in {time.time() - t_all:.0f}s")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
