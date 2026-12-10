"""Hand-maintained exceptions to the automatic curation.

Everything here is a *last resort*: the generic rules in filters.py and
order.py handle the classes of problem, and an entry only belongs in this file
when the data is wrong in a way no rule can see. Every entry says why, so the
list can be audited and pruned. Keys are (written form in JMdict, reading) of
the *raw* Phase 1 note, before the usually-kana display swap.
"""
from __future__ import annotations

# Dropped from the deck entirely.
DROP: dict[tuple[str, str], str] = {
    ("ン", "ン"): "bare katakana n; inherited the frequency of the sound ん, not a word",
}

# Kept, but the frequency rank it inherited is wrong, so it sorts as a rare
# word instead of a top-500 word. Used when the entry is a real word.
DEMOTE: dict[tuple[str, str], str] = {
    ("南瓜", "かぼちゃ"): "pumpkin held なんか's exact JPDB and BCCWJ ranks (rank #445 → really ~10k)",
}
