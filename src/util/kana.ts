/* Kana utilities. The (headword, reading) join is the spine of this pipeline
 * (§3.3), and JMdict readings are hiragana while kuromoji emits katakana, so we
 * normalize everything to hiragana before comparing. */

const KATA_START = 0x30a1;
const KATA_END = 0x30f6;
const OFFSET = 0x3041 - 0x30a1; // katakana -> hiragana

export function kataToHira(s: string): string {
  let out = '';
  for (const ch of s) {
    const c = ch.codePointAt(0)!;
    out += c >= KATA_START && c <= KATA_END ? String.fromCodePoint(c + OFFSET) : ch;
  }
  return out;
}

/** Canonical form for reading comparison: NFKC, katakana->hiragana. */
export function normReading(s: string): string {
  return kataToHira(s.normalize('NFKC'));
}

/** Canonical form for a headword/term key. NFKC folds full/half-width. */
export function normTerm(s: string): string {
  return s.normalize('NFKC');
}

const HIRA = /[ぁ-ゖ]/;
const KATA = /[ァ-ヺ]/;
const KANJI = /[㐀-鿿豈-﫿]/;

/** True if the string contains no kanji (kana-only word). */
export function isKanaOnly(s: string): boolean {
  return !KANJI.test(s);
}

export function hasKana(s: string): boolean {
  return HIRA.test(s) || KATA.test(s);
}

/** Separator for composite keys: U+001F (unit separator). Built via char code
 * so no invisible control char lives in the source. Cannot occur in real text. */
export const KEY_SEP = String.fromCharCode(0x1f);

/** Composite join key used across all (term, reading) lookups. Every lookup
 * MUST go through this so form/freq/jlpt/furigana/pitch keys all agree. */
export function formKey(term: string, reading: string): string {
  return normTerm(term) + KEY_SEP + normReading(reading);
}
