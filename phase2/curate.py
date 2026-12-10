#!/usr/bin/env python3
"""Freeze the curated vocabulary into a deterministic snapshot.

    python curate.py                 # -> out/curated_notes.jsonl (30,000 notes)

This is the hinge of the whole pipeline: the image stages read this file, and
gen_deck.py builds the deck from the same curation, so an image can only ever be
attached to a word the deck actually contains. Re-running is idempotent — the
same notes.jsonl and the same flags produce a byte-identical snapshot.

Each record is the Phase 1 note *after* filters.apply_display() (so usually-kana
words carry the kana headword the deck shows), plus the added fields:

    curated_rank    1-based position in the curated deck
    image_eligible  true for the first IMAGE_GENERATION_LIMIT notes
    verb            verb group + dictionary/ます forms, or null (annotate.py)
    sentences[].furigana_html   the example sentence as ruby HTML

The last two are derived data that Anki cannot compute at review time, so they
are baked in here — after apply_display(), so a usually-kana verb conjugates the
headword the card actually shows.

notes.jsonl is opened read-only and never modified.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from pathlib import Path

import annotate
import config
import curation
import japanese
import sentences


def main() -> int:
    ap = argparse.ArgumentParser(description="Write the deterministic curated vocabulary snapshot.")
    ap.add_argument("--input", default=str(config.NOTES_JSONL))
    ap.add_argument("--output", default=str(config.CURATED_JSONL))
    ap.add_argument("--count", type=int, default=config.CURATED_COUNT,
                    help="number of curated notes to keep (scans deeper to backfill filtered ones)")
    ap.add_argument("--image-limit", type=int, default=config.IMAGE_GENERATION_LIMIT,
                    help="first N curated notes are flagged image_eligible")
    ap.add_argument("--db", default=str(config.DB_PATH),
                    help="Phase 1 database, read-only: where the example sentences are re-chosen from")
    ap.add_argument("--keep-phase1-sentences", action="store_true",
                    help="skip the difficulty-first sentence selection (sentences.py)")
    curation.add_filter_args(ap)
    args = ap.parse_args()

    src = Path(args.input)
    if not src.exists():
        print(f"error: {src} not found — run Phase 1 (npm run pipeline) first.", file=sys.stderr)
        return 2

    print(f"curating {src} (target {args.count:,} notes, image limit {args.image_limit:,})")
    cfg = curation.config_from_args(args, args.input)
    stats = curation.CurationStats()
    furi = japanese.shared()
    if not furi.available:
        print(f"warning: MeCab unavailable ({furi.error}) — example sentences will "
              f"carry no furigana. Install fugashi + unidic-lite.", file=sys.stderr)
    verbs_seen = 0
    sent_stats: dict = {}

    out = Path(args.output)
    out.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(out.parent), prefix=".curated-", suffix=".jsonl")
    try:
        notes = []
        for rank, note in curation.iter_curated(src, cfg, args.count, stats):
            note["curated_rank"] = rank
            note["image_eligible"] = rank <= args.image_limit
            notes.append(note)
        if not args.keep_phase1_sentences:
            # Needs the final deck order (a word is "hard" relative to where the
            # learner is in *this* order), so it runs after curation, before
            # annotation bakes the furigana for whichever sentences were chosen.
            sent_stats = sentences.resentence(notes, args.db)
        with os.fdopen(fd, "w", encoding="utf8") as f:
            for note in notes:
                annotate.annotate(note, furi)
                verbs_seen += bool(note.get("verb"))
                f.write(json.dumps(note, ensure_ascii=False) + "\n")
                if note["curated_rank"] % 5000 == 0:
                    print(f"  {note['curated_rank']:,} notes...", file=sys.stderr)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, out)
    except BaseException:
        os.unlink(tmp)
        raise

    eligible = min(stats.kept, args.image_limit)
    print(f"scanned {stats.scanned:,} (down to freq #{stats.last_rank:,}) | "
          f"excluded {stats.dropped:,} ({dict(stats.excluded)})")
    print(f"curated {stats.kept:,} notes -> {out} ({out.stat().st_size / 1e6:.1f} MB)")
    print(f"image-eligible: {eligible:,} | deferred: {stats.kept - eligible:,}")
    if sent_stats:
        print(f"example sentences re-chosen: lead sentence has no hard word for "
              f"{sent_stats['clean_after']}/{sent_stats['measured']} of the first 1,000 cards "
              f"(Phase 1 chose {sent_stats['clean_before']})")
    print(f"verbs with conjugation: {verbs_seen:,}"
          + (" | sentence furigana: on" if furi.available else " | sentence furigana: OFF"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
