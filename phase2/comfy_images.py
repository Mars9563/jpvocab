#!/usr/bin/env python3
"""Stage 2 — one prompt, one ComfyUI generation, one image, per vocabulary note.

    python comfy_images.py                 # everything with a prompt and no image
    python comfy_images.py --limit 5       # a small slice
    python comfy_images.py --retry-failed  # re-attempt failures with a fresh seed

This is not a wallpaper batch: no variants, no desktop/mobile pair, no second
resolution, no JPG export. One note produces exactly one PNG, named after its
jmdict_id, copied out of ComfyUI's output directory into the project so the deck
never depends on a path outside the repo.

Safe to stop at any point. Progress lives in out/image_prompts.jsonl, images
live in out/images/, and both are checked before anything is generated: an image
that exists and is readable is never made twice.
"""
from __future__ import annotations

import argparse
import shutil
import sys
import time
from pathlib import Path

import comfy
import config
import llm
import optimize
import pngutil
import records


def parse_size(value: str) -> tuple[int, int] | None:
    if not value:
        return None
    try:
        w, h = value.lower().split("x")
        return int(w), int(h)
    except ValueError:
        raise SystemExit(f"--size must look like 512x512, got {value!r}")


def existing_image_ok(rec: dict) -> bool:
    """Done means BOTH artifacts are on disk and readable: the PNG we generated
    and the JPEG the deck ships. If the JPEG is missing the PNG is still good,
    so that case is re-optimized rather than re-generated (see `needs_jpeg`)."""
    png, jpg = rec.get("image_path"), rec.get("media_path")
    return bool(png) and pngutil.is_valid(Path(png)) \
        and bool(jpg) and optimize.is_jpeg(Path(jpg))


def needs_jpeg(rec: dict) -> bool:
    """A complete record whose PNG is fine but whose JPEG is gone. Re-running
    ImageMagick costs milliseconds; re-running Krea 2 costs seven seconds."""
    png, jpg = rec.get("image_path"), rec.get("media_path")
    return (rec.get("status") == records.COMPLETE
            and bool(png) and pngutil.is_valid(Path(png))
            and not (jpg and optimize.is_jpeg(Path(jpg))))


def is_stale(rec: dict, cache_key: str | None) -> bool:
    """Was this prompt written by the current model and house style?

    The image stage used to trust `status` alone, which meant a prompt left over
    from an older instruction would quietly get rendered — seven seconds of GPU
    per note, producing images that then look complete and never get revisited.
    Freshness is the prompt stage's business, so stale records are skipped here
    and picked up by the next prompt_gen run instead."""
    if not cache_key:
        return False
    return rec.get("prompt_config_hash") != cache_key


def needs_image(rec: dict, retry_failed: bool, force: bool, cache_key: str | None = None) -> bool:
    if not rec.get("prompt"):
        return False                                  # no prompt yet — stage 1's job
    if force:
        return True
    if is_stale(rec, cache_key) and rec.get("status") != records.COMPLETE:
        return False                                  # regenerate the prompt first
    status = rec.get("status")
    if status == records.COMPLETE:
        if needs_jpeg(rec):
            return False                               # handled by the re-optimize pass
        return not existing_image_ok(rec)              # recorded but gone => redo
    if status == records.FAILED:
        return retry_failed and rec.get("failed_stage") == "image"
    # prompt_generated, or `generating` left behind by a crash mid-flight
    return status in (records.PROMPT_GENERATED, records.GENERATING)


def main() -> int:
    ap = argparse.ArgumentParser(description="Generate one image per vocabulary note with ComfyUI.")
    ap.add_argument("--records", default=str(config.RECORDS_JSONL))
    ap.add_argument("--workflow", default=str(config.WORKFLOW_JSON))
    ap.add_argument("--image-dir", default=str(config.IMAGE_DIR),
                    help="where generated PNGs are kept (the generation source)")
    ap.add_argument("--media-dir", default=str(config.MEDIA_DIR),
                    help="where optimized JPEGs are written (what the .apkg ships)")
    ap.add_argument("--jpeg-quality", type=int, default=config.JPEG_QUALITY)
    ap.add_argument("--no-jpeg", action="store_true",
                    help="skip JPEG optimization (the deck then has no media for these notes)")
    ap.add_argument("--comfy-output", default=str(config.COMFY_OUTPUT_DIR),
                    help="where ComfyUI writes its PNGs")
    ap.add_argument("--comfy-prefix", default=config.COMFY_PREFIX,
                    help="subfolder inside ComfyUI's output dir for this project")
    ap.add_argument("--host", default=config.COMFY_HOST)
    ap.add_argument("--timeout", type=int, default=config.COMFY_TIMEOUT)
    ap.add_argument("--retries", type=int, default=config.COMFY_RETRIES,
                    help="attempts per note within one run (each uses a fresh seed)")
    ap.add_argument("--limit", type=int, default=0, help="process at most N notes this run")
    ap.add_argument("--size", default=config.IMAGE_SIZE,
                    help="override the workflow's latent size, e.g. 512x512 "
                         "(default: leave the exported graph untouched)")
    ap.add_argument("--only", default="", help="comma-separated jmdict_ids to process")
    ap.add_argument("--retry-failed", action="store_true", help="re-attempt notes that failed before")
    ap.add_argument("--force", action="store_true",
                    help="regenerate even when a valid image already exists")
    ap.add_argument("--stop-file", default="",
                    help="checked between notes; finish the current one, save, exit cleanly")
    ap.add_argument("--keep-comfy-copy", action="store_true",
                    help="keep ComfyUI's own PNG as well (default: move it into the project)")
    ap.add_argument("--dry-run", action="store_true", help="show what would be generated and stop")
    ap.add_argument("--model", default=config.LLM_MODEL,
                    help="the prompt model, used only to tell fresh prompts from stale ones")
    ap.add_argument("--ignore-stale-prompts", action="store_true",
                    help="render prompts written under an older model or house style")
    args = ap.parse_args()

    # A malformed workflow is fatal before anything is submitted (§39).
    try:
        workflow, info = comfy.load_workflow(args.workflow)
    except comfy.WorkflowError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    wf_hash = comfy.workflow_hash(workflow)
    size = parse_size(args.size)

    store = records.RecordStore(args.records)
    only = {x.strip() for x in args.only.split(",") if x.strip()}
    cache_key = None if args.ignore_stale_prompts else llm.prompt_config_hash(args.model)
    in_scope = [r for r in sorted(store.records.values(),
                                  key=lambda r: (r.get("curated_rank") or 1 << 30, r["jmdict_id"]))
                if not only or r["jmdict_id"] in only]
    queue = [r for r in in_scope if needs_image(r, args.retry_failed, args.force, cache_key)]
    stale = [r for r in in_scope
             if r.get("prompt") and is_stale(r, cache_key)
             and r.get("status") == records.PROMPT_GENERATED]
    # Images whose PNG is fine but whose JPEG is missing: cheap to fix, and no
    # reason to spend seven seconds of Krea 2 on them.
    reoptimize = [] if args.no_jpeg else [r for r in in_scope if needs_jpeg(r)]
    if args.limit:
        queue = queue[:args.limit]

    s = info["settings"]
    dims = f"{size[0]}x{size[1]} (overridden)" if size else \
        f"{s['width']}x{s['height']} (from workflow)"
    print(f"workflow : {args.workflow} ({wf_hash})")
    print(f"  nodes  : prompt={info['nodes']['positive_prompt']} ({info['classes']['positive_prompt']}) "
          f"sampler={info['nodes']['sampler']} ({info['classes']['sampler']}) "
          f"latent={info['nodes']['latent']} save={info['nodes']['save']}")
    print(f"  model  : {info['model']} | {s['steps']} steps, cfg {s['cfg']}, "
          f"{s['sampler_name']}/{s['scheduler']} | {dims}")
    jpeg_on = not args.no_jpeg
    if jpeg_on and not optimize.magick_available():
        print(f"error: '{config.MAGICK_BIN}' not found on PATH. The deck ships optimized "
              f"JPEGs, so ImageMagick is required. Install it, or pass --no-jpeg to "
              f"generate PNGs only.", file=sys.stderr)
        store.close()
        return 2
    media_dir = Path(args.media_dir)
    print(f"records  : {len(store):,} known — {store.counts() or '{}'}")
    print(f"media    : {'JPEG q' + str(args.jpeg_quality) + ' via ' + optimize.magick_version() if jpeg_on else 'disabled (PNG only)'}")
    print(f"to do    : {len(queue):,} image(s)"
          + (f", {len(reoptimize)} re-optimize" if reoptimize else "") + " this run")
    if stale:
        print(f"skipping : {len(stale):,} note(s) whose prompt predates the current model or "
              f"house style — run prompt_gen.py to refresh them "
              f"(or --ignore-stale-prompts to render them as they are)")

    if args.dry_run:
        for rec in queue[:20]:
            print(f"  #{rec.get('curated_rank')} {rec['expression']} ({rec['jmdict_id']}) "
                  f"-> {rec['prompt'][:80]}")
        store.close()
        return 0

    # Re-optimizing needs no GPU and no ComfyUI, so it happens before any of the
    # expensive setup — and on its own is a complete run.
    reopt_ok = reopt_failed = 0
    for rec in reoptimize:
        jid = rec["jmdict_id"]
        dest = media_dir / config.media_filename(jid)
        try:
            got = optimize.to_jpeg(rec["image_path"], dest, args.jpeg_quality)
            rec.update({
                "media_path": str(dest), "media_file": dest.name,
                "media_sha256": got["media_sha256"], "media_bytes": got["media_bytes"],
                "image_sha256": got["source_sha256"], "image_bytes": got["source_bytes"],
            })
            store.put(rec)
            reopt_ok += 1
            print(f"re-optimized {rec['expression']} ({jid}) -> {dest.name}")
        except optimize.OptimizeError as e:
            reopt_failed += 1
            print(f"re-optimize FAILED for {jid}: {e}", file=sys.stderr)

    if not queue:
        if reopt_ok or reopt_failed:
            print(f"\ndone: {reopt_ok} re-optimized, {reopt_failed} failed")
        else:
            print("nothing to do — every note with a prompt already has a valid image.")
        store.compact()
        return 0 if not reopt_failed else 1

    client = comfy.ComfyClient(args.host, timeout=args.timeout)
    try:
        stats = client.preflight(info)
        dev = (stats.get("devices") or [{}])[0]
        print(f"ComfyUI  : {client.base} | {dev.get('name', '?')} "
              f"vram {int(dev.get('vram_total', 0)) / 2**30:.1f} GiB")
    except comfy.ComfyError as e:
        print(f"error: {e}", file=sys.stderr)
        store.close()
        return 2

    image_dir = Path(args.image_dir)
    image_dir.mkdir(parents=True, exist_ok=True)
    comfy_output = Path(args.comfy_output).expanduser()
    stop_file = Path(args.stop_file) if args.stop_file else None

    ok = failed = 0
    times: list[float] = []
    t_start = time.time()
    try:
        for i, rec in enumerate(queue, 1):
            if stop_file is not None and stop_file.exists():
                print(f"stop requested — {ok} done this run, re-run to continue.")
                break
            jid = rec["jmdict_id"]
            label = f"[{i}/{len(queue)}] #{rec.get('curated_rank')} {rec['expression']} ({jid})"
            dest = image_dir / config.image_filename(jid)

            for attempt in range(1, args.retries + 1):
                # retry_count is persistent across runs, so a note that keeps
                # failing keeps moving to new seeds instead of re-rolling the
                # same unlucky one forever (§33).
                retry = rec.get("retry_count", 0)
                seed = comfy.seed_for(jid, rec["prompt"], retry)
                rec.update({
                    "status": records.GENERATING,
                    "base_seed": comfy.seed_for(jid, rec["prompt"], 0),
                    "seed": seed,
                    "workflow_hash": wf_hash,
                    "comfy_model": info["model"],
                })
                store.put(rec)
                t = time.time()
                try:
                    prefix = f"{args.comfy_prefix}/{jid}_{seed}"
                    pid = client.submit(comfy.patch(workflow, info, rec["prompt"], seed, prefix, size))
                    entry = client.wait(pid)
                    images = client.output_images(entry)
                    if not images:
                        raise comfy.ComfyError("job reported success but saved no image")
                    img = images[0]
                    src = comfy_output / (img.get("subfolder") or "") / img["filename"]
                    if not src.exists():
                        raise comfy.ComfyError(
                            f"ComfyUI reported {img['filename']} but it is not at {src} "
                            "(is --comfy-output pointing at the right directory?)")
                    pngutil.read_png_size(src)                      # readable before we trust it
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    if args.keep_comfy_copy:
                        shutil.copy2(src, dest)
                    else:
                        shutil.move(str(src), str(dest))
                    width, height = pngutil.read_png_size(dest)     # and readable where it landed

                    # PNG generated -> PNG validated -> JPEG -> JPEG validated.
                    # A conversion failure fails the note: shipping a record that
                    # claims media the deck cannot find is worse than a retry.
                    media_info, jpg = {}, None
                    if jpeg_on:
                        jpg = media_dir / config.media_filename(jid)
                        media_info = optimize.to_jpeg(dest, jpg, args.jpeg_quality)

                    dt = time.time() - t
                    times.append(dt)
                    rec.update({
                        "status": records.COMPLETE,
                        "failed_stage": None,
                        "error": None,
                        "image_path": str(dest),
                        "image_sha256": media_info.get("source_sha256"),
                        "image_bytes": media_info.get("source_bytes", dest.stat().st_size),
                        "media_path": str(jpg) if jpg else None,
                        "media_file": jpg.name if jpg else None,
                        "media_sha256": media_info.get("media_sha256"),
                        "media_bytes": media_info.get("media_bytes"),
                        "image_attempts": rec.get("image_attempts", 0) + 1,
                        "image_ts": records.now(),
                        "width": width,
                        "height": height,
                    })
                    store.put(rec)
                    ok += 1
                    saved = ""
                    if media_info:
                        saved = (f" -> {jpg.name} "
                                 f"{media_info['media_bytes'] / 1024:.0f}K "
                                 f"({media_info['media_bytes'] / media_info['source_bytes']:.0%} of PNG)")
                    print(f"{label} ok {dt:.1f}s seed {seed} {width}x{height}{saved}")
                    break
                except (comfy.ComfyError, pngutil.InvalidImage,
                        optimize.OptimizeError, OSError) as e:
                    # each retry re-derives the seed from retry_count, below
                    rec["retry_count"] = rec.get("retry_count", 0) + 1
                    rec["image_attempts"] = rec.get("image_attempts", 0) + 1
                    if attempt < args.retries:
                        print(f"{label} retry after: {e}", file=sys.stderr)
                        time.sleep(2)
                    else:
                        rec.update({
                            "status": records.FAILED,
                            "failed_stage": "image",
                            "error": f"{type(e).__name__}: {e}"[:400],
                            "image_ts": records.now(),
                        })
                        store.put(rec)
                        failed += 1
                        print(f"{label} FAILED: {e}", file=sys.stderr)
    except KeyboardInterrupt:
        print("\ninterrupted — completed images are saved; re-run to resume.")
    finally:
        store.compact()

    elapsed = time.time() - t_start
    print(f"\ndone: {ok} generated, {failed} failed"
          + (f", {reopt_ok} re-optimized" if reopt_ok else "")
          + f", {elapsed:.0f}s total")
    if times:
        print(f"speed: mean {sum(times) / len(times):.1f}s/image | "
              f"min {min(times):.1f}s | max {max(times):.1f}s")
    done = [r for r in store.records.values()
            if r.get("status") == records.COMPLETE and r.get("media_bytes")]
    if done:
        png_total = sum(r.get("image_bytes") or 0 for r in done)
        jpg_total = sum(r["media_bytes"] for r in done)
        if png_total:
            print(f"media: {len(done)} image(s) | PNG {png_total / 1e6:.2f} MB -> "
                  f"JPEG {jpg_total / 1e6:.2f} MB "
                  f"({100 - jpg_total * 100 / png_total:.1f}% smaller)")
    print(f"records: {store.counts()}")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
