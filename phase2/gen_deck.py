#!/usr/bin/env python3
"""jpvocab Phase 2 — build an Anki .apkg from Phase 1's notes.jsonl.

One card per note (v4): Recognition — the Japanese word on the front, nothing
else; type the reading when it has kanji, recall the meaning when it is kana.
The English-prompt Production card of v1-v3 is gone: reviewing "what is the
Japanese for 'what'?" is unanswerable because every English word is contextual.

Rich dark back, with the word's audio and the example sentence's audio. Sentences are Japanese-only; clicking reveals the
English translation (CSS-only <details>, so it also works on AnkiDroid/Mobile).

Usage:
  python gen_deck.py [--input PATH] [--count N] [--output PATH] [--deck-name S]

Reads out/notes_with_images.jsonl when it exists (Phase 3's contract: curated
notes carrying their mnemonic image), otherwise out/notes.jsonl (the Phase 1
contract) and curates on the fly. Either way it does not touch the DB, and it
never writes to its input.
"""
from __future__ import annotations

import argparse
import html
import json
import os
import shutil
import sys
import tempfile
import zipfile
from pathlib import Path

import genanki

import annotate
import config
import curation
import filters

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
TPL = HERE / "templates"

# Fixed IDs so re-running updates the same model/decks instead of duplicating.
# v4 deliberately uses a NEW note type id and name. Its field list is the old 18
# plus the two audio fields, its templates are the old two minus Production, and
# Anki cannot remove a template from a note type that has cards, so the deck is
# replaced rather than updated in place (docs/deck.md, "v4 replacement").
MODEL_ID = 1980418706
MODEL_NAME = "jpvocab v4"
DECK_ID = 1980418702          # parent container deck (same id: it replaces the v3 deck)
READING_DECK_ID = 1980418703  # unused since v4; kept only for --split
MEANING_DECK_ID = 1980418704
EXAM_DECK_ID = 1980418705     # subdeck: guaranteed N5-N3 exam coverage

CIRCLED = [chr(0x2460 + i) for i in range(20)]  # ①..⑳


def esc(s: str) -> str:
    return html.escape(s or "", quote=False)


def circled(i: int) -> str:
    return CIRCLED[i - 1] if 1 <= i <= 20 else f"{i}."


# ---------- pitch accent ----------
SMALL = set("ゃゅょぁぃぅぇぉゎャュョァィゥェォヮ")


def morae(reading: str) -> list[str]:
    out: list[str] = []
    for ch in reading:
        if ch in SMALL and out:
            out[-1] += ch
        else:
            out.append(ch)
    return out


def pitch_html(reading: str, accents: list[int]) -> str:
    if not accents:
        return ""
    a = accents[0]
    ms = morae(reading)
    n = len(ms)
    if n == 0:
        return ""

    def is_high(pos: int) -> bool:  # pos is 1-based
        if a == 0:
            return pos >= 2
        if a == 1:
            return pos == 1
        return 2 <= pos <= a

    cells = []
    for i, m in enumerate(ms):
        pos = i + 1
        hi = is_high(pos)
        drop = hi and a >= 1 and pos == a
        cls = "mora " + ("high" if hi else "low") + (" drop" if drop else "")
        cells.append(f'<span class="{cls}">{esc(m)}</span>')
    # following-particle slot: stays high only for heiban (0)
    cells.append(f'<span class="particle {"high" if a == 0 else "low"}">○</span>')
    nums = ",".join(str(x) for x in accents)
    return f'<span class="pitch">{"".join(cells)}</span><span class="pitch-num">[{nums}]</span>'


# ---------- meaning ----------
def sense_glosses(sense: dict) -> str:
    return ", ".join(esc(g["text"]) for g in sense.get("gloss", []))


def meaning_prompt_html(note: dict) -> str:
    senses = note["senses"][:3]
    if len(senses) == 1:
        return sense_glosses(senses[0])
    parts = [f'<span class="num">{circled(s["index"])}</span>{sense_glosses(s)}' for s in senses]
    return "<br>".join(parts)


PRIMARY_GLOSS_LIMIT = 4


def primary_meaning_html(note: dict) -> str:
    """The one line the simplified answer view leads with: sense ① only.

    JMdict orders senses by centrality, so sense ① *is* the word's main meaning;
    every other sense is a click away under Details. A handful of entries list a
    dozen near-synonyms for it, which would defeat the point of simplifying, so
    the line is capped and the remainder left to the full breakdown."""
    senses = note.get("senses") or []
    if not senses:
        return ""
    glosses = [g["text"] for g in senses[0].get("gloss", [])]
    shown = ", ".join(esc(g) for g in glosses[:PRIMARY_GLOSS_LIMIT])
    if len(glosses) > PRIMARY_GLOSS_LIMIT:
        shown += '<span class="more-glosses">, …</span>'
    return f'<div class="primary-meaning">{shown}</div>'


# ---------- word-class badges ----------
def verb_badge_html(note: dict) -> str:
    """The verb-group tag pinned to the card's top-right corner.

    English, not "G1": the group number alone says nothing about how the verb
    behaves, and 五段 is unreadable to exactly the beginner who needs it. The
    Japanese term is still one tap away, in the Details panel."""
    v = note.get("verb")
    if not v:
        return ""
    return (f'<div class="wclass vgroup-{v["group"]}" title="{esc(v["en"])}">'
            f'<b>{esc(v["label"])}</b><span class="wclass-sub">{esc(v["sub"])}</span></div>')


def adj_badge_html(note: dict) -> str:
    """The adjective-type tag, in the same corner as the verb badge.

    A note is never both: both badges key off `pos_primary`, which is a single
    part of speech, so the two conditional sections in the template can never
    fire together and stack on top of each other."""
    a = note.get("adjective")
    if not a:
        return ""
    return (f'<div class="wclass adj-{a["key"]}" title="{esc(a["en"])}">'
            f'<b>{esc(a["label"])}</b><span class="wclass-sub">{esc(a["jp"])}</span></div>')


def verb_forms_html(note: dict) -> str:
    """Dictionary form beside ます form, both with their own furigana.

    Shown on the answer side only — the whole point is that you recall the word
    first and then see how it conjugates."""
    v = note.get("verb")
    if not v or not v.get("masu"):
        return ""
    return (
        '<div class="vforms">'
        f'<div class="vform"><span class="vform-lbl">dictionary</span>'
        f'<span class="vform-jp">{v["dictionary_ruby"]}</span></div>'
        f'<div class="vform-sep">→</div>'
        f'<div class="vform"><span class="vform-lbl">ます form</span>'
        f'<span class="vform-jp">{v["masu_ruby"]}</span></div>'
        '</div>'
    )


def pos_hint(note: dict) -> str:
    s0 = note["senses"][0] if note["senses"] else None
    return esc(", ".join(s0["pos_labels"])) if s0 else ""


WARN_MISC = {"arch", "obs", "rare", "obsc", "vulg", "derog", "X"}


def meaning_full_html(note: dict) -> str:
    rows = []
    for s in note["senses"]:
        chips = []
        for code, lab in zip(s["pos"], s["pos_labels"]):
            chips.append(f'<span class="chip chip-pos">{esc(lab)}</span>')
        for code, lab in zip(s["misc"], s["misc_labels"]):
            cls = "chip-warn" if code in WARN_MISC else "chip-misc"
            chips.append(f'<span class="chip {cls}">{esc(lab)}</span>')
        for lab in s["field_labels"]:
            chips.append(f'<span class="chip chip-field">{esc(lab)}</span>')
        info = ""
        if s.get("info"):
            info = f'<div class="sense-info">{esc("; ".join(s["info"]))}</div>'
        tagrow = f'<div class="tagrow">{"".join(chips)}</div>' if chips else ""
        rows.append(
            f'<div class="sense"><div class="sense-num">{circled(s["index"])}</div>'
            f'<div class="sense-body"><div class="gloss">{sense_glosses(s)}</div>{tagrow}{info}</div></div>'
        )
    return "".join(rows)


# ---------- meta / alt forms ----------
def meta_html(note: dict) -> str:
    b = []
    wc = filters.word_class(note)
    if wc:
        jp = f'{wc["jp"]} ' if wc["jp"] else ""
        trans = f' · {wc["trans"]}' if wc["trans"] else ""
        b.append(f'<span class="badge badge-class">{jp}{esc(wc["label"])}{trans}</span>')
    if note.get("jlpt"):
        lvl = note["jlpt"]
        b.append(f'<span class="badge badge-jlpt jlpt-{lvl}">JLPT N{lvl}</span>')
    if note.get("is_common"):
        b.append('<span class="badge badge-common">common</span>')
    if note.get("rank_jpdb") is not None:
        b.append(f'<span class="badge">JPDB <b>{note["rank_jpdb"]:,}</b></span>')
    if note.get("rank_bccwj") is not None:
        b.append(f'<span class="badge">BCCWJ <b>{note["rank_bccwj"]:,}</b></span>')
    b.append(f'<span class="badge">freq #<b>{note["freq_position"]:,}</b></span>')
    return f'<div class="meta">{"".join(b)}</div>'


def alt_forms_html(note: dict) -> str:
    parts = []
    forms = [f for f in note.get("alt_forms", [])]
    reads = [r for r in note.get("alt_readings", [])]
    if forms:
        items = " ".join(f'<span class="af">{esc(f["text"])}</span>' for f in forms)
        parts.append(f'<span class="lbl">other forms</span> {items}')
    if reads:
        items = " ".join(f'<span class="af">{esc(r["text"])}</span>' for r in reads)
        parts.append(f'<span class="lbl">other readings</span> {items}')
    if not parts:
        return ""
    return f'<div class="altforms">{"&nbsp;&nbsp;".join(parts)}</div>'


# ---------- mnemonic image ----------
def image_html(note: dict) -> str:
    """The generated mnemonic image, or "" when this note hasn't got one.

    Empty is the normal case for two thirds of the deck (notes past the image
    limit), so the templates wrap this in {{#ImageHTML}} and a card without an
    image renders exactly as it did before Phase 3 existed."""
    media = note.get("image_media")
    if not media or note.get("image_status") != "complete":
        return ""
    # <img src="..."> with a bare filename is Anki's media mechanism: the file
    # lives in the collection's media folder, never at an absolute path (§44).
    return (f'<div class="mnemonic"><img src="{esc(media)}" '
            f'alt="{esc(note["expression"])}" loading="lazy"></div>')


# The id of the back template's sentence-furigana checkbox. The label lives in
# generated HTML (so it only appears when there is a sentence to toggle) while
# the checkbox itself lives in the template, so both have to agree on the name.
FURI_TOGGLE_ID = "furisent"


def sentence_html(s: dict) -> str:
    """One example: Japanese with ruby, English behind a tap.

    `furigana_html` is baked in by annotate.py because Anki has no morphological
    analyser; a note from an un-annotated source degrades to plain text."""
    jp = s.get("furigana_html") or esc(s.get("jpn", ""))
    marker = '<span class="tier4">auto-linked</span>' if s.get("source_tier") == 4 else ""
    return (f'<details class="sentence"><summary>{jp}{marker}</summary>'
            f'<div class="en">{esc(s["eng"])}</div></details>')


def sentence_main_html(note: dict) -> str:
    """The single best example, plus the furigana toggle that controls it.

    Sentences arrive ranked, so index 0 is the one to lead with; the rest go
    under Details. The toggle is emitted here rather than in the template so a
    word with no example doesn't offer a switch that controls nothing."""
    sents = note.get("sentences", [])
    if not sents:
        return (
            '<div class="section"><div class="section-title">Example</div>'
            '<div class="empty-note">No example sentences for this word yet.</div></div>'
        )
    return (
        '<div class="section"><div class="section-title">Example'
        f'<label class="furi-btn" for="{FURI_TOGGLE_ID}">ふりがな</label></div>'
        f'{sentence_html(sents[0])}</div>'
    )


def sentences_html(note: dict, start: int = 1) -> str:
    """The remaining examples, for the Details block. "" when there are none."""
    rest = note.get("sentences", [])[start:]
    if not rest:
        return ""
    items = "".join(sentence_html(s) for s in rest)
    return (
        '<div class="section"><div class="section-title">'
        f'More examples ({len(rest)})</div>{items}</div>'
    )


# ---------- tags ----------
def pos_category(pos_primary: str | None) -> str:
    p = pos_primary or ""
    if p.startswith("v"):
        return "verb"
    if p.startswith("n") or p == "pn":
        return "noun"
    if p.startswith("adj"):
        return "adjective"
    if p == "adv":
        return "adverb"
    if p.startswith("exp"):
        return "expression"
    return "other"


def freq_band(pos: int) -> str:
    if pos <= 5000:
        return "00-05k"
    if pos <= 10000:
        return "05-10k"
    if pos <= 20000:
        return "10-20k"
    if pos <= 30000:
        return "20-30k"
    return "30k+"


def note_tags(note: dict) -> list[str]:
    tags = [f"freq::{freq_band(note['freq_position'])}", f"pos::{pos_category(note.get('pos_primary'))}"]
    wc = filters.word_class(note)
    if wc:
        tags.append(f"class::{wc['key']}")
    # The badge in the corner, as a tag — so "tag:i-adj" builds a filtered deck
    # of exactly the words the badge marks. Flat rather than namespaced, to match
    # the label the card itself shows.
    adj = note.get("adjective")
    if adj:
        tags.append(adj["key"])
    verb = note.get("verb")
    if verb:
        tags.append(f"verb::group{verb['group']}")
    if note.get("_uk_display"):
        tags.append("usually-kana")
    if note.get("image_status") == "complete" and note.get("image_media"):
        tags.append("has-image")
    if note.get("jlpt"):
        tags.append(f"jlpt::N{note['jlpt']}")
    if note.get("is_common"):
        tags.append("common")
    if note["sentence_count"] == 0:
        tags.append("no-sentences")
    raw = set(note.get("tags_raw", []))
    for code in ("arch", "obs", "rare", "vulg", "obsc", "derog", "col", "sl", "hon", "hum"):
        if code in raw:
            tags.append(f"misc::{code}")
    return tags


def build_model() -> genanki.Model:
    fields = [
        {"name": "Sort"},
        {"name": "Expression"},
        {"name": "Reading"},
        {"name": "Furigana"},
        {"name": "HasKanji"},
        {"name": "MeaningPrompt"},
        {"name": "PosHint"},
        {"name": "MeaningHTML"},
        {"name": "MetaHTML"},
        {"name": "AltFormsHTML"},
        {"name": "PitchHTML"},
        {"name": "SentencesHTML"},
        # Appended, never inserted: Anki maps fields by position when it updates
        # an existing notetype, so adding at the end leaves the other 12 alone.
        {"name": "ImageHTML"},
        # v2 (simplified answer view + verb forms) — appended for the same reason.
        {"name": "PrimaryMeaning"},
        {"name": "SentenceMainHTML"},
        {"name": "VerbBadge"},
        {"name": "VerbFormsHTML"},
        # v3 (adjective type badge) — appended, for the same reason again.
        {"name": "AdjBadge"},
        # v4 (audio): [sound:...] or empty, so a word without audio is just silent.
        {"name": "WordAudio"},
        {"name": "SentenceAudio"},
    ]
    reading_front = (TPL / "reading_front.html").read_text(encoding="utf8")
    back = (TPL / "back.html").read_text(encoding="utf8")
    css = (TPL / "style.css").read_text(encoding="utf8")
    return genanki.Model(
        MODEL_ID,
        MODEL_NAME,
        fields=fields,
        templates=[
            {"name": "1 Recognition (read)", "qfmt": reading_front, "afmt": back},
        ],
        css=css,
        sort_field_index=0,
    )


FIELD_ORDER = [
    "Sort", "Expression", "Reading", "Furigana", "HasKanji", "MeaningPrompt",
    "PosHint", "MeaningHTML", "MetaHTML", "AltFormsHTML", "PitchHTML", "SentencesHTML",
    "ImageHTML",
    "PrimaryMeaning", "SentenceMainHTML", "VerbBadge", "VerbFormsHTML",
    "AdjBadge",
    "WordAudio", "SentenceAudio",
]


def word_audio_name(note: dict) -> str:
    return f"w{note['jmdict_id']}.mp3"


def sentence_audio_name(note: dict) -> str | None:
    s = (note.get("sentences") or [None])[0]
    return f"s{s['tatoeba_id']}.mp3" if s and s.get("tatoeba_id") else None


def audio_field(name: str | None) -> str:
    """[sound:...] when the file exists in the audio dir, else "" (silent card)."""
    return f"[sound:{name}]" if name and (Path(config.AUDIO_DIR) / name).exists() else ""


def build_fields(note: dict) -> dict:
    """The note fields as a name->value dict (also used by the preview)."""
    # Notes read from the curated snapshot are already annotated; one read
    # straight from notes.jsonl is not, and gets it here so both paths produce
    # the same card.
    annotate.ensure(note)
    return {
        # The deck's own order (order.py), not the corpus frequency: Anki sorts the
        # browser by this field, so "Sort" and card due agree.
        "Sort": str(note.get("curated_rank", note["freq_position"])).zfill(7),
        "Expression": esc(note["expression"]),
        "Reading": esc(note["reading"]),
        "Furigana": note["furigana_html"],  # already-safe ruby HTML from Phase 1
        "HasKanji": "1" if not note["is_kana_only"] else "",
        "MeaningPrompt": meaning_prompt_html(note),
        "PosHint": pos_hint(note),
        "MeaningHTML": meaning_full_html(note),
        "MetaHTML": meta_html(note),
        "AltFormsHTML": alt_forms_html(note),
        "PitchHTML": pitch_html(note["reading"], note.get("pitch", [])),
        "SentencesHTML": sentences_html(note),
        "ImageHTML": image_html(note),
        "PrimaryMeaning": primary_meaning_html(note),
        "SentenceMainHTML": sentence_main_html(note),
        "VerbBadge": verb_badge_html(note),
        "VerbFormsHTML": verb_forms_html(note),
        "AdjBadge": adj_badge_html(note),
        "WordAudio": audio_field(word_audio_name(note)),
        "SentenceAudio": audio_field(sentence_audio_name(note)),
    }


def make_note(
    model: genanki.Model, note: dict, due: int, guid_ns: str = "", extra_tags: tuple[str, ...] = ()
) -> genanki.Note:
    fields = build_fields(note)
    n = genanki.Note(
        model=model,
        guid=genanki.guid_for(guid_ns + note["jmdict_id"]),
        fields=[fields[name] for name in FIELD_ORDER],
        tags=note_tags(note) + list(extra_tags),
    )
    n.due = due
    return n


def split_into_subdecks(
    apkg_path: str, parent_id: int, parent_name: str, reading_name: str, meaning_name: str
) -> None:
    """genanki puts every card of a note into one deck. Reassign each card to a
    subdeck by template ordinal (ord 0 = Reading, ord 1 = Meaning) and register
    the two subdecks, so the deck imports as parent > {Reading, Meaning}. Card
    `due` (set from the freq rank) is untouched, so both subdecks share order."""
    tmp = tempfile.mkdtemp(prefix="jpvocab_apkg_")
    try:
        with zipfile.ZipFile(apkg_path) as z:
            z.extractall(tmp)
        import sqlite3

        col = os.path.join(tmp, "collection.anki2")
        db = sqlite3.connect(col)
        c = db.cursor()
        decks = json.loads(c.execute("SELECT decks FROM col").fetchone()[0])
        base = decks[str(parent_id)]

        def subdeck(did: int, name: str) -> dict:
            d = dict(base)
            d["id"] = did
            d["name"] = name
            d["collapsed"] = False
            return d

        decks[str(READING_DECK_ID)] = subdeck(READING_DECK_ID, reading_name)
        decks[str(MEANING_DECK_ID)] = subdeck(MEANING_DECK_ID, meaning_name)
        c.execute("UPDATE col SET decks = ?", (json.dumps(decks),))
        # only the main deck's cards are split; the exam subdeck keeps its own did
        c.execute("UPDATE cards SET did = ? WHERE did = ? AND ord = 0", (READING_DECK_ID, parent_id))
        c.execute("UPDATE cards SET did = ? WHERE did = ? AND ord = 1", (MEANING_DECK_ID, parent_id))
        db.commit()
        db.close()

        with zipfile.ZipFile(apkg_path, "w", zipfile.ZIP_DEFLATED) as z:
            for name in sorted(os.listdir(tmp)):
                z.write(os.path.join(tmp, name), name)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def is_precurated(input_path: str) -> bool:
    """Is this file already the curated snapshot (curate.py / enrich.py output)?

    Curating an already-curated file would be at best redundant and at worst
    subtly different — the homograph pre-scan sees a different corpus — so a
    file that carries curate.py's marker is taken as-is, in the order it is in.
    """
    with open(input_path, encoding="utf8") as fh:
        for line in fh:
            if line.strip():
                return "curated_rank" in json.loads(line)
    return False


def iter_deck_notes(input_path: str, cfg, count: int, precurated: bool, stats):
    """(rank, note) for the deck, from either input shape."""
    if not precurated:
        yield from curation.iter_curated(input_path, cfg, count, stats)
        return
    with open(input_path, encoding="utf8") as fh:
        for line in fh:
            if not line.strip():
                continue
            note = json.loads(line)
            stats.scanned += 1
            stats.kept += 1
            stats.last_rank = note["freq_position"]
            yield stats.kept, note
            if count and stats.kept >= count:
                return


def build_exam_deck(exam_deck: genanki.Deck, model: genanki.Model, input_path: str, cfg,
                    precurated: bool = False) -> int:
    """Opt-in: a self-contained subdeck of every curated N5-N3 word (freq order)."""
    n = 0
    with open(input_path, encoding="utf8") as fh:
        for line in fh:
            if not line.strip():
                continue
            note = json.loads(line)
            if note.get("jlpt") not in (3, 4, 5):
                continue
            if not precurated:
                if filters.exclusion_reason(note, cfg):
                    continue
                note = filters.apply_display(note, cfg)
            n += 1
            exam_deck.add_note(make_note(model, note, due=n, guid_ns="n3exam:", extra_tags=("exam",)))
    return n


def collect_audio(notes_seen: list) -> list:
    """The mp3 files that exist for these notes (a note with none is silent)."""
    out, seen = [], set()
    for note in notes_seen:
        for name in (word_audio_name(note), sentence_audio_name(note)):
            p = Path(config.AUDIO_DIR) / name if name else None
            if p and name not in seen and p.exists():
                seen.add(name)
                out.append(p)
    return out


def collect_media(notes_seen: list) -> list:
    """The image files to pack into the .apkg.

    `image_path` is the optimized JPEG (the PNG stays behind as the generation
    source), and it is stored under exactly the name Anki should use, so genanki
    can take the path as-is — genanki names media by basename. Existence is
    checked here so a stale record can never become a broken media reference
    (§44), and a name mismatch is caught rather than silently shipped."""
    media, missing, mismatched = [], 0, 0
    for note in notes_seen:
        if note.get("image_status") != "complete":
            continue
        path, name = note.get("image_path"), note.get("image_media")
        if not path or not name:
            continue
        src = Path(path)
        if not src.is_absolute():
            src = ROOT / src
        if not src.exists():
            missing += 1
            continue
        if src.name != name:
            mismatched += 1
            continue
        media.append(src)
    if missing:
        print(f"  warning: {missing} note(s) claim an image that is not on disk — "
              f"they are packaged without one (re-run enrich.py to re-check).",
              file=sys.stderr)
    if mismatched:
        print(f"  warning: {mismatched} note(s) have a media filename that does not "
              f"match the file on disk — skipped.", file=sys.stderr)
    return media


def main() -> int:
    default_input = (config.ENRICHED_JSONL if Path(config.ENRICHED_JSONL).exists()
                     else config.NOTES_JSONL)
    ap = argparse.ArgumentParser(
        description="Build a curated Anki deck from the enriched notes (or Phase 1's notes.jsonl).")
    ap.add_argument("--input", default=str(default_input),
                    help="notes_with_images.jsonl if it exists, else notes.jsonl")
    ap.add_argument("--count", type=int, default=30000, help="target number of curated notes (scans deeper to backfill filtered ones)")
    ap.add_argument("--output", default=str(config.APKG_PATH))
    ap.add_argument("--no-images", action="store_true",
                    help="build the deck without packaging any images")
    ap.add_argument("--deck-name", default="Kaze JP Core")
    ap.add_argument("--reading-subdeck", default="1 Reading", help="child name under the parent deck")
    ap.add_argument("--meaning-subdeck", default="2 Meaning", help="child name under the parent deck")
    ap.add_argument("--exam-subdeck", default="3 N5-N3 Exam", help="child name for the (opt-in) JLPT subdeck")
    ap.add_argument("--split", action="store_true",
                    help="old v1-v3 layout: Reading/Meaning subdecks (meaningless with one card per note)")
    ap.add_argument("--no-audio", action="store_true", help="build the deck without audio")
    ap.add_argument("--n3-exam", action="store_true", help="also add a guaranteed N5-N3 exam subdeck (off by default)")
    # optimization phase (all filters on by default; toggle off individually)
    curation.add_filter_args(ap)
    args = ap.parse_args()

    precurated = is_precurated(args.input)
    print(f"input: {args.input}" + (" (already curated — using as-is)" if precurated
                                    else " (curating on the fly)"))
    # The pre-scan behind the homograph freq-leak filter is only meaningful over
    # the whole corpus, and is only needed when we curate here.
    cfg = (filters.FilterConfig() if precurated
           else curation.config_from_args(args, args.input))

    model = build_model()
    main_deck = genanki.Deck(DECK_ID, args.deck_name)

    stats = curation.CurationStats()
    notes_seen = []
    for n_notes, note in iter_deck_notes(args.input, cfg, args.count, precurated, stats):
        # due = dense rank -> both cards share it, so Reading & Meaning stay in lockstep
        main_deck.add_note(make_note(model, note, due=n_notes))
        notes_seen.append(note)
        if n_notes % 5000 == 0:
            print(f"  {n_notes:,} notes...", file=sys.stderr)
    n_notes = stats.kept

    args.no_split = not args.split
    want_exam = args.n3_exam and not args.no_split
    exam_deck = genanki.Deck(EXAM_DECK_ID, f"{args.deck_name}::{args.exam_subdeck}")
    exam_notes = build_exam_deck(exam_deck, model, args.input, cfg, precurated) if want_exam else 0

    media = collect_media(notes_seen) if not args.no_images else []
    audio = collect_audio(notes_seen) if not args.no_audio else []
    media += audio
    os.makedirs(os.path.dirname(args.output), exist_ok=True)
    decks = [main_deck] + ([exam_deck] if exam_notes else [])
    genanki.Package(decks, media_files=[str(p) for p in media]).write_to_file(args.output)
    if not args.no_split:
        split_into_subdecks(
            args.output,
            DECK_ID,
            args.deck_name,
            f"{args.deck_name}::{args.reading_subdeck}",
            f"{args.deck_name}::{args.meaning_subdeck}",
        )

    size = os.path.getsize(args.output) / 1e6
    if precurated:
        print(f"read {stats.scanned:,} curated notes (down to freq #{stats.last_rank:,})")
    else:
        print(f"scanned {stats.scanned:,} (down to freq #{stats.last_rank:,}) | "
              f"excluded {stats.dropped:,} ({dict(stats.excluded)})")
    print(f"main: {n_notes:,} notes / {n_notes:,} cards", end="")
    if exam_notes:
        print(f" | exam subdeck: {exam_notes:,} N5-N3 words / {exam_notes * 2:,} cards", end="")
    media_bytes = sum(p.stat().st_size for p in media)
    print(f"\nmedia: {len(media) - len(audio):,} image(s) + {len(audio):,} audio file(s) packaged "
          f"({media_bytes / 1e6:.1f} MB)")
    print(f"wrote -> {args.output} ({size:.1f} MB)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
