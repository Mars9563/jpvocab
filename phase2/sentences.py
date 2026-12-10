"""Choose the example sentences for each note, easiest first.

Phase 1 (src/score.ts) ranks a note's candidate sentences by source tier, then
length, and only then by how rare the *other* words are, using the words its own
tokenizer happened to link. Two things go wrong: a hand-curated sentence full of
rare words beats a plain one, and the rare words are often not linked at all
(交信 and 即死 are invisible to it), so the "difficulty" it sees is flattering.

This stage re-selects from the same Phase 1 database with the learner in mind:

  1. DIFFICULTY first. Every candidate is tokenised here (MeCab/UniDic) and each
     content word is looked up in the *deck order the learner actually studies*,
     not raw corpus frequency (which calls 殺す easy and 駅 hard). For a note at
     deck position R a word is "hard" when it sits beyond max(FLOOR, 2R), or is
     unknown. Sentences with 0 hard words beat 1, which beat 2, and so on.
     Names (トム, メアリー) and numbers are not vocabulary difficulty and are
     skipped.
  2. SENSE next. The card's headline meaning is sense 1; a sentence tagged with
     that sense (or untagged) beats one tagged with a later sense, so 出 does not
     lead with its 'family origin' meaning.
  3. Then Phase 1's tier (curated Tatoeba before auto-linked), a flashcard-sized
     length band, and the plain hardest-word rank as a tiebreak.

Everything is read from data/jpvocab.db read-only; notes.jsonl is untouched.
"""
from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path

FLOOR = 1200          # words inside the first FLOOR cards are never "hard"
CEILING_MULT = 2.0    # ...and neither is anything inside 2x the note's own position
MAX_PER_NOTE = 5
GOOD_MIN_LEN, GOOD_MAX_LEN = 8, 30
TOO_LONG = 45         # beyond this the sentence counts as one more hard word
UNKNOWN = 10**9

# MeCab (UniDic) first-level parts of speech that carry no vocabulary load.
_SKIP_POS1 = {"助詞", "助動詞", "補助記号", "記号", "空白", "接頭辞"}
_ASCIIISH = re.compile(r"^[0-9０-９A-Za-zＡ-Ｚａ-ｚ%％.,:：/／+\-]+$")


def _hira(text: str) -> str:
    return "".join(chr(ord(c) - 0x60) if "ァ" <= c <= "ヶ" else c for c in text)


@dataclass
class Resources:
    text: dict[int, tuple[str, str, int]]                    # sid -> (jpn, eng, tatoeba id)
    freq: dict[int, int]                                     # entry id -> corpus position
    forms: dict[str, set[int]]                               # written form -> entry ids
    entry_forms: dict[int, set[str]]                         # entry id -> written forms
    rank_of: dict[int, int] = field(default_factory=dict)    # entry id -> deck position
    word_rank: dict[str, int] = field(default_factory=dict)  # written form -> best position
    _tagger: object = None
    _cache: dict[str, list[tuple[str, int]]] = field(default_factory=dict)


def load_resources(db_path: str | Path) -> Resources:
    db = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    text = {sid: (jpn, eng, tid) for sid, jpn, eng, tid in db.execute(
        "SELECT sentence_id, jpn_text, eng_text, tatoeba_jpn_id FROM sentence")}
    freq = dict(db.execute("SELECT entry_id, freq_position FROM ranking"))
    forms: dict[str, set[int]] = {}
    entry_forms: dict[int, set[str]] = {}
    for eid, written, reading in db.execute("SELECT entry_id, written, reading FROM form"):
        for w in (written, _hira(reading)):
            forms.setdefault(w, set()).add(eid)
            entry_forms.setdefault(eid, set()).add(w)
    db.close()
    import fugashi  # noqa: PLC0415 — build-time dependency, like annotate.py
    res = Resources(text=text, freq=freq, forms=forms, entry_forms=entry_forms)
    res._tagger = fugashi.Tagger()
    return res


def set_deck_order(res: Resources, notes: list[dict]) -> None:
    """Tell the scorer where each word sits in the deck being built."""
    res.rank_of = {int(n["jmdict_id"]): n["curated_rank"] for n in notes}
    res.word_rank = {}
    res._cache = {}
    for w, eids in res.forms.items():
        res.word_rank[w] = min((res.rank_of.get(e) or res.freq.get(e, UNKNOWN)) for e in eids)


def ceiling_for(position: int) -> int:
    return max(FLOOR, int(CEILING_MULT * position))


def content_words(res: Resources, text: str) -> list[tuple[str, int]]:
    """[(lemma, deck position)] for each vocabulary-bearing word in `text`.
    A word the dictionary does not know gets UNKNOWN (always hard)."""
    hit = res._cache.get(text)
    if hit is not None:
        return hit
    out: list[tuple[str, int]] = []
    for tok in res._tagger(text):
        f = tok.feature
        pos1 = getattr(f, "pos1", None) or ""
        if pos1 in _SKIP_POS1 or _ASCIIISH.match(tok.surface):
            continue
        pos2 = getattr(f, "pos2", None) or ""
        if pos1 == "名詞" and pos2 in ("固有名詞", "数詞"):
            continue                      # names and numbers: not vocabulary load
        lemma = (getattr(f, "lemma", None) or tok.surface).split("-")[0]
        keys = (lemma, tok.surface, _hira(getattr(f, "lForm", None) or ""))
        rank = min((res.word_rank[k] for k in keys if k in res.word_rank), default=UNKNOWN)
        out.append((lemma, rank))
    res._cache[text] = out
    return out


def _length_penalty(n: int) -> int:
    return max(0, GOOD_MIN_LEN - n) + max(0, n - GOOD_MAX_LEN)


def other_ranks(res: Resources, eid: int, jpn: str) -> list[int]:
    own = res.entry_forms.get(eid, set())
    return [r for lemma, r in content_words(res, jpn) if lemma not in own]


def hard_count(res: Resources, eid: int, position: int, jpn: str) -> int:
    ceiling = ceiling_for(position)
    return sum(1 for r in other_ranks(res, eid, jpn) if r > ceiling)


def score_candidate(res: Resources, eid: int, position: int, cand: dict) -> tuple:
    """Sort key for one candidate sentence (smaller is better)."""
    hard = hard_count(res, eid, position, cand["jpn"])
    if len(cand["jpn"]) > TOO_LONG:
        hard += 1
    sense_miss = 0 if cand["sense_index"] in (None, 1) else 1
    return (min(hard, 4), sense_miss, cand["source_tier"], _length_penalty(len(cand["jpn"])),
            max(other_ranks(res, eid, cand["jpn"]), default=0), cand["sid"])


def select_for_note(res: Resources, eid: int, position: int, rows: list[tuple],
                    limit: int = MAX_PER_NOTE) -> list[dict]:
    """rows: (sense_index, sentence_id, surface_form, is_good_example, source_tier)."""
    cands = []
    for sense_index, sid, surface, good, tier in rows:
        t = res.text.get(sid)
        if not t or not t[0] or not t[1]:
            continue
        cands.append({"sid": sid, "jpn": t[0], "eng": t[1], "tatoeba_id": t[2],
                      "sense_index": sense_index, "surface_form": surface,
                      "is_good_example": bool(good), "source_tier": tier})
    cands.sort(key=lambda c: score_candidate(res, eid, position, c))
    out, seen = [], set()
    for c in cands:
        if c["jpn"] in seen:
            continue
        seen.add(c["jpn"])
        out.append({k: c[k] for k in ("jpn", "eng", "tatoeba_id", "source_tier",
                                      "is_good_example", "surface_form", "sense_index")})
        if len(out) >= limit:
            break
    return out


def resentence(notes: list[dict], db_path: str | Path, res: Resources | None = None) -> dict:
    """Replace every note's `sentences` in place. `notes` must already be in deck
    order with `curated_rank` set. Returns before/after statistics for the lead
    sentence of the first 1,000 notes."""
    res = res or load_resources(db_path)
    set_deck_order(res, notes)
    db = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    q = ("SELECT s.sense_index, ss.sentence_id, ss.surface_form, ss.is_good_example, ss.source_tier "
         "FROM sense_sentence ss LEFT JOIN sense s ON s.sense_id = ss.sense_id WHERE ss.entry_id = ?")
    stats = {"measured": 0, "hard_before": 0, "hard_after": 0, "clean_before": 0, "clean_after": 0}
    for n in notes:
        eid, pos = int(n["jmdict_id"]), n["curated_rank"]
        old = n.get("sentences") or []
        new = select_for_note(res, eid, pos, db.execute(q, (eid,)).fetchall())
        if pos <= 1000 and old and new:
            hb = hard_count(res, eid, pos, old[0]["jpn"])
            ha = hard_count(res, eid, pos, new[0]["jpn"])
            stats["measured"] += 1
            stats["hard_before"] += hb
            stats["hard_after"] += ha
            stats["clean_before"] += hb == 0
            stats["clean_after"] += ha == 0
        n["sentences"] = new
        n["sentence_count"] = len(new)
    db.close()
    return stats
