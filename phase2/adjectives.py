#!/usr/bin/env python3
"""Adjective type, derived from JMdict's own POS codes.

Japanese has two adjective classes a learner has to keep apart, because they
inflect and attach differently:

    i-adj    形容詞      高い       -> 高くない, 高かった, 高い人
    na-adj   形容動詞    静か       -> 静かじゃない, 静かだった, 静かな人

JMdict states which one an entry is (`adj-i` / `adj-na`), so this is a lookup,
not an inference — the same approach `verbs.py` takes, and for the same reason.

Everything else JMdict labels "adj-" is deliberately *not* one of these two:

    adj-no    noun that takes の (最高の)     — a noun, grammatically
    adj-pn    pre-noun adjectival (この, その) — never inflects
    adj-t     'taru' adjective                — a separate, largely literary class
    adj-f     noun or verb acting prenominally

Tagging those as i/na-adjectives would teach the learner the wrong inflection,
so they get no type at all.
"""
from __future__ import annotations

TYPES = {
    "i": {"key": "i-adj", "label": "i-adj", "jp": "形容詞", "en": "i-adjective"},
    "na": {"key": "na-adj", "label": "na-adj", "jp": "形容動詞", "en": "na-adjective"},
}

# adj-ix is the よい/いい irregular; it inflects as an i-adjective.
I_POS = {"adj-i", "adj-ix"}
NA_POS = {"adj-na"}


def is_adjective(note: dict) -> bool:
    """Is this note primarily an adjective?

    Mirrors verbs.is_verb: a noun that happens to also work as a na-adjective
    (490 of the curated 30,000) is a noun, and gets no adjective badge."""
    return (note.get("pos_primary") or "").startswith("adj")


def classify(pos: set[str]) -> dict | None:
    """{key, label, jp, en} for a set of JMdict POS codes, or None."""
    if pos & I_POS:
        return dict(TYPES["i"])
    if pos & NA_POS:
        return dict(TYPES["na"])
    return None


def adj_info(note: dict) -> dict | None:
    """The adjective type for a note, or None when it has no i/na class."""
    if not is_adjective(note):
        return None
    return classify({p for s in note.get("senses", []) for p in s.get("pos", [])})
