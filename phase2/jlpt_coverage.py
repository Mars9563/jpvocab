#!/usr/bin/env python3
"""How far into the deck do you have to study to cover each JLPT level?

    python jlpt_coverage.py              # the full report, as printed tables
    python jlpt_coverage.py --json       # the same numbers, machine-readable
    python jlpt_coverage.py --tails 20   # more of the long tail per level

Regenerates every figure in ../docs/report.md. Reads only; writes nothing.

The unit of analysis is a **published list term**, not a JMdict entry. "Do I
know 食べる?" is one question no matter how many entries share the spelling, so
each of the 8,113 list terms is resolved to the earliest curated rank of any
entry that covers it, through the same (headword, reading) form key Phase 1's
own ingest used.

Two denominators, and the difference between them matters:

  published   every term on the list — the honest target
  reachable   the subset the curated deck contains at all; the rest is
              unreachable at any study depth, because curation dropped it or
              the list term never joined to a JMdict entry
"""
from __future__ import annotations

import argparse
import bisect
import collections
import glob
import json
import math
import sqlite3
import sys
import unicodedata
from pathlib import Path

import config
import filters

LEVELS = (5, 4, 3, 2, 1)
KEY_SEP = chr(0x1F)


# ─────────────────────────── the Phase 1 join key ───────────────────────────
def _kata_to_hira(s: str) -> str:
    return "".join(chr(ord(c) - 0x60) if 0x30A1 <= ord(c) <= 0x30F6 else c for c in s)


def form_key(term: str, reading: str) -> str:
    """Must match src/util/kana.ts:formKey exactly, or nothing joins."""
    return (unicodedata.normalize("NFKC", term) + KEY_SEP
            + _kata_to_hira(unicodedata.normalize("NFKC", reading)))


# ────────────────────────────────── inputs ──────────────────────────────────
def load_lists(cache_dir: Path) -> list[tuple[str, str, int]]:
    """(term, reading, level) from the JLPT vocabulary lists Phase 1 cached."""
    out = []
    for f in glob.glob(str(cache_dir / "**" / "term_meta_bank_*.json"), recursive=True):
        for term, mode, info in json.load(open(f, encoding="utf8")):
            if mode != "freq":
                continue
            dv = (info.get("frequency") or {}).get("displayValue")
            if not dv:
                continue
            lvl = dv.upper().lstrip("N")
            if lvl in "12345":
                out.append((term, info.get("reading") or term, int(lvl)))
    return out


def load_form_index(db_path: Path) -> dict[str, set[int]]:
    db = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        idx: dict[str, set[int]] = collections.defaultdict(set)
        for eid, key in db.execute("SELECT entry_id, key FROM form"):
            idx[key].add(eid)
        return idx
    finally:
        db.close()


def resolve(lists, form_idx, curated_rank, all_entries, cfg) -> list[dict]:
    """Earliest curated rank covering each list term, or why there isn't one."""
    out = []
    for term, reading, level in lists:
        ents = form_idx.get(form_key(term, reading), set())
        ranks = [curated_rank[e] for e in ents if e in curated_rank]
        if ranks:
            reason = None
        elif not ents:
            reason = "list term did not join to JMdict"
        else:
            dropped = {filters.exclusion_reason(all_entries[e], cfg)
                       for e in ents if e in all_entries}
            reason = ("below the curated cut" if (None in dropped or not dropped)
                      else sorted(x for x in dropped if x)[0])
        out.append({"term": term, "reading": reading, "level": level,
                    "rank": min(ranks) if ranks else None, "reason": reason})
    return out


# ─────────────────────────────── the numbers ────────────────────────────────
def at(ranks: list[int], denom: int, pct: float) -> int | None:
    """Smallest curated rank covering `pct` of `denom` terms (None if it never
    gets there — the curve is capped by what the deck actually contains)."""
    need = math.ceil(pct / 100 * denom)
    return ranks[need - 1] if 0 < need <= len(ranks) else None


def fmt(v) -> str:
    return f"{v:,}" if v else "—"


def render_curve(series: list[tuple[str, str, list[int], int]], width=62, height=18) -> str:
    """A monospace step curve. Each series gets its own glyph and a direct label,
    so identity never depends on anything the terminal might not render."""
    x_max = 30000
    rows = [[" "] * width for _ in range(height + 1)]
    for label, glyph, ranks, denom in series:
        prev = None
        for col in range(width):
            x = (col + 1) * x_max / width
            pct = 100 * bisect.bisect_right(ranks, x) / denom
            row = max(0, min(height, height - round(pct / 100 * height)))
            # Fill between samples: a steep segment covers several rows in one
            # column, and leaving those blank breaks the line into dots.
            lo, hi = (row, row) if prev is None else (min(prev, row), max(prev, row))
            for r in range(lo, hi + 1):
                rows[r][col] = glyph
            prev = row
    lines = []
    for i, row in enumerate(rows):
        pct = round(100 * (height - i) / height)
        axis = f"{pct:3d}% ┤" if i % 3 == 0 or i == height else "     ┤"
        lines.append(axis + "".join(row))
    lines.append("     └" + "─" * width)
    ticks = "      0" + " " * 12 + "7.5k" + " " * 12 + "15k" + " " * 13 + "22.5k" + " " * 8 + "30k"
    lines.append(ticks)
    lines.append("")
    for label, glyph, _, _ in series:
        lines.append(f"     {glyph * 3}  {label}")
    return "\n".join(lines)


def main() -> int:
    ap = argparse.ArgumentParser(description="JLPT coverage of the curated deck.")
    ap.add_argument("--curated", default=str(config.CURATED_JSONL))
    ap.add_argument("--notes", default=str(config.NOTES_JSONL))
    ap.add_argument("--db", default=str(config.JMDICT_DB))
    ap.add_argument("--jlpt-cache", default=str(config.ROOT / "data" / "cache" / "jlpt"))
    ap.add_argument("--tails", type=int, default=10, help="long-tail terms to list per level")
    ap.add_argument("--json", action="store_true", help="emit the numbers as JSON")
    args = ap.parse_args()

    for p, what in ((args.curated, "curated snapshot — run curate.py"),
                    (args.notes, "Phase 1 notes — run `npm run pipeline`"),
                    (args.db, "Phase 1 database — run `npm run pipeline`"),
                    (args.jlpt_cache, "cached JLPT lists — run `npm run ingest:jlpt`")):
        if not Path(p).exists():
            print(f"error: {p} not found ({what})", file=sys.stderr)
            return 2

    lists = load_lists(Path(args.jlpt_cache))
    form_idx = load_form_index(Path(args.db))

    curated_rank, curated_meta = {}, {}
    for line in open(args.curated, encoding="utf8"):
        n = json.loads(line)
        eid = int(n["jmdict_id"])
        curated_rank[eid] = n["curated_rank"]
        curated_meta[n["curated_rank"]] = n

    all_entries = {}
    for line in open(args.notes, encoding="utf8"):
        n = json.loads(line)
        all_entries[int(n["jmdict_id"])] = n

    cfg = filters.FilterConfig()
    cfg.common_jpdb, cfg.common_bccwj = filters.build_common_rank_index(args.notes)

    res = resolve(lists, form_idx, curated_rank, all_entries, cfg)

    published = {n: sum(1 for r in res if r["level"] == n) for n in LEVELS}
    ranks = {n: sorted(r["rank"] for r in res if r["level"] == n and r["rank"]) for n in LEVELS}
    groups = {"N5": (5,), "N5-N4": (5, 4), "N5-N3": (5, 4, 3),
              "N5-N2": (5, 4, 3, 2), "N5-N1": LEVELS}
    g_ranks = {k: sorted(x for n in v for x in ranks[n]) for k, v in groups.items()}
    g_pub = {k: sum(published[n] for n in v) for k, v in groups.items()}

    if args.json:
        json.dump({
            "published": published, "reachable": {n: len(ranks[n]) for n in LEVELS},
            "thresholds": {f"N{n}": {p: at(ranks[n], published[n], p)
                                     for p in (50, 75, 90, 95, 98, 99, 100)} for n in LEVELS},
            "groups": {k: {"published": g_pub[k], "reachable": len(g_ranks[k]),
                           "thresholds": {p: at(g_ranks[k], g_pub[k], p)
                                          for p in (90, 95, 98, 99, 100)}} for k in groups},
            "unreachable": {f"N{n}": collections.Counter(
                r["reason"] for r in res if r["level"] == n and not r["rank"]) for n in LEVELS},
        }, sys.stdout, ensure_ascii=False, indent=2)
        return 0

    print(f"JLPT list terms {len(lists):,} | curated notes {len(curated_rank):,} "
          f"| JMdict entries {len(all_entries):,}\n")

    print("REACHABILITY — how much of each list the deck contains at all")
    print(f"{'':5}{'published':>10}{'reachable':>11}{'unreachable':>12}   ceiling")
    for n in LEVELS:
        r, p = len(ranks[n]), published[n]
        print(f"  N{n} {p:>9,}{r:>11,}{p - r:>12,}   {100 * r / p:5.1f}%")

    print("\nNOTES TO STUDY, as % of the PUBLISHED list")
    print(f"{'':5}" + "".join(f"{str(p) + '%':>9}" for p in (50, 75, 90, 95, 98, 99, 100)))
    for n in LEVELS:
        print(f"  N{n} " + "".join(f"{fmt(at(ranks[n], published[n], p)):>9}"
                                   for p in (50, 75, 90, 95, 98, 99, 100)))
    print("\n     cumulative:")
    for k in groups:
        print(f"  {k:<4}" + "".join(f"{fmt(at(g_ranks[k], g_pub[k], p)):>9}"
                                    for p in (50, 75, 90, 95, 98, 99, 100)))

    print("\nNOTES TO STUDY, as % of the REACHABLE subset")
    print(f"{'':5}" + "".join(f"{str(p) + '%':>9}" for p in (50, 75, 90, 95, 99, 100)))
    for n in LEVELS:
        print(f"  N{n} " + "".join(f"{fmt(at(ranks[n], len(ranks[n]), p)):>9}"
                                   for p in (50, 75, 90, 95, 99, 100)))

    print("\nSTUDY THE FIRST N NOTES -> % of each published list known")
    miles = [500, 1000, 2000, 3000, 5000, 7500, 10000, 15000, 20000, 25000, 30000]
    print(f"{'notes':>8}" + "".join(f"{'N' + str(n):>8}" for n in LEVELS)
          + f"{'N5-N3':>9}{'N5-N1':>8}")
    for m in miles:
        cells = [100 * bisect.bisect_right(ranks[n], m) / published[n] for n in LEVELS]
        g3 = 100 * bisect.bisect_right(g_ranks["N5-N3"], m) / g_pub["N5-N3"]
        g1 = 100 * bisect.bisect_right(g_ranks["N5-N1"], m) / g_pub["N5-N1"]
        print(f"{m:>8,}" + "".join(f"{v:>7.1f}%" for v in cells) + f"{g3:>8.1f}%{g1:>7.1f}%")

    print("\nCOVERAGE CURVE (% of the published list)\n")
    print(render_curve([
        ("N5 only", "5", ranks[5], published[5]),
        ("N5-N3 combined", "3", g_ranks["N5-N3"], g_pub["N5-N3"]),
        ("N5-N1 (everything)", "1", g_ranks["N5-N1"], g_pub["N5-N1"]),
    ]))

    print("\n\nTHE LONG TAIL — latest-arriving terms")
    for n in LEVELS[:3]:
        tail = sorted((r for r in res if r["level"] == n and r["rank"]),
                      key=lambda r: -r["rank"])[:args.tails]
        print(f"\n  N{n}:")
        for r in tail:
            note = curated_meta[r["rank"]]
            rj, rb = note["rank_jpdb"], note["rank_bccwj"]
            flag = "  [in one frequency list only]" if (rj is None) != (rb is None) else ""
            print(f"    #{r['rank']:>6,}  {r['term']}({r['reading']}) — "
                  f"{note['primary_gloss'][:32]}{flag}")

    print("\n\nUNREACHABLE — on the list, not in the deck")
    reasons = sorted({r["reason"] for r in res if r["reason"]})
    print(f"{'':5}" + "".join(f"{x[:13]:>15}" for x in reasons) + f"{'total':>8}")
    for n in LEVELS:
        c = collections.Counter(r["reason"] for r in res if r["level"] == n and not r["rank"])
        print(f"  N{n} " + "".join(f"{c[x]:>15,}" for x in reasons) + f"{sum(c.values()):>8,}")

    single = [r for r in res if r["rank"] and r["level"] in (5, 4, 3) and r["rank"] > 12000
              and (curated_meta[r["rank"]]["rank_jpdb"] is None)
              != (curated_meta[r["rank"]]["rank_bccwj"] is None)]
    late = [r for r in res if r["rank"] and r["level"] in (5, 4, 3) and r["rank"] > 12000]
    print(f"\nORDERING ARTIFACT: of the {len(late)} N5-N3 terms arriving after note 12,000, "
          f"{len(single)} ({100 * len(single) / max(1, len(late)):.0f}%) are missing from one "
          f"of the two frequency lists\n  and are therefore ranked far later than their "
          f"known frequency implies. See ../docs/report.md.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
