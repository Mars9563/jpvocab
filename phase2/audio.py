#!/usr/bin/env python3
"""jpvocab Phase 2 — generate the deck's audio with a local VOICEVOX engine.

Two mp3s per note, both played on the back of the card:

  w<jmdict_id>.mp3     the word, said alone, with the dictionary's pitch accent.
  s<tatoeba_id>.mp3    the card's lead example sentence.

WORD AUDIO. The reading is sent to the engine as plain hiragana, which gives the
right sounds (long vowels, devoicing) but an accent the engine guesses. We then
overwrite the accent with Kanjium's number for the word and let the engine
recompute the pitch contour (/mora_pitch). That is only done when the engine's
mora count equals Kanjium's, so a mismatch leaves the engine's own guess rather
than a wrong accent; those words are logged as `accent: engine`.

SENTENCE AUDIO. The Japanese text goes in as written, which gives natural
phrasing and accent from the engine's own dictionary. The engine's kana is
compared with the reading our analyser put in the card's furigana and any
disagreement is recorded as `disagree` in manifest.jsonl (it is not acted on:
the engine's reading proved the more reliable of the two).

Files already on disk are skipped, so the run can be stopped and resumed, and it
generates in deck order: if it is stopped, the earliest cards have audio.

Voice: "VOICEVOX:春日部つむぎ" — the credit is required by its terms of use and
is kept in docs/audio.md and on the About note of the deck.

Usage:
  python audio.py --limit 200            # first 200 cards (a test)
  python audio.py --limit 5000 --jobs 3
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import config
import gen_deck
import japanese

VOICE_ID = 8                     # 春日部つむぎ / ノーマル
VOICE_CREDIT = "VOICEVOX:春日部つむぎ"
WORD_SPEED = 0.9
SENTENCE_SPEED = 0.95
_LONG = {"ア": "ア", "イ": "イ", "ウ": "ウ", "エ": "エ", "オ": "オ"}


def _kata(s: str) -> str:
    return "".join(chr(ord(c) + 0x60) if "ぁ" <= c <= "ゖ" else c for c in s)


_VOWEL = {}
for _v, _chars in {"ア": "アカガサザタダナハバパマヤラワァャヮ", "イ": "イキギシジチヂニヒビピミリィ",
                   "ウ": "ウクグスズツヅヌフブプムユルゥュヴ", "エ": "エケゲセゼテデネヘベペメレェ",
                   "オ": "オコゴソゾトドノホボポモヨロヲォョ"}.items():
    for _c in _chars:
        _VOWEL[_c] = _v


def canon(kana: str) -> str:
    """A spelling-independent form for comparing readings: katakana, with every
    long-vowel mark and trailing う/い (オウ, エイ) replaced by the vowel it
    lengthens, and punctuation/space removed. オオキイ == オーキー == おおきい."""
    s = re.sub(r"[\s、。，．,.!?！？「」『』…・\-]", "", _kata(kana))
    out: list[str] = []
    for ch in s:
        prev = out[-1] if out else ""
        v = _VOWEL.get(prev[-1:] if prev else "", "")
        if ch == "ー" and v:
            out.append(v)
        elif ch == "ウ" and v == "オ":
            out.append("オ")
        elif ch == "イ" and v == "エ":
            out.append("エ")
        else:
            out.append(ch)
    # は/を/へ are said ワ/オ/エ as particles, and ハ/ヲ/ヘ as parts of words; the
    # engine's kana says the sound and ours the spelling, so the pairs are folded
    # together. Lossy, but it still catches a different kanji reading.
    fold = {"ワ": "ハ", "ヲ": "オ", "ヘ": "エ"}
    return "".join(fold.get(c, c) for c in out)


class Engine:
    def __init__(self, base: str, speaker: int = VOICE_ID):
        self.base, self.speaker = base.rstrip("/"), speaker

    def _post(self, path: str, params: dict, body=None, raw: bool = False):
        url = f"{self.base}{path}?{urllib.parse.urlencode(params)}"
        data = json.dumps(body).encode() if body is not None else b""
        req = urllib.request.Request(url, data=data, method="POST",
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=120) as r:
            payload = r.read()
        return payload if raw else json.loads(payload)

    def query(self, text: str, speed: float) -> dict:
        q = self._post("/audio_query", {"text": text, "speaker": self.speaker})
        q["speedScale"] = speed
        q["prePhonemeLength"] = 0.15
        q["postPhonemeLength"] = 0.25
        return q

    def set_accent(self, query: dict, accent: int) -> bool:
        """Impose Kanjium's accent on a one-phrase query. False = left as is."""
        phrases = query["accent_phrases"]
        if len(phrases) != 1:
            return False
        n = len(phrases[0]["moras"])
        phrases[0]["accent"] = n if accent == 0 else accent
        if not 1 <= phrases[0]["accent"] <= n:
            return False
        query["accent_phrases"] = self._post("/mora_pitch", {"speaker": self.speaker}, phrases)
        return True

    def synth(self, query: dict) -> bytes:
        return self._post("/synthesis", {"speaker": self.speaker}, query, raw=True)


def kana_of(query: dict) -> str:
    return "".join(m["text"] for p in query["accent_phrases"] for m in p["moras"])


def to_mp3(wav: bytes, dest: Path) -> None:
    tmp = dest.with_suffix(".part")
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-f", "wav", "-i", "-", "-ac", "1",
                    "-codec:a", "libmp3lame", "-b:a", "40k", "-f", "mp3", str(tmp)],
                   input=wav, check=True)
    tmp.replace(dest)


def make_word(eng: Engine, note: dict, dest: Path) -> dict:
    reading = note["reading"]
    q = eng.query(reading, WORD_SPEED)
    info = {"kind": "word", "id": note["jmdict_id"], "text": reading, "accent": "engine"}
    if canon(kana_of(q)) != canon(reading):
        info["warn"] = f"engine read {kana_of(q)}"
    pitch = note.get("pitch") or []
    if pitch and len(gen_deck.morae(reading)) == sum(len(p["moras"]) for p in q["accent_phrases"]):
        if eng.set_accent(q, int(pitch[0])):
            info["accent"] = f"kanjium:{pitch[0]}"
    to_mp3(eng.synth(q), dest)
    return info


def make_sentence(eng: Engine, note: dict, dest: Path) -> dict:
    s = note["sentences"][0]
    ours = japanese.ruby_reading(s.get("furigana_html") or "")
    info = {"kind": "sentence", "id": s["tatoeba_id"], "text": s["jpn"], "source": "text"}
    q = eng.query(s["jpn"], SENTENCE_SPEED)
    if ours and canon(kana_of(q)) != canon(ours):
        # Logged, not acted on. The first version fell back to our own reading
        # here and made it worse: unidic-lite read 全部箱 as ぜんぶばこ while the
        # engine's dictionary got ぜんぶ+はこ right. Review `disagree` rows in the
        # manifest if a sentence ever sounds wrong.
        info["disagree"] = {"engine": kana_of(q), "card": ours}
    to_mp3(eng.synth(q), dest)
    return info


def work(eng: Engine, outdir: Path, note: dict, want_sentence: bool) -> list[dict]:
    out = []
    jobs = [(gen_deck.word_audio_name(note), make_word)]
    sname = gen_deck.sentence_audio_name(note)
    if want_sentence and sname:
        jobs.append((sname, make_sentence))
    for name, fn in jobs:
        dest = outdir / name
        if dest.exists():
            continue
        try:
            info = fn(eng, note, dest)
            info["file"] = name
        except Exception as e:  # noqa: BLE001 — one bad word must not stop the run
            info = {"file": name, "error": f"{type(e).__name__}: {e}"}
        out.append(info)
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description="Generate word + sentence audio with a local VOICEVOX engine.")
    ap.add_argument("--input", default=str(config.ENRICHED_JSONL if Path(config.ENRICHED_JSONL).exists()
                                           else config.CURATED_JSONL))
    ap.add_argument("--engine", default="http://127.0.0.1:50021")
    ap.add_argument("--speaker", type=int, default=VOICE_ID)
    ap.add_argument("--out", default=str(config.AUDIO_DIR))
    ap.add_argument("--start", type=int, default=1, help="first deck position")
    ap.add_argument("--limit", type=int, default=200, help="last deck position")
    ap.add_argument("--jobs", type=int, default=2)
    ap.add_argument("--no-sentences", action="store_true")
    args = ap.parse_args()

    eng = Engine(args.engine, args.speaker)
    outdir = Path(args.out)
    outdir.mkdir(parents=True, exist_ok=True)
    notes = []
    with open(args.input, encoding="utf8") as f:
        for line in f:
            n = json.loads(line)
            if n["curated_rank"] > args.limit:
                break
            if n["curated_rank"] >= args.start:
                notes.append(n)

    log = open(outdir / "manifest.jsonl", "a", encoding="utf8")
    t0, done, errs, warns, fallback = time.time(), 0, 0, 0, 0
    with ThreadPoolExecutor(max_workers=args.jobs) as ex:
        for infos in ex.map(lambda n: work(eng, outdir, n, not args.no_sentences), notes):
            done += 1
            for i in infos:
                log.write(json.dumps(i, ensure_ascii=False) + "\n")
                errs += "error" in i
                warns += "warn" in i
                fallback += "disagree" in i
            if done % 100 == 0:
                rate = done / (time.time() - t0)
                print(f"  {done:,}/{len(notes):,} notes  {rate:.2f}/s  errors {errs}  "
                      f"furigana-disagreements {fallback}", file=sys.stderr, flush=True)
    log.close()
    dt = time.time() - t0
    size = sum(p.stat().st_size for p in outdir.glob("*.mp3")) / 1e6
    print(f"{done:,} notes in {dt:.0f}s ({done / max(dt, 1e-9):.2f}/s) | errors {errs} | "
          f"word-read warnings {warns} | sentence readings differing from the card {fallback} | "
          f"{size:.0f} MB on disk | credit: {VOICE_CREDIT}")
    return 1 if errs else 0


if __name__ == "__main__":
    raise SystemExit(main())
