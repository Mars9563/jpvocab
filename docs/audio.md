# Audio

Each card's back plays two clips, in order: the **word**, then the **lead example
sentence**. Both are generated locally with the VOICEVOX engine, by
`phase2/audio.py`, into `out/audio/` (git-ignored, like the other generated
media). A note with no file for a field simply has an empty field and is silent.

| File | Content | Key |
| --- | --- | --- |
| `w<jmdict_id>.mp3` | the word alone, at 0.9× speed | note |
| `s<tatoeba_id>.mp3` | the card's first example sentence, 0.95× | sentence |

Voice: **VOICEVOX:春日部つむぎ** (ノーマル, speaker 8). VOICEVOX's terms require
that credit wherever the audio is published; keep it here and anywhere the deck is
shared.

## How the word audio gets the right pitch accent

The reading goes to the engine as plain hiragana, which gives the right sounds but
a *guessed* accent. `audio.py` then sets the accent to Kanjium's number (the same
data shown in the card's Pitch accent section) and asks the engine to recompute
the pitch contour (`/mora_pitch`). This is only done when the engine's mora count
equals Kanjium's and the word is a single accent phrase; otherwise the engine's
own guess is kept and the manifest says `"accent": "engine"`.

## Sentences

The text goes in as written. The engine's kana is compared with the reading in the
card's furigana and disagreements are recorded (`disagree` in the manifest), not
acted on: an early version fell back to our reading and made 全部箱 worse, because
the engine's dictionary is better than unidic-lite.

## Running it

```bash
# terminal 1 — leave open (the engine is a foreground server; 0.26.2 CPU build)
cd ~/.local/share/voicevox/engine/linux-cpu-x64
./run --host 127.0.0.1 --port 50021 --cpu_num_threads 8

# terminal 2
cd phase2
.venv/bin/python audio.py --limit 3000 --jobs 3    # resumable; skips existing files
.venv/bin/python gen_deck.py                       # packages whatever exists
```

Speed on the laptop CPU is about one card per second (word + sentence), however
many jobs; the engine is the bottleneck. The NVIDIA build of the engine
(`--use_gpu`, with `--jobs 12`) does about 3.3 cards a second: the full deck's
26,500 cards after the first 3,500 took 2 h 14 min on an RTX laptop GPU. It
generates in deck order and is resumable (existing files are skipped), so a
partial run is always usable. The shipped deck has all 48,984 clips (504 MB of
mp3 for the last run, about 1 GB in total).

Engine download: the `voicevox_engine-linux-cpu-x64-*.7z.001` release asset from
the VOICEVOX/voicevox_engine GitHub releases (checksum: compare with the release's
published sha256 digest), extracted to `~/.local/share/voicevox/engine/`.
