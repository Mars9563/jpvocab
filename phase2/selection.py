"""Which curated notes actually consume the image budget.

The curated ordering never changes and notes.jsonl is never touched. What
changes is *which* notes spend a slot: a word whose meaning no static picture
can teach is deferred, and the slot flows to the next word down the list. The
target is IMAGE_GENERATION_LIMIT **useful** images, not the first N notes
regardless of whether an image teaches anything.

Two independent filters, deliberately conservative — "difficult" still earns a
slot, because a difficult picture is still a picture:

  1. STATIC — part of speech. A suffix, a prefix, a conjunction and a noun-suffix
     are grammatical operators; they have no referent to draw, and the 32-image
     review showed exactly this class failing (お drew an archery bow, さん drew a
     signboard, でも drew an unrelated bowl). Cheap, needs no LLM.

  2. DYNAMIC — the model's own `imageability` verdict, but only the strongest
     one. `non_imageable` defers; `difficult` does not.

A deferred note stays a completely normal deck note. It keeps its curated rank
and its place in the deck; it simply has no image, exactly like the notes past
the limit.
"""
from __future__ import annotations

import json
from pathlib import Path

import config
import records

# Pure grammatical operators. Curation already drops particles, auxiliaries,
# the copula and expressions, so what is left here is what survives into the
# deck and would otherwise spend an image slot.
STATIC_DEFER_POS = {
    "suf",      # さん, たち, 的, 様      — noun suffixes
    "pref",     # お, ご, 第, 新          — noun prefixes
    "n-suf",    # よう, 以上, 以外, 以来  — bound noun suffixes
    "n-pref",   # 半, 前, 一大
    "conj",     # でも, そして, しかし    — discourse connectors
    # belt and braces: curation removes these already
    "prt", "aux", "aux-v", "aux-adj", "cop", "cop-da", "exp",
}

DEFER_NON_IMAGEABLE = "non_imageable"


def static_defer_reason(note: dict) -> str | None:
    """A defer reason knowable without asking the LLM, or None to keep."""
    pos = note.get("pos_primary")
    if pos in STATIC_DEFER_POS:
        return f"pos:{pos}"
    return None


def dynamic_defer_reason(imageability: str | None) -> str | None:
    """Only the model's strongest verdict defers. `difficult` keeps its slot."""
    if imageability == DEFER_NON_IMAGEABLE:
        return "llm:non_imageable"
    return None


def is_deferred(rec: dict | None) -> bool:
    return bool(rec) and rec.get("status") == records.DEFERRED


def iter_curated(path: str | Path):
    """Every curated note, in curated order. Ordering is never altered here."""
    with open(path, encoding="utf8") as f:
        for i, line in enumerate(f, 1):
            line = line.strip()
            if line:
                note = json.loads(line)
                yield note.get("curated_rank", i), note


def plan(curated_path: str | Path, store, limit: int, cache_key: str | None = None) -> dict:
    """Walk the curated list in order and work out the current state of the
    budget: which notes are accepted, which are deferred, and which still need a
    prompt. Pure inspection — nothing is written.

    Returns counts plus the outstanding queue, so the same function drives both
    the dry-run summary and the prompt stage.
    """
    accepted, deferred, todo = [], [], []
    done = failed = 0
    scanned = 0

    for rank, note in iter_curated(curated_path):
        if len(accepted) >= limit:
            break
        scanned += 1
        jid = note["jmdict_id"]
        rec = store.get(jid)

        reason = static_defer_reason(note)
        if reason:
            deferred.append((rank, note, reason))
            continue
        if is_deferred(rec):
            deferred.append((rank, note, rec.get("defer_reason") or "llm:non_imageable"))
            continue

        # This note holds a slot.
        accepted.append((rank, note))
        if rec is not None and rec.get("status") == records.COMPLETE:
            # The picture already exists. Its prompt is part of its provenance —
            # the seed was derived from it — so it is never rewritten, even when
            # the house style has moved on. Re-render it deliberately (--force)
            # if you want the new style.
            done += 1
        elif rec is None or not rec.get("prompt"):
            todo.append((rank, note))
        elif cache_key and rec.get("prompt_config_hash") != cache_key:
            todo.append((rank, note))          # stale prompt: rewrite it
        elif rec.get("status") == records.FAILED and rec.get("failed_stage") == "prompt":
            failed += 1
        else:
            done += 1

    return {
        "scanned": scanned,
        "accepted": accepted,
        "deferred": deferred,
        "todo": todo,
        "prompts_done": done,
        "prompts_failed": failed,
        "limit": limit,
        "exhausted": len(accepted) < limit,
    }


def summary_lines(p: dict, curated_total: int) -> list:
    """The human-readable selection report."""
    acc, dfr = len(p["accepted"]), len(p["deferred"])
    lines = [
        f"curated notes            : {curated_total:,}",
        f"scanned to fill the budget: {p['scanned']:,}",
        f"deferred (not imageable) : {dfr:,}",
        f"eligible after deferral  : {acc:,}",
        f"final image target       : {acc:,}  (limit {p['limit']:,})",
        f"  prompts already valid  : {p['prompts_done']:,}",
        f"  prompts to generate    : {len(p['todo']):,}",
    ]
    if p["prompts_failed"]:
        lines.append(f"  previously failed      : {p['prompts_failed']:,} (use --retry-failed)")
    if p["exhausted"]:
        lines.append(f"  NOTE: curated list exhausted before reaching {p['limit']:,}")
    return lines


def defer_examples(p: dict, n: int = 12) -> list:
    out = []
    for rank, note, reason in p["deferred"][:n]:
        out.append(f"    #{rank:<6} {note['expression']:<8} {note['reading']:<10} "
                   f"{reason:<22} {(note.get('primary_gloss') or '')[:40]}")
    return out
