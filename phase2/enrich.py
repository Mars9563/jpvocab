#!/usr/bin/env python3
"""Stage 3 — join the curated snapshot with the image records.

    python enrich.py            # -> out/notes_with_images.jsonl

Every curated note comes out, in curated order, with the same fields it went in
with plus the image fields. Notes past the image limit keep the same shape with
nulls, so gen_deck.py has one data contract to read and never has to ask whether
a note "should" have an image:

    "image_prompt"      : "a chibi character ...",            or null
    "image_path"        : "out/media/jpvocab-1358280.jpg",    or null  <- shipped
    "image_source_path" : "out/images/1358280.png",           or null  <- generated
    "image_media"       : "jpvocab-1358280.jpg",              or null
    "image_status"      : "complete" | "prompt_generated" | "failed" | "pending"
    "image_seed"        : 123456789012345,                    or null

plus the internal metadata behind the prompt, carried through so a later pass
can act on it without re-running the LLM:

    "image_category"        : "existence" | "demonstrative" | ...
    "image_imageability"    : "imageable" | "difficult" | "non_imageable"
    "image_confusable_with" : "いる"                            or null
    "image_meaning_used"    : "to exist (inanimate)"           or null

A record whose file has gone missing since it was generated is reported as such
and downgraded here rather than being handed to the deck as complete.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from collections import Counter
from pathlib import Path

import config
import optimize
import records


def main() -> int:
    ap = argparse.ArgumentParser(description="Merge image records into the curated vocabulary.")
    ap.add_argument("--curated", default=str(config.CURATED_JSONL))
    ap.add_argument("--records", default=str(config.RECORDS_JSONL))
    ap.add_argument("--output", default=str(config.ENRICHED_JSONL))
    ap.add_argument("--image-limit", type=int, default=config.IMAGE_GENERATION_LIMIT)
    ap.add_argument("--no-verify", action="store_true",
                    help="trust the recorded status instead of checking each file")
    args = ap.parse_args()

    curated = Path(args.curated)
    if not curated.exists():
        print(f"error: {curated} not found — run curate.py first.", file=sys.stderr)
        return 2

    store = records.RecordStore(args.records)
    store.close()
    print(f"records : {len(store):,} — {store.counts() or '{}'}")

    out = Path(args.output)
    out.parent.mkdir(parents=True, exist_ok=True)
    status_counts: Counter = Counter()
    missing_files = 0
    total = 0

    fd, tmp = tempfile.mkstemp(dir=str(out.parent), prefix=".enriched-", suffix=".jsonl")
    try:
        with os.fdopen(fd, "w", encoding="utf8") as fout, open(curated, encoding="utf8") as fin:
            for line in fin:
                line = line.strip()
                if not line:
                    continue
                note = json.loads(line)
                total += 1
                rank = note.get("curated_rank", total)
                rec = store.get(note["jmdict_id"])

                prompt = path = source = seed = media = None
                extra = {}
                extra_defer = None
                status = records.PENDING
                if rank > args.image_limit and not (rec and rec.get("status") == records.COMPLETE):
                    # Deferred by policy, not by failure — the note is a perfectly
                    # good deck note that simply has no image yet (§41). An image
                    # that already exists is always kept: the deck order changed in
                    # v4, so a word can sit past the limit and still own a picture.
                    status = records.PENDING
                elif rec:
                    status = rec.get("status", records.PENDING)
                    prompt = rec.get("prompt")
                    seed = rec.get("seed")
                    if status == records.DEFERRED:
                        extra_defer = rec.get("defer_reason")
                    # Internal metadata about how the prompt was reached. Carried
                    # into the deck contract so a later pass can act on it (e.g.
                    # deferring non-imageable words) without re-running the LLM.
                    extra = {
                        "image_category": rec.get("category"),
                        "image_imageability": rec.get("imageability"),
                        "image_confusable_with": rec.get("confusable_with"),
                        "image_meaning_used": rec.get("meaning_used"),
                        "image_defer_reason": rec.get("defer_reason"),
                    }
                    if status == records.COMPLETE:
                        # The deck ships the optimized JPEG; the PNG is kept as
                        # the reproducible generation source (§15/§16).
                        path = rec.get("media_path")
                        media = rec.get("media_file")
                        source = rec.get("image_path")
                        if not args.no_verify and not (path and optimize.is_jpeg(path)):
                            missing_files += 1
                            status, path, media, source = records.PENDING, None, None, None
                    elif status == records.GENERATING:
                        # Interrupted mid-flight; from the deck's point of view
                        # that is simply "no image yet".
                        status = records.PROMPT_GENERATED

                note["image_prompt"] = prompt
                note["image_path"] = path              # the .jpg the deck uses
                note["image_source_path"] = source     # the .png it came from
                note["image_media"] = media
                note["image_status"] = status
                note["image_seed"] = seed
                note.update(extra)
                note.setdefault("image_defer_reason", None)
                status_counts[status] += 1
                fout.write(json.dumps(note, ensure_ascii=False) + "\n")
            fout.flush()
            os.fsync(fout.fileno())
        os.replace(tmp, out)
    except BaseException:
        os.unlink(tmp)
        raise

    print(f"wrote {total:,} notes -> {out} ({out.stat().st_size / 1e6:.1f} MB)")
    print(f"image status: {dict(status_counts)}")
    if missing_files:
        print(f"warning: {missing_files} note(s) were recorded complete but their JPEG "
              f"is gone — they are marked pending here and will be re-optimized (or "
              f"regenerated) on the next comfy_images.py run.")
    imageability = Counter(); categories = Counter()
    store_recs = [r for r in store.records.values() if r.get("imageability")]
    for r in store_recs:
        imageability[r["imageability"]] += 1
        categories[r.get("category") or "?"] += 1
    if store_recs:
        print(f"imageability: {dict(imageability)}")
        print(f"categories  : {dict(categories.most_common(8))}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
