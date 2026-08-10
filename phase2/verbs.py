#!/usr/bin/env python3
"""Verb group and polite (ます) form, derived from JMdict's own POS codes.

No external conjugation dataset is needed, and none was downloaded: JMdict
already states each verb's conjugation class exactly ("v5k" = godan, k-row;
"v1" = ichidan; "vk" = the 来る irregular). That is strictly better than a
scraped table — it is the same source the rest of the deck is built from, it
covers every entry, and it cannot disagree with the POS chips shown on the card.

Two things come out of it:

  group   the textbook 1 / 2 / 3 learners are taught (五段 / 一段 / 不規則),
          shown as a badge in the card's top-right corner
  masu    the polite form of both the written form and the reading, e.g.
          書く・かく -> 書きます・かきます

The ます-stem is the one conjugation that is completely regular within a class,
which is why it is the one we generate: it is a lookup on the final kana, not a
guess. Anything we cannot conjugate with certainty (classical 二段/四段 verbs,
the archaic ラ変) returns no forms rather than a plausible-looking invention.
"""
from __future__ import annotations

import japanese

# ─────────────────────────── conjugation classes ────────────────────────────
# The godan ます-stem: the dictionary form's final う-row kana moves to い-row.
GODAN_STEM = {
    "う": "い", "く": "き", "ぐ": "ぎ", "す": "し", "つ": "ち",
    "ぬ": "に", "ぶ": "び", "む": "み", "る": "り",
}

# `label` is what the card badge shows and `sub` is the line under it. The badge
# is in English because the group number alone ("G1") says nothing about how the
# verb behaves, and 五段 is unreadable to exactly the beginner who needs it most.
# The Japanese term is kept for the Details panel, which is where you go when you
# already know what you are looking at.
GROUPS = {
    1: {"label": "Godan", "sub": "group 1", "jp": "五段", "en": "godan (u-verb)"},
    2: {"label": "Ichidan", "sub": "group 2", "jp": "一段", "en": "ichidan (ru-verb)"},
    3: {"label": "Exception/special", "sub": "group 3", "jp": "不規則", "en": "irregular"},
}

# key -> (group, how the ます-form is built). Order of the checks in classify()
# matters: the more specific code wins over the v5*/v1 family it looks like.
ICHIDAN = {"v1", "v1-s"}
# vs-c ("su verb - precursor to modern suru") is deliberately absent: 愛す and
# 適す carry it alongside v5s, but it only records where the verb came from —
# they conjugate as ordinary godan す verbs today (愛します, not 愛します via する).
SURU = {"vs-i", "vs-s"}
CLASSICAL_PREFIXES = ("v2", "v4")


def classify(pos: set[str]) -> dict | None:
    """{group, key, jp, ...} for a set of JMdict POS codes, or None.

    None means "not a verb we can present": transitivity markers alone (vt/vi),
    classical classes, and the archaic ラ変 all fall through here."""
    if pos & ICHIDAN:
        return _cls(2, "ichidan")
    if "vz" in pos:                       # 論ずる -> 論じます
        return _cls(3, "zuru")
    if "vk" in pos:                       # 来る -> 来ます (くる -> きます)
        return _cls(3, "kuru")
    if pos & SURU:                        # する / 察する -> します
        return _cls(3, "suru")
    if "v5aru" in pos:                    # いらっしゃる -> いらっしゃいます
        return _cls(1, "aru-special")
    if any(p.startswith("v5") for p in pos):
        return _cls(1, "godan")
    if "vn" in pos:                       # 往ぬ -> 往にます (irregular elsewhere)
        return _cls(3, "godan")
    if "vs" in pos:                       # noun + する; the noun is not itself a verb
        return _cls(3, "suru-noun")
    if "vr" in pos or any(p.startswith(CLASSICAL_PREFIXES) for p in pos):
        return None                       # classical: no modern ます form
    return None


def _cls(group: int, key: str) -> dict:
    g = GROUPS[group]
    return {"group": group, "key": key, "label": g["label"], "sub": g["sub"],
            "jp": g["jp"], "en": g["en"]}


def masu_form(word: str, key: str, is_reading: bool = False) -> str | None:
    """The ます-form of `word`, or None when its ending doesn't fit its class.

    `is_reading` only matters for 来る, the one verb whose kanji is read
    differently in the two forms (くる -> きます, while 来る -> 来ます)."""
    if not word:
        return None
    if key == "ichidan":
        return word[:-1] + "ます" if word.endswith("る") else None
    if key == "zuru":
        return word[:-2] + "じます" if word.endswith("ずる") else None
    if key == "kuru":
        if is_reading:
            # ...くる -> ...きます; the reading is where the irregularity shows.
            return word[:-2] + "きます" if word.endswith("くる") else None
        return word[:-1] + "ます" if word.endswith("る") else None
    if key in ("suru", "suru-noun"):
        if word.endswith("する"):
            return word[:-2] + "します"
        if key == "suru-noun":            # 勉強 -> 勉強します
            return word + "します"
        return word[:-1] + "ます" if word.endswith("る") else None
    if key == "aru-special":
        return word[:-1] + "います" if word.endswith("る") else None
    if key == "godan":
        stem = GODAN_STEM.get(word[-1])
        return word[:-1] + stem + "ます" if stem else None
    return None


def dictionary_form(word: str, key: str) -> str:
    """The citation form as a learner would write it. Only する-nouns differ:
    JMdict's headword for 勉強 is the noun, but the verb is 勉強する."""
    if key == "suru-noun" and not word.endswith("する"):
        return word + "する"
    return word


# ──────────────────────────────── note API ──────────────────────────────────
def is_verb(note: dict) -> bool:
    """Is this note primarily a verb? A する-noun (勉強) is a noun that also
    takes する — it gets no verb badge, because that is what it is."""
    return (note.get("pos_primary") or "").startswith("v")


def verb_info(note: dict) -> dict | None:
    """Verb group + dictionary/ます forms for a note, or None.

    Reads the *displayed* headword, so a usually-kana verb that curation
    rewrote to kana (出来る -> できる) conjugates the form the card shows."""
    if not is_verb(note):
        return None
    pos = {p for s in note.get("senses", []) for p in s.get("pos", [])}
    cls = classify(pos)
    if cls is None:
        return None

    written = dictionary_form(note["expression"], cls["key"])
    reading = dictionary_form(note["reading"], cls["key"])
    masu_w = masu_form(written, cls["key"])
    masu_r = masu_form(reading, cls["key"], is_reading=True)
    if not masu_w or not masu_r:
        # The class is known but the ending doesn't fit it (bad data, or an
        # entry whose headword isn't a citation form). Badge yes, forms no.
        return {**cls, "dictionary": written, "dictionary_reading": reading,
                "dictionary_ruby": japanese.ruby_html(written, reading),
                "masu": None, "masu_reading": None, "masu_ruby": None}
    return {
        **cls,
        "dictionary": written,
        "dictionary_reading": reading,
        "dictionary_ruby": japanese.ruby_html(written, reading),
        "masu": masu_w,
        "masu_reading": masu_r,
        "masu_ruby": japanese.ruby_html(masu_w, masu_r),
    }
