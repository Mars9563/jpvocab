"""The one place that decides what "the curated deck" is.

gen_deck.py used to own this loop inline. It now lives here so the image
pipeline can iterate *exactly* the same notes in *exactly* the same order —
the alternative (a second implementation that "does the same thing") is how an
image ends up attached to a word the deck doesn't contain.

Curation = Phase 1's frequency order, minus filters.exclusion_reason(), with
filters.apply_display() applied to what survives. Nothing here reads or writes
notes.jsonl in place; the input is opened read-only.
"""
from __future__ import annotations

import argparse
import json
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

import filters


@dataclass
class CurationStats:
    scanned: int = 0
    kept: int = 0
    last_rank: int = 0                       # freq_position of the last kept note
    excluded: Counter = field(default_factory=Counter)

    @property
    def dropped(self) -> int:
        return sum(self.excluded.values())


def add_filter_args(ap: argparse.ArgumentParser) -> None:
    """The curation flags, shared by gen_deck.py and curate.py so the deck and
    the image pipeline cannot be curated differently by accident."""
    ap.add_argument("--raw", action="store_true", help="disable ALL curation (emit everything)")
    ap.add_argument("--keep-grammar", action="store_true", help="keep particles & auxiliaries")
    ap.add_argument("--keep-int", action="store_true", help="keep interjections (はあ, ありがとう, はい...)")
    ap.add_argument("--keep-obscure", action="store_true", help="keep archaic/obsolete/rare")
    ap.add_argument("--keep-offensive", action="store_true", help="keep vulgar/derogatory")
    ap.add_argument("--keep-rare-kanji", action="store_true", help="don't switch usually-kana words to kana display")
    ap.add_argument("--keep-noise", action="store_true", help="keep function-word noise & homograph freq-leaks")
    ap.add_argument("--leak-rank", type=int, default=10000, help="rank below which non-common/non-JLPT = suspected leak")
    ap.add_argument("--drop-fields", default="", help="comma-separated JMdict field codes to exclude, e.g. med,law")


def config_from_args(args, input_path: str) -> filters.FilterConfig:
    """Build the FilterConfig, including the (expensive) homograph pre-scan that
    the `tighten` filter needs."""
    cfg = filters.FilterConfig(
        grammar=not (args.raw or args.keep_grammar),
        interjections=not (args.raw or args.keep_int),
        obscure=not (args.raw or args.keep_obscure),
        offensive=not (args.raw or args.keep_offensive),
        uk_display=not (args.raw or args.keep_rare_kanji),
        tighten=not (args.raw or args.keep_noise),
        leak_rank=args.leak_rank,
        drop_fields=set(x.strip() for x in args.drop_fields.split(",") if x.strip()),
    )
    if cfg.tighten:
        cfg.common_jpdb, cfg.common_bccwj = filters.build_common_rank_index(input_path)
    return cfg


def iter_curated(input_path: str | Path, cfg: filters.FilterConfig, count: int,
                 stats: CurationStats | None = None):
    """Yield (rank, note) for the curated deck, rank starting at 1.

    `count` is the number of notes to KEEP (the scan goes deeper than `count`
    lines to backfill the ones curation drops), matching gen_deck.py's --count.
    """
    st = stats if stats is not None else CurationStats()
    with open(input_path, encoding="utf8") as fh:
        for line in fh:
            if not line.strip():
                continue
            note = json.loads(line)
            st.scanned += 1
            reason = filters.exclusion_reason(note, cfg)
            if reason:
                st.excluded[reason] += 1
                continue
            note = filters.apply_display(note, cfg)
            st.kept += 1
            st.last_rank = note["freq_position"]
            yield st.kept, note
            if count and st.kept >= count:
                return
