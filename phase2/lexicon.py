#!/usr/bin/env python3
"""A JMdict spelling -> reading lexicon, used to repair compound furigana.

MeCab reads one morpheme at a time, so a compound whose reading is *not* the
concatenation of its parts comes out wrong:

    お + 母(ハハ) + さん   ->  おははさん      (should be おかあさん)
    外国 + 人(ニン)        ->  がいこくにん    (should be がいこくじん)
    ４ + 月(ガツ)          ->  がつ            (should be しがつ)

Rendaku (人 -> じん), gemination (一 -> いっ) and numeral+counter readings are
exactly the cases where a dictionary beats a morpheme analyser. JMdict already
knows every one of them, so this reads the Phase 1 database rather than inventing
a rule — the same source the deck itself is built from.

It is used only as a *correction*: see japanese.Furigana. If MeCab's composed
reading is already a reading JMdict lists for that spelling, nothing happens.
That single condition is what keeps the repair from doing damage — 今日(きょう),
大人(おとな) and 明日(あす) are all left alone because MeCab was right.

The database is a Phase 1 artifact. If it isn't there, this returns None and the
furigana falls back to plain MeCab output.
"""
from __future__ import annotations

import re
import sqlite3
from pathlib import Path

_KANJI = re.compile(r"[々〆一-鿿]")
MIN_LEN, MAX_LEN = 2, 8


def _kata_to_hira(s: str) -> str:
    return "".join(chr(ord(c) - 0x60) if 0x30A1 <= ord(c) <= 0x30FA else c for c in s)


class Lexicon:
    """spelling -> the readings JMdict lists for it."""

    def __init__(self) -> None:
        self._all: dict[str, set[str]] = {}
        self._common: dict[str, set[str]] = {}

    def __len__(self) -> int:
        return len(self._all)

    def add(self, written: str, reading: str, is_common: bool) -> None:
        if not (written and reading and _KANJI.search(written)):
            return
        if not MIN_LEN <= len(written) <= MAX_LEN:
            return
        r = _kata_to_hira(reading)
        self._all.setdefault(written, set()).add(r)
        if is_common:
            self._common.setdefault(written, set()).add(r)

    def knows(self, written: str) -> bool:
        return written in self._all

    def has_reading(self, written: str, reading: str) -> bool:
        return reading in self._all.get(written, ())

    def preferred(self, written: str) -> str | None:
        """The one reading for this spelling, or None if it is ambiguous.

        Common entries win over rare ones, and a spelling that still has two
        genuine readings (今日 = きょう / こんにち) returns None so the caller
        leaves MeCab's contextual choice alone. Elongated colloquial spellings
        (おかーさん) are dropped first — they are the same word, spelled loosely,
        and treating them as a second reading would block real repairs."""
        cands = self._common.get(written) or self._all.get(written)
        if not cands:
            return None
        tight = {c for c in cands if "ー" not in c}
        cands = tight or cands
        return next(iter(cands)) if len(cands) == 1 else None


def load(db_path: str | Path) -> Lexicon | None:
    """Build the lexicon from Phase 1's SQLite database, or None if absent."""
    p = Path(db_path)
    if not p.exists():
        return None
    lex = Lexicon()
    try:
        db = sqlite3.connect(f"file:{p}?mode=ro", uri=True)
        try:
            rows = db.execute(
                "SELECT f.written, f.reading, e.is_common "
                "FROM form f JOIN entry e ON e.entry_id = f.entry_id"
            )
            for written, reading, is_common in rows:
                lex.add(written, reading, bool(is_common))
        finally:
            db.close()
    except sqlite3.Error:
        return None
    return lex or None


_DEFAULT: Lexicon | None = None
_TRIED = False


def default() -> Lexicon | None:
    """Process-wide lexicon built from the configured database, loaded once."""
    global _DEFAULT, _TRIED
    if not _TRIED:
        _TRIED = True
        try:
            import config

            _DEFAULT = load(config.JMDICT_DB)
        except Exception:
            _DEFAULT = None
    return _DEFAULT
