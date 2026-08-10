#!/usr/bin/env python3
"""Render a self-contained HTML preview of real generated cards, so the card
design can be reviewed without importing into Anki. The CSS-only furigana
toggle and sentence reveals are interactive in a browser exactly as in Anki.

  python preview.py > preview.html
"""
from __future__ import annotations

import base64
import json
import re
import sys
from pathlib import Path

import config
import gen_deck as gd
import filters

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
TPL = HERE / "templates"

# (jmdict_id, faces) — which card faces to show for each sample word.
SAMPLES = [
    ("1358280", ["read_front", "back", "meaning_front"]),  # 食べる — Ichidan verb (Group 2)
    ("1562350", ["read_front", "back"]),                    # 話す — Godan verb (Group 1)
    ("1547720", ["back"]),                                  # 来る — irregular (Group 3)
    ("1512670", ["back"]),                                  # 勉強 — suru-verb noun (no badge)
    ("1586820", ["meaning_front", "back"]),                 # ありがとう — usually-kana display
    ("1591900", ["back"]),                                  # 綺麗 — na-adjective, pitch 1
]
# simulate a typed answer on the comparison line (to show the diff colours)
TYPED = {"1358280": ("たべ", "たべる")}  # typed 'たべ', correct 'たべる'
CFG = filters.FilterConfig()  # apply the same curation as the deck (uk display, etc.)


def scan(path: Path, ids: set[str], into: dict) -> dict:
    if not path.exists():
        return into
    with open(path, encoding="utf8") as f:
        for line in f:
            n = json.loads(line)
            jid = n["jmdict_id"]
            if jid in ids and jid not in into:
                into[jid] = n
                if len(into) == len(ids):
                    break
    return into


def load_notes(ids: set[str]) -> dict:
    """Enriched notes first (so image cards can be previewed), then Phase 1's
    notes.jsonl for anything the curation drops — ありがとう is an interjection
    and so is not in the deck, but it is still the clearest demo of the
    usually-kana display, which is why it is in SAMPLES."""
    out: dict = {}
    scan(Path(config.ENRICHED_JSONL), ids, out)
    scan(Path(config.CURATED_JSONL), ids, out)
    scan(Path(config.NOTES_JSONL), ids, out)
    return out


def inline_images(body: str, note: dict) -> str:
    """Anki resolves <img src="jpvocab-1358280.jpg"> against its media folder;
    a browser cannot. Embed the real bytes so the preview stays a single
    self-contained file, exactly as the rest of it is."""
    path, media = note.get("image_path"), note.get("image_media")
    if not (path and media and media in body):
        return body
    src = Path(path)
    if not src.is_absolute():
        src = ROOT / src
    if not src.exists():
        return body
    mime = "image/png" if src.suffix.lower() == ".png" else "image/jpeg"
    data = base64.b64encode(src.read_bytes()).decode("ascii")
    return body.replace(f'src="{media}"', f'src="data:{mime};base64,{data}"')


def render(tpl: str, fields: dict, side: str, uid: str, jmid: str) -> str:
    def section(m):
        return m.group(2) if fields.get(m.group(1)) else ""

    def inverted(m):
        return "" if fields.get(m.group(1)) else m.group(2)

    tpl = re.sub(r"\{\{#(\w+)\}\}(.*?)\{\{/\1\}\}", section, tpl, flags=re.S)
    tpl = re.sub(r"\{\{\^(\w+)\}\}(.*?)\{\{/\1\}\}", inverted, tpl, flags=re.S)
    if side == "front":
        typebox = '<input id="typeans" placeholder="type the reading…" autocomplete="off">'
    else:
        typed = TYPED.get(jmid)
        if typed:
            t, correct = typed
            good = "".join(f'<span class="typeGood">{c}</span>' for c in t)
            missed = "".join(f'<span class="typeMissed">{c}</span>' for c in correct[len(t):])
            typebox = f'<div class="type-compare"><code id="typeans">{good}{missed}</code></div>'
        else:
            typebox = f'<div class="type-compare"><code id="typeans"><span class="typeGood">{fields["Reading"]}</span></code></div>'
    tpl = tpl.replace("{{type:Reading}}", typebox)
    tpl = re.sub(r"\{\{(\w+)\}\}", lambda m: fields.get(m.group(1), ""), tpl)
    # Unique toggle ids per rendered instance: Anki shows one card at a time so
    # a fixed id is fine there, but this page stacks a dozen of them and they
    # would all answer to the same label.
    for name in ("furitoggle", gd.FURI_TOGGLE_ID):
        tpl = (tpl.replace(f'id="{name}"', f'id="{name}-{uid}"')
                  .replace(f'for="{name}"', f'for="{name}-{uid}"'))
    return tpl


FACE_META = {
    "read_front": ("Card 1 · Recognition", "FRONT", "tap the word to reveal furigana, then type the reading"),
    "meaning_front": ("Card 2 · Production", "FRONT", "English only — recall and type the reading"),
    "back": ("Shared", "BACK", "the answer side both cards land on"),
}


def main() -> int:
    ids = {jm for jm, _ in SAMPLES}
    notes = load_notes(ids)
    missing = ids - set(notes)
    if missing:
        print(f"note: {', '.join(sorted(missing))} not found in any source — skipped",
              file=sys.stderr)
    read_front = (TPL / "reading_front.html").read_text(encoding="utf8")
    meaning_front = (TPL / "meaning_front.html").read_text(encoding="utf8")
    back = (TPL / "back.html").read_text(encoding="utf8")
    card_css = (TPL / "style.css").read_text(encoding="utf8")

    panels = []
    uid = 0
    for jmid, faces in SAMPLES:
        if jmid not in notes:
            continue
        # The enriched file is already curated; re-applying display to it is a
        # no-op, and it is what the deck itself does when reading notes.jsonl.
        note = filters.apply_display(notes[jmid], CFG)
        fields = gd.build_fields(note)
        devices = []
        for face in faces:
            uid += 1
            if face == "read_front":
                body = render(read_front, fields, "front", str(uid), jmid)
            elif face == "meaning_front":
                body = render(meaning_front, fields, "front", str(uid), jmid)
            else:
                body = render(back, fields, "back", str(uid), jmid)
            body = inline_images(body, note)
            role, side, hint = FACE_META[face]
            devices.append(
                f'<figure class="device"><figcaption class="devcap">'
                f'<span class="role">{role}</span><span class="side side-{side.lower()}">{side}</span>'
                f'</figcaption><div class="screen"><div class="card">{body}</div></div>'
                f'<p class="devhint">{hint}</p></figure>'
            )
        panels.append(
            f'<section class="panel"><h2 class="panel-h">{note["expression"]}'
            f'<span class="panel-sub">{note["reading"]} · freq #{note["freq_position"]:,}</span></h2>'
            f'<div class="devices">{"".join(devices)}</div></section>'
        )

    print(PAGE.replace("/*CARD_CSS*/", card_css).replace("<!--PANELS-->", "\n".join(panels)))
    return 0


PAGE = r"""
<style>
/* ---- preview frame (theme-aware; the cards themselves stay dark) ---- */
:root{
  --f-bg:#f4f5f8; --f-panel:#ffffff; --f-ink:#2a2e3f; --f-mut:#6b7189;
  --f-line:#e2e5ec; --f-accent:#4c63c9; --f-screen:#0f1017;
}
@media (prefers-color-scheme:dark){
  :root{ --f-bg:#0d0e14; --f-panel:#14161f; --f-ink:#c7cde0; --f-mut:#7a83a8;
    --f-line:#232637; --f-accent:#7aa2f7; --f-screen:#000; }
}
:root[data-theme="light"]{ --f-bg:#f4f5f8; --f-panel:#fff; --f-ink:#2a2e3f; --f-mut:#6b7189; --f-line:#e2e5ec; --f-accent:#4c63c9; --f-screen:#0f1017; }
:root[data-theme="dark"]{ --f-bg:#0d0e14; --f-panel:#14161f; --f-ink:#c7cde0; --f-mut:#7a83a8; --f-line:#232637; --f-accent:#7aa2f7; --f-screen:#000; }

.pv{ background:var(--f-bg); color:var(--f-ink); min-height:100vh;
  font-family:ui-sans-serif,system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;
  padding:40px 20px 80px; box-sizing:border-box; }
.pv-head{ max-width:1080px; margin:0 auto 34px; }
.pv-eyebrow{ font-size:.72rem; letter-spacing:.22em; text-transform:uppercase; color:var(--f-accent); font-weight:700; }
.pv-head h1{ font-size:clamp(1.6rem,3vw,2.3rem); margin:.3em 0 .25em; letter-spacing:-.01em; text-wrap:balance; }
.pv-head p{ color:var(--f-mut); max-width:60ch; line-height:1.6; margin:0; }
.pv-legend{ display:flex; flex-wrap:wrap; gap:14px 26px; margin-top:18px; font-size:.82rem; color:var(--f-mut); }
.pv-legend b{ color:var(--f-ink); font-weight:600; }

.panel{ max-width:1080px; margin:0 auto 30px; background:var(--f-panel);
  border:1px solid var(--f-line); border-radius:16px; padding:22px 22px 26px; }
.panel-h{ font-size:1.5rem; margin:0 0 18px; display:flex; align-items:baseline; gap:12px; }
.panel-sub{ font-size:.85rem; color:var(--f-mut); font-weight:400; letter-spacing:.02em; }
.devices{ display:grid; grid-template-columns:repeat(auto-fit,minmax(300px,1fr)); gap:20px; }
.device{ margin:0; }
.devcap{ display:flex; align-items:center; justify-content:space-between; margin-bottom:8px; }
.role{ font-size:.75rem; font-weight:600; color:var(--f-ink); }
.side{ font-size:.62rem; letter-spacing:.14em; font-weight:700; padding:2px 8px; border-radius:20px; }
.side-front{ background:rgba(122,162,247,.16); color:var(--f-accent); }
.side-back{ background:rgba(158,206,106,.16); color:#5f9e2f; }
@media (prefers-color-scheme:dark){ .side-back{ color:#9ece6a; } }
:root[data-theme="dark"] .side-back{ color:#9ece6a; }
.screen{ background:var(--f-screen); border-radius:14px; padding:6px; border:1px solid var(--f-line); overflow:hidden; }
.devhint{ font-size:.76rem; color:var(--f-mut); margin:8px 2px 0; }

/* neutralise the card's full-viewport sizing inside the preview frames */
.screen .card{ min-height:0 !important; border-radius:9px; overflow:hidden; }
.screen .front-stage{ min-height:280px !important; }
.screen .wrap{ padding:22px 18px 26px; }

/*CARD_CSS*/
</style>

<div class="pv">
  <header class="pv-head">
    <div class="pv-eyebrow">jpvocab · card design preview</div>
    <h1>Two cards per word, one dark answer side</h1>
    <p>Real cards from the curated deck — particles, auxiliaries, archaic and offensive
      entries filtered out; usually-kana words (ありがとう) shown the way natives write them.
      The furigana toggle and tap-to-reveal translations are CSS-only, so they behave here
      exactly as in Anki. Try tapping a word, and tapping a Japanese sentence for its English.</p>
    <div class="pv-legend">
      <span><b>Recognition</b> — Japanese in, type the reading (kanji words only)</span>
      <span><b>Production</b> — English in, type the reading (every word)</span>
      <span><b>Verb class</b> — 五段 Godan · 一段 Ichidan · する Irregular</span>
      <span><b>Pitch</b> — overline = high, step = downstep</span>
    </div>
  </header>
  <!--PANELS-->
</div>
"""


if __name__ == "__main__":
    raise SystemExit(main())
