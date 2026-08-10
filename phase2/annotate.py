#!/usr/bin/env python3
"""Bake the derived Japanese data into a curated note.

Anki cannot run a morphological analyser at review time, so anything that needs
one has to be computed here and stored in the note. Two fields are added:

    note["verb"]                       verb group + dictionary/ます forms, or null
    note["adjective"]                  i-adj / na-adj type, or null
    note["sentences"][i]["furigana_html"]   the sentence as ruby HTML

Both are additive and idempotent: a note that already carries them is returned
untouched, so this can be called from the curation pass (where it belongs) and
again from gen_deck.py (for the notes.jsonl path, which skips curation).

Run as a script to annotate a JSONL file in place-safe fashion:

    python annotate.py --input out/curated_notes.jsonl --output out/curated_notes.jsonl
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from pathlib import Path

import adjectives
import japanese
import verbs

ANNOTATION_KEYS = ("verb", "adjective")

# Bump whenever the *shape or content* of a derived field changes, not just when
# a new one is added. The snapshot is written once and re-read for months, so
# without this a stored `verb` dict from an older card design silently survives
# into a new deck — which is exactly how the v3 build first failed, on a badge
# label that the stored dict predated. Cheap insurance: re-deriving everything
# for all 30,000 notes takes about seven seconds.
#   1  verb forms + sentence furigana + headword ruby repair
#   2  (unreleased)
#   3  adjective type; verb badge labels in English
ANNOTATION_VERSION = 3


def _has_katakana(s: str) -> bool:
    return any(0x30A1 <= ord(c) <= 0x30FA for c in s or "")


def fix_headword_furigana(note: dict) -> bool:
    """Repair the headword ruby when it contradicts the note's own reading.

    Phase 1 takes this from JmdictFurigana, which is right for 29,944 of the
    30,000 curated notes and better than an aligner where it differs (it knows
    jukujikun). The rest are two narrow defects worth fixing, because the reading
    field is what the card grades you against:

      来る -> 来[ク]る      the ruby is katakana while the reading is hiragana
      昭和 -> 昭[しょうわ]和  the whole reading stacked on the first kanji only
      ３０ -> no ruby at all, so the card never says さんじゅう

    Only replaced when the stored ruby actually disagrees, and only when the
    replacement agrees — otherwise Phase 1's stands. Returns True if changed."""
    stored = note.get("furigana_html") or ""
    expression, reading = note.get("expression", ""), note.get("reading", "")
    if not (stored and expression and reading):
        return False
    spelled = japanese.ruby_reading(stored)
    script_clash = _has_katakana(spelled) and not _has_katakana(reading)
    if not script_clash and japanese.kata_to_hira(spelled) == japanese.kata_to_hira(reading):
        return False
    # The reading is already in the script it should be shown in: ０ reads ゼロ.
    fixed = japanese.ruby_html(expression, reading, to_hiragana=False)
    if japanese.strip_ruby(fixed) != expression:
        return False
    if japanese.kata_to_hira(japanese.ruby_reading(fixed)) != japanese.kata_to_hira(reading):
        return False
    note["furigana_html"] = fixed
    return True


def annotate(note: dict, furi: japanese.Furigana | None = None,
             force: bool = False) -> dict:
    """Add the derived fields to `note` (mutating and returning it).

    Fields written by an older ANNOTATION_VERSION are re-derived, not kept."""
    stale = force or note.get("annotation_version") != ANNOTATION_VERSION
    if stale or "verb" not in note:
        note["verb"] = verbs.verb_info(note)
    if stale or "adjective" not in note:
        note["adjective"] = adjectives.adj_info(note)
    fix_headword_furigana(note)
    f = furi or japanese.shared()
    for s in note.get("sentences", []):
        if stale or "furigana_html" not in s:
            s["furigana_html"] = f.sentence(s.get("jpn", ""))
    note["annotation_version"] = ANNOTATION_VERSION
    return note


def is_annotated(note: dict) -> bool:
    if note.get("annotation_version") != ANNOTATION_VERSION:
        return False
    if any(k not in note for k in ANNOTATION_KEYS):
        return False
    return all("furigana_html" in s for s in note.get("sentences", []))


def ensure(note: dict, furi: japanese.Furigana | None = None) -> dict:
    """annotate(), but free when the note came from an annotated snapshot."""
    return note if is_annotated(note) else annotate(note, furi)


def main() -> int:
    ap = argparse.ArgumentParser(description="Add verb forms and sentence furigana to a notes JSONL.")
    ap.add_argument("--input", required=True)
    ap.add_argument("--output", required=True)
    args = ap.parse_args()

    src = Path(args.input)
    if not src.exists():
        print(f"error: {src} not found", file=sys.stderr)
        return 2
    furi = japanese.shared()
    if not furi.available:
        print(f"warning: MeCab unavailable ({furi.error}) — sentences get no furigana",
              file=sys.stderr)

    out = Path(args.output)
    out.parent.mkdir(parents=True, exist_ok=True)
    total = with_verb = with_adj = repaired = 0
    fd, tmp = tempfile.mkstemp(dir=str(out.parent), prefix=".annotated-", suffix=".jsonl")
    try:
        with os.fdopen(fd, "w", encoding="utf8") as fout, open(src, encoding="utf8") as fin:
            for line in fin:
                if not line.strip():
                    continue
                note = json.loads(line)
                before = note.get("furigana_html")
                annotate(note, furi)
                total += 1
                with_verb += bool(note.get("verb"))
                with_adj += bool(note.get("adjective"))
                repaired += note.get("furigana_html") != before
                fout.write(json.dumps(note, ensure_ascii=False) + "\n")
            fout.flush()
            os.fsync(fout.fileno())
        os.replace(tmp, out)
    except BaseException:
        os.unlink(tmp)
        raise
    print(f"annotated {total:,} notes ({with_verb:,} verbs, {with_adj:,} adjectives, "
          f"{repaired:,} headword ruby repaired) -> {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
