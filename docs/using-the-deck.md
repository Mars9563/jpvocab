# Using the deck

## Import

1. Install a recent [Anki](https://apps.ankiweb.net/) (23.10 or newer if you want the FSRS scheduler).
2. **File → Import**, choose `kaze_jp_core.apkg`. It brings in the deck
   **Kaze JP Core**, its note type **jpvocab v4**, and all pictures and audio.
   Importing a big deck takes a minute.
3. Install the fonts the cards prefer, for the intended look (they are optional;
   the card falls back to system fonts): **Klee One** and **Noto Sans JP**, both
   free (SIL Open Font Licence). Anki needs them installed on the *computer* you
   review on; phones use their own fonts.

The deck is one deck, in study order. There are no subdecks and only one card per
word, so there is nothing to configure to avoid duplicates.

## Recommended settings

Open the deck's options (gear icon → Options) and consider:

| Setting | Suggestion | Why |
| --- | --- | --- |
| New cards/day | 10–25 | The first 1,000 words are the most useful and the easiest to over-stuff. Start low. |
| Maximum reviews/day | high (e.g. 9999) | Let reviews through rather than building a backlog. |
| Scheduler | **FSRS** (Anki 23.10+), desired retention ~0.90 | Better intervals than the old scheduler for the same effort. Optional. |
| Show answer timer / auto-advance | off | You are typing readings; take the time. |

Anki's **Preferences → Review** has *Show next review time above answer buttons*;
turn it on to see the effect of Again / Good.

## Studying a card

**Front.** The word alone.

- **Words with kanji:** type the reading in hiragana and press Enter. If you are
  not sure, **tap the word** to show the furigana first, then type. Typing
  correct readings is the point; peeking is fine while a word is new.
- **Kana-only words:** nothing to type. Think of the meaning, then show the answer.

**Back.** Reading, primary meaning, picture, one example sentence, and the word's audio.

- The word's audio plays automatically. Press **R** to replay. (The example sentences have audio in the `SentenceAudio` field, but it is not shown on the card, so it never plays.)
- **ふりがな** (above the example) toggles readings over the example's kanji.
- Tap the **訳** (translation) button beside the sentence to see the English.
- **Details** opens pitch accent, every meaning, alternate spellings, the JLPT
  level and frequency band, and more example sentences.

Verbs show their group (`Ichidan`, `Godan`, `Exception`) and the dictionary form
next to the **ます** form. Adjectives show `i-adj` or `na-adj`.

**Rating.** The usual Anki advice holds: *Again* if you could not produce the
reading or did not know the meaning, *Good* if you could, *Hard* and *Easy*
sparingly.

## The pictures

Many of the first 10,000 words have a mnemonic picture. They are AI-generated and
**sometimes wrong or odd**; the reading, meaning and example are what to trust.
If a picture is unhelpful, ignore it, or delete that note's image field in Anki's
browser. See [images.md](images.md#limitations).

## Tags and searching

Notes are tagged so you can search and build filtered decks in Anki's browser:

| Tag | Meaning | Example search |
| --- | --- | --- |
| `jlpt::N5` … `jlpt::N1` | JLPT level (unofficial lists) | `tag:jlpt::N5` |
| `common` | marked common in JMdict | `tag:common` |
| `pos::verb` / `noun` / `adjective` / `adverb` | part of speech | `tag:pos::verb` |
| `verb::group1` / `group2` / `group3` | verb group | `tag:verb::group2` |
| `i-adj` / `na-adj` | adjective type | `tag:na-adj` |
| `has-image` | has a mnemonic picture | `tag:has-image` |
| `no-sentences` | no example sentence available | `tag:no-sentences` |
| `usually-kana` | usually written in kana | `tag:usually-kana` |
| `freq::00-05k` … `20-30k` | corpus frequency band | `tag:freq::00-05k` |

## Updating

A new release of the deck uses the **same note type id**, so importing it
*updates* your existing notes (your scheduling is kept) rather than duplicating
them. Fields are only ever appended, never reordered. Always keep a backup first
(**File → Export**, include scheduling information).

## Known limits

- Every word has audio, but example sentences get thinner towards the end of the
  deck. Roughly two words in three have one, and rare words past about card
  10,000 often have none (tagged `no-sentences`); those cards play only the word.
- Pitch accent is known for about 78% of words. For the rest the audio uses the
  speech engine's own guess, and the Details section shows no diagram.
- The JLPT tags come from unofficial lists, so treat them as a guide.
- Audio is machine-generated. It is clear and correctly accented for the great
  majority of words, but it is not a native speaker; keep listening to the real
  thing as well.
