#!/usr/bin/env bash
# Create the Python environment for Phases 2-3.
#
# Environment setup only — building a deck is gen_deck.py's job, and it needs
# Phase 1 to have run first. See ../docs/setup.md.
set -euo pipefail
cd "$(dirname "$0")"

python3 -m venv .venv
.venv/bin/pip install -q --upgrade pip
.venv/bin/pip install -q -r requirements.txt

echo "environment ready: $(pwd)/.venv"
.venv/bin/python - <<'PY'
import importlib.util as u
for mod, why in (("genanki", "writes the .apkg"),
                 ("fugashi", "sentence furigana"),
                 ("unidic_lite", "MeCab dictionary")):
    print(f"  {'ok  ' if u.find_spec(mod) else 'MISSING'}  {mod:12} {why}")
PY

cat <<'EOF'

next:
  .venv/bin/python test_pipeline.py     # verify (needs ../out/notes.jsonl)
  .venv/bin/python curate.py            # -> ../out/curated_notes.jsonl
  .venv/bin/python enrich.py            # -> ../out/notes_with_images.jsonl
  .venv/bin/python gen_deck.py          # -> ../local_gen/v3/kaze_jp_core.apkg
EOF
