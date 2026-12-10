"""The study order of the deck.

Phase 1 ranks every word by how often it appears in corpora that lean towards
anime, novels and web text (JPDB + BCCWJ). That is a fine spine for reading
those, but a poor order for someone studying for the JLPT and living in Japan:
殺す sat at #425 while 犬 was #905, 駅 #935, 電車 #1851 and 月曜日 #9052.

The fix is a *blend*, not a replacement. Each word keeps its frequency position
and the JLPT level tag pulls the exam vocabulary forward by a fixed factor:

    key = freq_position × factor(level)

so a very frequent untagged word still comes early, and an N5 word that is rare
in the corpora still arrives within the first ~2,000 cards. The JLPT lists are
unofficial and noisy (an N1 tag on すぐ), which is why the factors are soft: a
wrong tag moves a word a little, never from #200 to #20,000.

`demoted` notes are real words whose frequency rank is borrowed from a different
word (出/で holds the particle で's rank 8); they are sorted as if rare.
"""
from __future__ import annotations

# Lower = earlier. N5 at 0.12 means an N5 word at corpus rank 5,000 sorts as 600.
LEVEL_FACTOR: dict[int, float] = {5: 0.12, 4: 0.30, 3: 0.60, 2: 1.0, 1: 1.3}
UNTAGGED_FACTOR = 1.2
DEMOTED_MULTIPLIER = 40
DEMOTED_FLOOR = 8000.0


def usefulness_key(note: dict) -> tuple[float, int, int]:
    """Sort key: smaller is studied earlier. Ties are broken by the original
    frequency position and then the JMdict id, so the order is deterministic."""
    freq = int(note["freq_position"])
    level = note.get("jlpt")
    key = freq * LEVEL_FACTOR.get(int(level), UNTAGGED_FACTOR) if level else freq * UNTAGGED_FACTOR
    if note.get("_rank_demoted"):
        key = max(key * DEMOTED_MULTIPLIER, DEMOTED_FLOOR)
    return (key, freq, int(note["jmdict_id"]))
