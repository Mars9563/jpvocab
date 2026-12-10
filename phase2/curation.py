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
import order
import overrides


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
        cfg.alias_groups = filters.build_alias_index(input_path)
    return cfg


def _hira(text: str) -> str:
    return "".join(chr(ord(c) - 0x60) if "ァ" <= c <= "ヶ" else c for c in text)


def dedupe_key(note: dict) -> tuple:
    """Two entries with this key are the same word spelled twice (三/さん and
    三/サン; 然う and そう after the usually-kana swap). Deliberately includes the
    part of speech and the first gloss: いる (to be) and いる (to need) share
    spelling and reading and are different words that both deserve a card."""
    senses = note.get("senses") or [{}]
    glosses = senses[0].get("gloss") or [{}]
    first = (glosses[0].get("text") or "").lower()
    return (note["expression"], _hira(note["reading"]), note.get("pos_primary"), first)


def _prepare(note: dict, cfg: filters.FilterConfig) -> dict:
    """The per-note steps shared by both passes, in the order that matters: the
    demotion test reads the raw note, so it must run before the display swap."""
    if (note["expression"], note["reading"]) in overrides.DEMOTE or (
        cfg.tighten and filters.borrows_function_word_rank(note, cfg)
    ):
        note["_rank_demoted"] = True
    return filters.apply_display(note, cfg)


def iter_curated(input_path: str | Path, cfg: filters.FilterConfig, count: int,
                 stats: CurationStats | None = None):
    """Yield (rank, note) for the curated deck, rank starting at 1.

    The deck order is order.usefulness_key (JLPT-weighted frequency), not raw
    frequency. Choosing the first `count` therefore needs every kept entry's key
    first, so this reads the file twice: pass 1 decides who is in and where
    (keeping only a tuple per entry), pass 2 re-reads just the chosen lines.
    `count` is the number of notes to KEEP, matching gen_deck.py's --count.
    """
    st = stats if stats is not None else CurationStats()
    cands: list[tuple] = []
    seen: set[tuple] = set()
    with open(input_path, encoding="utf8") as fh:
        for i, line in enumerate(fh):
            if not line.strip():
                continue
            note = json.loads(line)
            st.scanned += 1
            reason = filters.exclusion_reason(note, cfg)
            if reason:
                st.excluded[reason] += 1
                continue
            note = _prepare(note, cfg)
            dk = dedupe_key(note)
            if dk in seen:
                st.excluded["duplicate-form"] += 1
                continue
            seen.add(dk)
            cands.append((order.usefulness_key(note), i))

    cands.sort()
    chosen = cands[:count] if count else cands
    rank_of_line = {i: r for r, (_, i) in enumerate(chosen, 1)}
    found: dict[int, dict] = {}
    with open(input_path, encoding="utf8") as fh:
        for i, line in enumerate(fh):
            r = rank_of_line.get(i)
            if r is not None:
                found[r] = _prepare(json.loads(line), cfg)
    for r in range(1, len(chosen) + 1):
        note = found[r]
        st.kept = r
        st.last_rank = note["freq_position"]
        yield r, note
