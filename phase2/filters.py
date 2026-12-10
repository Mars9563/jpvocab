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
import re
from dataclasses import dataclass, field

import overrides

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
    # (rank_jpdb, rank_bccwj) -> every entry holding exactly that pair. Two
    # *different* entries sharing both ranks means one of them inherited the
    # rank from the other (a kana-key collision in the frequency lists), because
    # real words do not tie on two independent corpora. See rank_alias_reason().
    alias_groups: dict[tuple[int, int], list[dict]] = field(default_factory=dict)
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


def build_alias_index(path: str) -> dict[tuple[int, int], list[dict]]:
    """Pre-scan notes.jsonl for entries that tie on BOTH frequency ranks.

    Only groups of two or more are kept, and only the fields the rules need."""
    import json

    groups: dict[tuple[int, int], list[dict]] = {}
    with open(path, encoding="utf8") as f:
        for line in f:
            n = json.loads(line)
            rj, rb = n["rank_jpdb"], n["rank_bccwj"]
            if rj is None or rb is None:
                continue
            groups.setdefault((rj, rb), []).append({
                "id": n["jmdict_id"], "expression": n["expression"], "reading": n["reading"],
                "common": bool(n["is_common"]), "freq": n["freq_position"],
                "pos": n.get("pos_primary"),
            })
    return {k: v for k, v in groups.items() if len(v) > 1}


def _alias_peers(note: dict, cfg: FilterConfig) -> list[dict]:
    key = (note["rank_jpdb"], note["rank_bccwj"])
    if key[0] is None or key[1] is None:
        return []
    return [m for m in cfg.alias_groups.get(key, ()) if m["id"] != note["jmdict_id"]]


def rank_alias_reason(note: dict, cfg: FilterConfig) -> bool:
    """A NON-common entry that ties on both ranks with another entry is an alias
    that borrowed the rank (いなご and こうのとり held 斯う's #118-121 position,
    ん borrowed ぬ's). It is dropped when the peer is common, or the peer is the
    same rank but a different word that comes first. Same-spelling duplicates
    (バス ×3) are not this rule's business: curation.dedupe handles those."""
    if note["is_common"]:
        return False
    for m in _alias_peers(note, cfg):
        if m["common"]:
            return True
        if m["freq"] < note["freq_position"] and m["expression"] != note["expression"]:
            return True
    return False


def borrows_function_word_rank(note: dict, cfg: FilterConfig) -> bool:
    """A COMMON entry that ties on both ranks with a particle/auxiliary of the
    same reading: 出 (で) holds the particle で's rank 8 and used to be card #1.
    The word is real, so it is kept but sorted as rare (order.py)."""
    if not note["is_common"]:
        return False
    return any(m["reading"] == note["reading"] and m["pos"] in (GRAMMAR_EXCLUDE_POS | {"int"})
               for m in _alias_peers(note, cfg))


_FULLWIDTH_DIGITS = re.compile(r"^[０-９]+$")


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
        if (note["expression"], note["reading"]) in overrides.DROP:
            return "blocklist"
        if _FULLWIDTH_DIGITS.match(note["expression"]):
            return "numeral"   # ３０ is a number, not a word; 三十 is the word
        if rank_alias_reason(note, cfg):
            return "rank-alias"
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
