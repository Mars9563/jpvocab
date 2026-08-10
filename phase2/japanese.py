#!/usr/bin/env python3
"""Japanese text helpers — kana conversion and furigana (ruby) alignment.

Two jobs, one shared aligner:

    ruby_html("食べる", "たべる")     -> "<ruby>食<rt>た</rt></ruby>べる"
    Furigana().sentence("彼は行った。") -> the same, for a whole sentence

Aligning a reading onto a surface form is the hard half. A word is a sequence of
runs that alternate between kana (already readable) and everything else (needs
ruby); the kana runs are anchors, because they must appear literally in the
reading. Walking left to right and matching each anchor tells us exactly which
slice of the reading belongs to each kanji run:

    引き分け / ひきわけ  ->  引[ひ] き 分[わ] け      (not 引き分け[ひきわけ])

The sentence path additionally needs word boundaries and *contextual* readings
(行った is イッ, not オコナッ), which is a morphological-analysis problem. It uses
MeCab through fugashi with the bundled unidic-lite dictionary — a build-time
dependency only. The ruby is baked into the note fields, so Anki itself never
runs any of this.

If fugashi is missing the sentence path degrades to plain escaped text instead
of failing: a card without ruby is still a correct card.
"""
from __future__ import annotations

import html
import re

# ─────────────────────────────── character classes ───────────────────────────
HIRA_START, HIRA_END = 0x3041, 0x3096
KATA_START, KATA_END = 0x30A1, 0x30FA
PROLONG = "ー"          # ー, belongs to whichever script it follows
KANA_EXTRA = PROLONG + "・"  # ー ・

_KANJI_RE = re.compile(r"[々〆一-鿿㐀-䶿豈-﫿]")


def kata_to_hira(s: str) -> str:
    """Katakana -> hiragana, leaving everything else (ー, kanji, latin) alone."""
    return "".join(
        chr(ord(c) - 0x60) if KATA_START <= ord(c) <= KATA_END else c
        for c in (s or "")
    )


def has_kanji(s: str) -> bool:
    return bool(_KANJI_RE.search(s or ""))


def _is_kana(c: str) -> bool:
    o = ord(c)
    return HIRA_START <= o <= HIRA_END or KATA_START <= o <= KATA_END or c in KANA_EXTRA


def _split_runs(surface: str) -> list[tuple[str, bool]]:
    """[(text, needs_ruby)] — maximal runs of kana vs everything else.

    "Everything else" is deliberately wider than kanji: 々, 〆, digits and latin
    all take a reading (Tシャツ = ティーシャツ), and treating them as anchors
    would break an otherwise perfectly good alignment."""
    runs: list[tuple[str, bool]] = []
    for c in surface:
        needs = not _is_kana(c)
        if runs and runs[-1][1] == needs:
            runs[-1] = (runs[-1][0] + c, needs)
        else:
            runs.append((c, needs))
    return runs


# ─────────────────────────────── ruby alignment ──────────────────────────────
def ruby_pairs(surface: str, reading: str,
               to_hiragana: bool = True) -> list[tuple[str, str | None]]:
    """Split `surface` into [(text, ruby)] segments carrying `reading`.

    `ruby` is None for segments that are already readable (kana, punctuation).
    Alignment is all-or-nothing: if any anchor fails to match, the whole surface
    is returned with the whole reading rather than a plausible-looking lie.

    Matching always happens in hiragana, because that is the only way ハ and は
    compare equal. `to_hiragana` controls only what is *emitted*: True for MeCab
    readings (which are katakana, and furigana is conventionally hiragana),
    False when the reading is already in the script it should be shown in —
    ０ reads ゼロ, and rewriting that to ぜろ would be wrong."""
    surface = surface or ""
    if not surface:
        return []
    source = (reading or "").strip()
    want = kata_to_hira(source)                      # length-preserving, so the
    show = want if to_hiragana else source           # two index the same way
    # Nothing to add: no reading, nothing unreadable, or the reading *is* the
    # surface already (kana words, and katakana words spelled out in katakana).
    if not want or not _needs_any_ruby(surface) or kata_to_hira(surface) == want:
        return [(surface, None)]

    runs = _split_runs(surface)
    out: list[tuple[str, str | None]] = []
    pos = 0
    for i, (text, needs) in enumerate(runs):
        if not needs:
            anchor = kata_to_hira(text)
            if not want.startswith(anchor, pos):
                return [(surface, show)]
            out.append((text, None))
            pos += len(anchor)
            continue
        if i + 1 == len(runs):                       # trailing run takes the rest
            if pos >= len(want):
                return [(surface, show)]
            out.append((text, show[pos:]))
            pos = len(want)
            continue
        anchor = kata_to_hira(runs[i + 1][0])
        # +1: a kanji run always takes at least one kana, so an anchor that also
        # occurs *inside* this run's reading (老い/おい) can't swallow it.
        j = want.find(anchor, pos + 1)
        if j < 0:
            return [(surface, show)]
        out.append((text, show[pos:j]))
        pos = j
    if pos != len(want):
        return [(surface, show)]
    return out


def _needs_any_ruby(surface: str) -> bool:
    return any(not _is_kana(c) for c in surface)


def strip_ruby(markup: str) -> str:
    """The plain text a ruby fragment renders as — the base, without the rt."""
    return html.unescape(re.sub(r"<[^>]+>", "", re.sub(r"<rt>.*?</rt>", "", markup or "")))


def ruby_reading(markup: str) -> str:
    """The reading a ruby fragment spells out: every base replaced by its rt."""
    swapped = re.sub(r"<ruby>(.*?)<rt>(.*?)</rt></ruby>", lambda m: m.group(2), markup or "")
    return html.unescape(re.sub(r"<[^>]+>", "", swapped))


def ruby_html(surface: str, reading: str, to_hiragana: bool = True) -> str:
    """`surface` as HTML with <ruby> over the parts that need it. Escaped."""
    parts = []
    for text, ruby in ruby_pairs(surface, reading, to_hiragana):
        esc = html.escape(text, quote=False)
        if ruby:
            parts.append(f"<ruby>{esc}<rt>{html.escape(ruby, quote=False)}</rt></ruby>")
        else:
            parts.append(esc)
    return "".join(parts)


# ───────────────────────────── sentence furigana ─────────────────────────────
# UniDic picks the formal member of a reading pair. Both are correct Japanese,
# but a beginners' deck that glosses 私 as わたくし in all 6,837 sentences it
# appears in is teaching the wrong default. Keyed on (spelling, UniDic's answer)
# so it can only ever fire on the exact case it was written for, and kept to the
# handful of words where the mismatch is systematic and the fix uncontroversial.
READING_PREFERENCE = {
    ("私", "わたくし"): "わたし",
    ("日本", "にっぽん"): "にほん",
    ("明日", "あす"): "あした",
}
# 何 is なん before だ・の・です and before counters, but なに before these
# particles. UniDic answers なん everywhere; only the unambiguous half is fixed
# (何で is left alone — it is なんで "why" or なにで "with what", by context).
NANI_PARTICLES = {"を", "が", "も", "か"}

# Word classes a compound repair may span. Rendaku and gemination happen inside
# nominal compounds; particles, verbs and auxiliaries are exactly where MeCab's
# contextual reading beats a dictionary lookup, so a span never crosses one.
_NOMINAL_POS = {"名詞", "接頭辞", "接尾辞"}
_MAX_MERGE = 4


class Furigana:
    """MeCab-backed furigana for arbitrary Japanese text.

    Construct once and reuse — the tagger loads a dictionary, and results are
    memoised because the deck's 71k example sentences contain ~59k distinct
    strings and several notes often share one."""

    def __init__(self, lex=None, use_lexicon: bool = True) -> None:
        self._tagger = None
        self._cache: dict[str, str] = {}
        self.available = False
        self.error: str | None = None
        self.lexicon = lex
        if self.lexicon is None and use_lexicon:
            try:
                import lexicon as _lex  # noqa: PLC0415 — optional repair layer

                self.lexicon = _lex.default()
            except Exception:
                self.lexicon = None
        try:
            import fugashi  # noqa: PLC0415 — optional, build-time only

            self._tagger = fugashi.Tagger()
            self.available = True
        except Exception as e:                       # pragma: no cover - env dependent
            self.error = f"{type(e).__name__}: {e}"

    def sentence(self, text: str) -> str:
        """`text` as ruby HTML. Without MeCab, plain escaped text."""
        text = text or ""
        if not text:
            return ""
        hit = self._cache.get(text)
        if hit is not None:
            return hit
        out = self._render(text) if self.available else html.escape(text, quote=False)
        self._cache[text] = out
        return out

    # -- tokenisation -------------------------------------------------------
    def _tokens(self, text: str) -> list[dict]:
        """[{start, end, surface, kana, pos}] over `text`, in order.

        Offsets come from the source string rather than from concatenating
        surfaces, so inter-token whitespace survives and a merge can tell
        whether two tokens were actually adjacent."""
        out: list[dict] = []
        cursor = 0
        for word in self._tagger(text):
            surface = word.surface
            if not surface:
                continue
            at = text.find(surface, cursor)
            if at < 0:                                # should not happen; stay safe
                continue
            kana = getattr(word.feature, "kana", None) or ""
            out.append({
                "start": at, "end": at + len(surface), "surface": surface,
                "kana": "" if kana == "*" else kata_to_hira(kana),
                "pos": word.feature.pos1 or "",
            })
            cursor = at + len(surface)
        return out

    # -- compound repair ----------------------------------------------------
    def _merge_at(self, toks: list[dict], i: int) -> tuple[int, str, str] | None:
        """(span, surface, reading) if the tokens at `i` form a compound whose
        reading MeCab got wrong, else None.

        Longest span first, and the search *stops* at the first span JMdict
        recognises — whether or not it produces a repair. Falling through to a
        shorter span would read a fragment of a word (お母 out of お母さん) and
        confidently label it with the fragment's dictionary reading."""
        lex = self.lexicon
        if lex is None:
            return None
        n = len(toks)
        for span in range(min(_MAX_MERGE, n - i), 1, -1):
            grp = toks[i:i + span]
            if not all(t["pos"] in _NOMINAL_POS for t in grp):
                continue
            if not any(t["pos"] == "名詞" for t in grp):
                continue
            if any(grp[k]["end"] != grp[k + 1]["start"] for k in range(span - 1)):
                continue                              # whitespace between them
            surface = "".join(t["surface"] for t in grp)
            if not _KANJI_RE.search(surface) or not lex.knows(surface):
                continue
            composed = "".join(t["kana"] for t in grp)
            if not composed or lex.has_reading(surface, composed):
                return None                           # MeCab was already right
            reading = lex.preferred(surface)
            if reading is None:
                return None                           # genuinely ambiguous
            return span, surface, reading
        return None

    def _reading_for(self, toks: list[dict], i: int) -> str:
        t = toks[i]
        pref = READING_PREFERENCE.get((t["surface"], t["kana"]))
        if pref:
            return pref
        if t["surface"] == "何" and t["kana"] == "なん":
            nxt = toks[i + 1]["surface"] if i + 1 < len(toks) else ""
            if nxt in NANI_PARTICLES:
                return "なに"
        return t["kana"]

    # -- rendering ----------------------------------------------------------
    def _render(self, text: str) -> str:
        toks = self._tokens(text)
        parts: list[str] = []
        cursor = 0
        i = 0
        while i < len(toks):
            merged = self._merge_at(toks, i)
            span = merged[0] if merged else 1
            start, end = toks[i]["start"], toks[i + span - 1]["end"]
            if start > cursor:
                parts.append(html.escape(text[cursor:start], quote=False))
            if merged:
                parts.append(ruby_html(merged[1], merged[2]))
            else:
                reading = self._reading_for(toks, i)
                parts.append(ruby_html(toks[i]["surface"], reading) if reading
                             else html.escape(toks[i]["surface"], quote=False))
            cursor = end
            i += span
        if cursor < len(text):
            parts.append(html.escape(text[cursor:], quote=False))
        return "".join(parts)


_SHARED: Furigana | None = None


def shared() -> Furigana:
    """Process-wide tagger, so the dictionary is loaded at most once."""
    global _SHARED
    if _SHARED is None:
        _SHARED = Furigana()
    return _SHARED
