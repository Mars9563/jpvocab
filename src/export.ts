import fs from 'node:fs';
import { once } from 'node:events';
import { MANIFEST_PATH, NOTES_PATH, OUT_DIR, SENTENCE, W_BCCWJ, W_JPDB } from './config.js';
import { count, openDb, setMetric, type DB } from './db/db.js';
import { ensureDir, writeJson } from './util/fs.js';
import { isKanaOnly } from './util/kana.js';
import { log, progress, stage } from './util/log.js';
import { readAllProvenance } from './util/provenance.js';

interface KanjiForm {
  text: string;
  common: boolean;
  tags: string[];
}
interface KanaForm {
  text: string;
  common: boolean;
  appliesToKanji: string[];
  tags: string[];
}

function esc(s: string): string {
  return s.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
}

/** Build <ruby> markup. Prefers per-character furigana; falls back to
 * whole-word ruby over the display reading; kana-only words get plain text. */
function rubyHtml(expression: string, reading: string, furiganaStr: string | null, kanaOnly: boolean): string {
  if (kanaOnly || isKanaOnly(expression)) return esc(expression);
  if (!furiganaStr) return `<ruby>${esc(expression)}<rt>${esc(reading)}</rt></ruby>`;
  const chars = [...expression];
  const segs = furiganaStr
    .split(';')
    .map((p) => {
      const [idx, kana] = p.split(':');
      const range = idx!.includes('-') ? idx!.split('-').map(Number) : [Number(idx), Number(idx)];
      return { start: range[0]!, end: range[1]!, kana: kana ?? '' };
    })
    .sort((a, b) => a.start - b.start);
  let html = '';
  let i = 0;
  for (const s of segs) {
    while (i < s.start && i < chars.length) html += esc(chars[i++]!);
    const base = chars.slice(s.start, s.end + 1).join('');
    html += `<ruby>${esc(base)}<rt>${esc(s.kana)}</rt></ruby>`;
    i = s.end + 1;
  }
  while (i < chars.length) html += esc(chars[i++]!);
  return html;
}

function parsePitch(rows: { accent: string }[]): number[] {
  const out = new Set<number>();
  for (const r of rows)
    for (const p of r.accent.split(',')) {
      const n = Number(p.trim());
      if (Number.isInteger(n)) out.add(n);
    }
  return [...out].sort((a, b) => a - b);
}

export async function exportNotes(opts: { singleArray?: boolean } = {}): Promise<void> {
  const end = stage('export');
  const db = openDb();
  const single = opts.singleArray ?? false;

  const tagMap = new Map<string, string>();
  for (const r of db.prepare('SELECT code, label FROM tag').all() as { code: string; label: string }[])
    tagMap.set(r.code, r.label);
  const label = (code: string) => tagMap.get(code) ?? code;
  const labels = (codes: string[]) => codes.map(label);

  const qSenses = db.prepare(
    `SELECT sense_index, pos_json, misc_json, field_json, dialect_json, info_json, gloss_json,
            applies_kanji_json, applies_kana_json, xref_json, antonym_json
     FROM sense WHERE entry_id = ? ORDER BY sense_index`,
  );
  const qPitch = db.prepare('SELECT accent FROM pitch WHERE entry_id = ?');
  const qFuri = db.prepare('SELECT furigana_str FROM furigana WHERE entry_id = ?');
  const qSents = db.prepare(
    `SELECT ns.ord, ns.score, s.tatoeba_jpn_id, s.jpn_text, s.eng_text,
            ss.source_tier, ss.is_good_example, ss.surface_form, ss.sense_id
     FROM note_sentence ns
     JOIN sentence s ON s.sentence_id = ns.sentence_id
     JOIN sense_sentence ss ON ss.entry_id = ns.entry_id AND ss.sentence_id = ns.sentence_id
     WHERE ns.entry_id = ? ORDER BY ns.ord`,
  );

  ensureDir(OUT_DIR);
  const out = fs.createWriteStream(NOTES_PATH, { encoding: 'utf8' });
  const write = async (s: string) => {
    if (!out.write(s)) await once(out, 'drain');
  };

  const rows = db.prepare(
    `SELECT e.entry_id, e.jmdict_id, e.expression, e.reading, e.is_kana_only, e.is_common,
            e.kanji_json, e.kana_json, e.tags_raw_json,
            r.rank_bccwj, r.rank_jpdb, r.rank_composite, r.freq_position, j.level AS jlpt
     FROM entry e JOIN ranking r ON r.entry_id = e.entry_id
     LEFT JOIN jlpt j ON j.entry_id = e.entry_id
     ORDER BY r.freq_position ASC`,
  );

  let n = 0;
  let withSent = 0;
  let with3 = 0;
  const prog = progress('notes written', 25_000);
  if (single) await write('[\n');

  for (const e of rows.iterate() as IterableIterator<any>) {
    const kanji: KanjiForm[] = JSON.parse(e.kanji_json);
    const kana: KanaForm[] = JSON.parse(e.kana_json);
    const tagsRaw: string[] = JSON.parse(e.tags_raw_json);
    const kanaOnly = !!e.is_kana_only;

    const senses = (qSenses.all(e.entry_id) as any[]).map((s) => {
      const pos: string[] = JSON.parse(s.pos_json);
      const misc: string[] = JSON.parse(s.misc_json);
      const field: string[] = JSON.parse(s.field_json);
      const dialect: string[] = JSON.parse(s.dialect_json);
      const gloss: { text: string; lang: string; gender: string | null; type: string | null }[] = JSON.parse(s.gloss_json);
      return {
        index: s.sense_index,
        pos,
        pos_labels: labels(pos),
        misc,
        misc_labels: labels(misc),
        field,
        field_labels: labels(field),
        dialect,
        dialect_labels: labels(dialect),
        info: JSON.parse(s.info_json) as string[],
        gloss,
        applies_to_kanji: JSON.parse(s.applies_kanji_json) as string[],
        applies_to_kana: JSON.parse(s.applies_kana_json) as string[],
        xrefs: JSON.parse(s.xref_json),
        antonyms: JSON.parse(s.antonym_json),
      };
    });

    const glossesFlat = senses.flatMap((s) => s.gloss.map((g) => g.text));
    const primaryGloss = senses[0]?.gloss[0]?.text ?? null;
    const posPrimary = senses[0]?.pos[0] ?? null;

    const furiRow = qFuri.get(e.entry_id) as { furigana_str: string } | undefined;
    const furiganaRaw = furiRow?.furigana_str ?? null;

    const sentRows = qSents.all(e.entry_id) as any[];
    const sentences = sentRows.map((s) => ({
      jpn: s.jpn_text,
      eng: s.eng_text,
      tatoeba_id: s.tatoeba_jpn_id,
      source_tier: s.source_tier,
      is_good_example: !!s.is_good_example,
      surface_form: s.surface_form ?? null,
      sense_index: s.sense_id == null ? null : s.sense_id % 1000,
      score: s.score,
    }));

    const warnings: string[] = [];
    if (!kanaOnly && !furiganaRaw) warnings.push('furigana_missing');
    if (e.rank_bccwj == null && e.rank_jpdb == null) warnings.push('no_frequency');
    if (sentences.length === 0) warnings.push('no_sentences');

    const note = {
      note_id: `jmdict:${e.jmdict_id}`,
      jmdict_id: e.jmdict_id,
      expression: e.expression,
      reading: e.reading,
      is_kana_only: kanaOnly,
      furigana_raw: furiganaRaw,
      furigana_html: rubyHtml(e.expression, e.reading, furiganaRaw, kanaOnly),
      alt_forms: kanji
        .filter((k) => k.text !== e.expression)
        .map((k) => ({ text: k.text, common: k.common, tags: k.tags })),
      alt_readings: kana
        .filter((k) => k.text !== e.reading)
        .map((k) => ({ text: k.text, common: k.common, applies_to_kanji: k.appliesToKanji, tags: k.tags })),
      senses,
      primary_gloss: primaryGloss,
      glosses_flat: glossesFlat,
      pos_primary: posPrimary,
      rank_bccwj: e.rank_bccwj,
      rank_jpdb: e.rank_jpdb,
      rank_composite: e.rank_composite,
      freq_position: e.freq_position,
      is_common: !!e.is_common,
      jlpt: e.jlpt ?? null,
      pitch: parsePitch(qPitch.all(e.entry_id) as { accent: string }[]),
      sentences,
      sentence_count: sentences.length,
      tags_raw: tagsRaw,
      warnings,
    };

    await write(JSON.stringify(note) + (single ? (',' as string) : '') + '\n');
    n++;
    if (sentences.length >= 1) withSent++;
    if (sentences.length >= 3) with3++;
    prog.tick();
  }
  if (single) await write(']\n');
  out.end();
  await once(out, 'finish');
  prog.done();

  writeManifest(db, n);
  setMetric(db, 'export.notes', n);
  setMetric(db, 'export.notes_with_sentences', withSent);
  setMetric(db, 'export.notes_with_3plus', with3);
  db.close();
  log(`   wrote ${n.toLocaleString()} notes -> ${NOTES_PATH}`);
  end();
}

function writeManifest(db: DB, notesCount: number): void {
  const provenance = readAllProvenance(db);
  const manifest = {
    generatedAt: new Date().toISOString(),
    notesCount,
    noteFormat: 'JSON Lines (one note object per line), sorted by freq_position ascending',
    counts: {
      entries: count(db, 'entry'),
      senses: count(db, 'sense'),
      sentences: count(db, 'sentence'),
      sentenceLinks: count(db, 'sense_sentence'),
    },
    ranking: { formula: 'sqrt(rank_bccwj^W_BCCWJ * rank_jpdb^W_JPDB)', W_BCCWJ, W_JPDB },
    sentenceSelection: { ...SENTENCE, precedence: 'source_tier, then length band, then i+1 (min max other-word freq_position)' },
    sources: provenance,
    attributions: provenance.map((p) => p.attribution),
  };
  writeJson(MANIFEST_PATH, manifest);
  log(`   wrote manifest -> ${MANIFEST_PATH}`);
}
