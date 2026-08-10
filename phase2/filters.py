"""Optimization phase — curate the deck view (Phase 1 keeps everything).

Removes items that don't belong on a vocabulary flashcard, using JMdict's own
part-of-speech / misc tags:
  - grammar     particles (prt) and auxiliaries/conjugations (aux, aux-v,
                aux-adj, copula) — these are grammar, learned in sentences.
  - obscure     archaic / obsolete / rare senses (arch, obs, obsc, rare).
  - offensive   vulgar / derogatory / X-rated (vulg, derog, X) — e.g. 貴様, 手前.
  - fields      niche jargon (med, law, ...) — OFF by default; frequency
                already deprioritizes it.

Also, for usually-kana words (misc `uk`, e.g. 有難う, 其れ) it shows the kana as
the headword — the way natives actually write them — and drops the pointless
"read the kanji" card.

Everything is toggleable from gen_deck.py's CLI; nothing here mutates the DB.
"""
from __future__ import annotations

import html
from dataclasses import dataclass, field

# pos_primary values that mark an entry as grammar, not vocabulary (excluded
# regardless of the common flag): particles, auxiliaries, copula, and
# expression/grammar-patterns (のだ, という, のです). Conjunctions, counters and
# interjections are kept — they are genuine vocabulary.
GRAMMAR_EXCLUDE_POS = {"prt", "aux", "aux-v", "aux-adj", "cop", "cop-da", "exp"}
OBSCURE_MISC = {"arch", "obs", "obsc", "rare"}
OFFENSIVE_MISC = {"vulg", "derog", "X"}
# Pure function/bound POS: never a "vocabulary word" to drill on its own.
FUNCTIONAL_POS = {
    "prt", "aux", "aux-v", "aux-adj", "cop", "cop-da",
    "exp", "conj", "int", "ctr", "suf", "pref", "adj-pn",
}


@dataclass
class FilterConfig:
    grammar: bool = True
    obscure: bool = True
    offensive: bool = True
    interjections: bool = True  # drop int-primary entries (はあ, おい, ありがとう...)
    uk_display: bool = True
    tighten: bool = True        # drop function-word noise + homograph freq-leaks
    leak_rank: int = 10000      # non-common/non-JLPT above this rank = suspected leak
    # (reading -> set of exact freq ranks held by COMMON entries); a non-common
    # entry that matches one is a homograph that inherited that rank. Built once
    # via build_common_rank_index() and injected here.
    common_jpdb: dict[str, set[int]] = field(default_factory=dict)
    common_bccwj: dict[str, set[int]] = field(default_factory=dict)
    drop_fields: set[str] = field(default_factory=set)


def build_common_rank_index(path: str) -> tuple[dict[str, set[int]], dict[str, set[int]]]:
    """Pre-scan notes.jsonl: for each reading, the exact JPDB/BCCWJ ranks that
    JMdict-"common" entries hold. Used to detect homograph frequency-leaks."""
    import json

    cj: dict[str, set[int]] = {}
    cb: dict[str, set[int]] = {}
    with open(path, encoding="utf8") as f:
        for line in f:
            n = json.loads(line)
            if not n["is_common"]:
                continue
            r = n["reading"]
            if n["rank_jpdb"] is not None:
                cj.setdefault(r, set()).add(n["rank_jpdb"])
            if n["rank_bccwj"] is not None:
                cb.setdefault(r, set()).add(n["rank_bccwj"])
    return cj, cb


def is_homograph_leak(note: dict, cfg: FilterConfig) -> bool:
    """A non-common entry whose exact JPDB or BCCWJ rank equals that of a COMMON
    entry sharing its reading inherited that rank via a kana homograph collision
    (と=Turkey shares と/rank-5 with the particle). Targeted: legit uncommon
    words (お互い, いつか, おかげ) have their own ranks and never match."""
    if note["is_common"]:
        return False
    r = note["reading"]
    rj, rb = note["rank_jpdb"], note["rank_bccwj"]
    if rj is not None and rj in cfg.common_jpdb.get(r, ()):
        return True
    if rb is not None and rb in cfg.common_bccwj.get(r, ()):
        return True
    return False


def exclusion_reason(note: dict, cfg: FilterConfig) -> str | None:
    """Return why this note should be dropped from the deck, or None to keep."""
    senses = note["senses"]
    if not senses:
        return None
    s0 = senses[0]
    if cfg.grammar and note.get("pos_primary") in GRAMMAR_EXCLUDE_POS:
        return "grammar"
    if cfg.interjections and note.get("pos_primary") == "int":
        return "interjection"
    m0 = set(s0["misc"])
    if cfg.obscure and (m0 & OBSCURE_MISC):
        return "obscure"
    if cfg.offensive and (m0 & OFFENSIVE_MISC):
        return "offensive"
    if cfg.drop_fields:
        fields_used = {f for s in senses for f in s["field"]}
        if fields_used & cfg.drop_fields:
            return "field"
    if cfg.tighten:
        # Targeted homograph freq-leak: exact rank shared with a common homograph
        # (fires even when the leak also inherited a JLPT tag, e.g. 土=Turkey N1).
        if is_homograph_leak(note, cfg):
            return "freq-leak"
        # Remaining noise: an entry that is neither common nor JLPT-listed, and
        # is either a pure function/bound word or implausibly high-ranked.
        if not note["is_common"] and not note.get("jlpt"):
            pos = {p for s in senses for p in s["pos"]}
            if pos and pos <= FUNCTIONAL_POS:
                return "function-word"
            if note["freq_position"] <= cfg.leak_rank:
                return "freq-leak"
    return None


def apply_display(note: dict, cfg: FilterConfig) -> dict:
    """For usually-kana words, present the kana headword and drop the kanji-
    reading card. Mutates and returns the note."""
    if not cfg.uk_display or note["is_kana_only"] or not note["senses"]:
        return note
    if "uk" in note["senses"][0]["misc"]:
        kanji = note["expression"]
        note["expression"] = note["reading"]
        note["furigana_html"] = html.escape(note["reading"], quote=False)
        note["is_kana_only"] = True  # => no recognition (read-the-kanji) card
        note["alt_forms"] = [{"text": kanji, "common": bool(note["is_common"]), "tags": []}] + note.get(
            "alt_forms", []
        )
        note["_uk_display"] = True
    return note


# ---------- verb / word class (the "godan / ichidan / irregular" ask) ----------
def word_class(note: dict) -> dict | None:
    """Friendly conjugation class from JMdict POS codes, plus transitivity."""
    pos = {p for s in note["senses"] for p in s["pos"]}
    label = jp = key = None
    if "v1" in pos or "v1-s" in pos:
        label, jp, key = "Ichidan", "一段", "ichidan"
    elif any(p.startswith("v5") for p in pos):
        label, jp, key = "Godan", "五段", "godan"
    elif "vz" in pos:
        label, jp, key = "Ichidan", "ずる", "ichidan"
    elif "vk" in pos:
        label, jp, key = "Irregular", "来る", "irregular"
    elif "vs-i" in pos or "vs-s" in pos:
        label, jp, key = "Irregular", "する", "irregular"
    elif "vs" in pos:
        label, jp, key = "Suru-verb", "する", "suru"
    elif any(p in pos for p in ("vn", "vr")) or any(p.startswith(("v2", "v4")) for p in pos):
        label, jp, key = "Irregular", "", "irregular"
    elif "adj-i" in pos or "adj-ix" in pos:
        label, jp, key = "i-adjective", "い", "adj-i"
    elif "adj-na" in pos:
        label, jp, key = "na-adjective", "な", "adj-na"
    else:
        return None
    trans = "transitive" if "vt" in pos else ("intransitive" if "vi" in pos else None)
    return {"label": label, "jp": jp, "key": key, "trans": trans}
