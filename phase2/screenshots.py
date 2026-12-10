#!/usr/bin/env python3
"""Render real cards to PNG for the README and docs (docs/img/).

Uses the deck's own templates, CSS and field builder, so the screenshots cannot
drift from what Anki shows. Needs Chrome/Chromium for the headless capture and
ImageMagick to shrink the files.

  python screenshots.py                 # writes ../docs/img/*.png
  python screenshots.py --out /tmp/x    # somewhere else
"""
from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import config
import filters
import gen_deck as gd
import preview

HERE = Path(__file__).resolve().parent

# (output name, expression, face, viewport width px, viewport height px)
SHOTS = [
    ("front-kanji",    "食べる", "front", 480, 420),
    ("front-kana",     "ちょっと", "front", 480, 380),
    ("back-verb",      "食べる", "back",  480, 1500),
    ("back-image",     "犬",     "back",  480, 1500),
    ("back-adjective", "綺麗",   "back",  480, 1500),
    ("back-desktop",   "駅",     "back",  1280, 760),
]
CHROME = ["google-chrome-stable", "chromium", "chrome"]


def find_notes(wanted: set[str]) -> dict[str, dict]:
    """First (best-ranked) curated note for each expression."""
    out: dict[str, dict] = {}
    path = Path(config.ENRICHED_JSONL if Path(config.ENRICHED_JSONL).exists() else config.CURATED_JSONL)
    with open(path, encoding="utf8") as f:
        for line in f:
            n = json.loads(line)
            if n["expression"] in wanted and n["expression"] not in out:
                out[n["expression"]] = n
                if len(out) == len(wanted):
                    break
    return out


def play_buttons(html: str) -> str:
    """Anki turns [sound:x.mp3] into a play button; a browser would show the text."""
    btn = '<span class="replay-button"><svg width="26" height="26" viewBox="0 0 64 64"><circle cx="32" cy="32" r="29" fill="#2a2a38"/><path d="M26 20v24l20-12z" fill="#98e6ae"/></svg></span>'
    return re.sub(r"\[sound:[^\]]+\]", btn, html)


def page(body: str, css: str, width: int) -> str:
    return (f'<!doctype html><meta charset="utf-8"><style>{css}'
            f'html,body{{margin:0;background:#14141b;}}'
            f'.card{{background:#14141b;color:#e6e6ee;width:{width}px;margin:0 auto;}}'
            f'.replay-button{{display:inline-block;vertical-align:middle;margin:0 4px;}}'
            f'.audio-slot{{display:flex;gap:6px;justify-content:flex-end;padding:6px 14px 0;}}'
            f'</style><div class="card">{body}</div>')


def capture(html_path: Path, png: Path, w: int, h: int) -> None:
    chrome = next((c for c in CHROME if shutil.which(c)), None)
    if not chrome:
        sys.exit("error: no Chrome/Chromium found on PATH")
    subprocess.run([chrome, "--headless=new", "--disable-gpu", "--hide-scrollbars",
                    f"--window-size={w},{h}", "--force-device-scale-factor=1",
                    f"--screenshot={png}", html_path.as_uri()],
                   check=True, capture_output=True, timeout=120)


def trim(png: Path) -> None:
    """Crop the empty bottom of tall captures and shrink the file."""
    if shutil.which("magick"):
        subprocess.run(["magick", str(png), "-fuzz", "1%", "-trim", "+repage",
                        "-bordercolor", "#14141b", "-border", "14", "-strip",
                        "-define", "png:compression-level=9", str(png)], check=True)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--out", default=str(HERE.parent / "docs" / "img"))
    args = ap.parse_args()
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)

    notes = find_notes({s[1] for s in SHOTS})
    missing = {s[1] for s in SHOTS} - set(notes)
    if missing:
        print(f"warning: not in the deck, skipped: {', '.join(sorted(missing))}", file=sys.stderr)
    front = (gd.TPL / "reading_front.html").read_text(encoding="utf8")
    back = (gd.TPL / "back.html").read_text(encoding="utf8")
    css = (gd.TPL / "style.css").read_text(encoding="utf8")

    with tempfile.TemporaryDirectory() as tmp:
        for name, expr, face, w, h in SHOTS:
            note = notes.get(expr)
            if not note:
                continue
            note = filters.apply_display(note, preview.CFG)
            fields = gd.build_fields(note)
            body = preview.render(front if face == "front" else back, fields, face, name, note["jmdict_id"])
            body = play_buttons(preview.inline_images(body, note))
            html = Path(tmp) / f"{name}.html"
            html.write_text(page(body, css, w), encoding="utf8")
            png = out / f"{name}.png"
            capture(html, png, w, h)
            trim(png)
            print(f"{png.relative_to(HERE.parent) if png.is_relative_to(HERE.parent) else png}  "
                  f"{png.stat().st_size / 1024:.0f} KB")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
