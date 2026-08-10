/* Parser for Tatoeba jpn_indices "B-line" tokens (§2.3). Regex lifted from the
 * known-working reference parser. Parse failures are counted and skipped, never
 * asserted on (§3.4). */

const TOKEN_RE = /^([^()[\]{}]+)(?:\((.+)\))?(?:\[(.+)\])?(?:\{(.+)\})?(~)?$/;

export interface BToken {
  headword: string; // JMdict dictionary form (kanji or kana)
  reading: string | null; // disambiguating kana reading
  entryRef: number | null; // direct JMdict ent_seq ref, from "(#123456)" form
  sense: number | null; // 1-indexed JMdict sense number
  surface: string | null; // inflected form as it appears in the sentence
  good: boolean; // the ~ flag: a vetted good example for this word
}

export interface BParseResult {
  tokens: BToken[];
  failed: number; // tokens that didn't parse
}

export function parseBline(bline: string): BParseResult {
  const tokens: BToken[] = [];
  let failed = 0;
  for (const raw of bline.split(/\s+/)) {
    if (!raw) continue;
    const m = TOKEN_RE.exec(raw);
    if (!m) {
      failed++;
      continue;
    }
    const senseStr = m[3];
    let sense: number | null = null;
    if (senseStr) {
      const d = senseStr.match(/\d+/);
      if (d) {
        const n = parseInt(d[0], 10);
        sense = n > 0 ? n : null; // [0] means unspecified
      }
    }
    // The paren group is either a kana reading or a direct "(#ent_seq)" ref.
    const paren = m[2] ?? null;
    let reading: string | null = paren;
    let entryRef: number | null = null;
    if (paren && paren.startsWith('#')) {
      const n = Number(paren.slice(1));
      entryRef = Number.isSafeInteger(n) ? n : null;
      reading = null;
    }
    tokens.push({
      headword: m[1]!,
      reading,
      entryRef,
      sense,
      surface: m[4] ?? null,
      good: m[5] === '~',
    });
  }
  return { tokens, failed };
}
