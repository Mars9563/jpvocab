#!/usr/bin/env python3
"""Benchmark a local model on the real workload: curated Japanese vocabulary in,
one flashcard scene out.

    python bench_llm.py --model qwen3.5-4b --sample 30

Measures what actually matters for a 10,000-item batch and reports them
separately (§12): model load time is not per-prompt latency, and the first call
after a load is not steady state, so both are excluded from the average.
Samples are drawn deterministically across the whole image-eligible range, so
two models see the same words — including the awkward abstract ones.

VRAM and GPU utilisation are sampled from nvidia-smi *during* generation, so the
GPU claim is observed rather than assumed (§51).
"""
from __future__ import annotations

import argparse
import json
import subprocess
import threading
import time
from pathlib import Path

import config
import llm


def load_sample(path: Path, n: int, limit: int) -> list:
    """n notes spread evenly across the first `limit` curated notes."""
    notes = []
    with open(path, encoding="utf8") as f:
        for i, line in enumerate(f):
            if i >= limit:
                break
            notes.append(line)
    if not notes:
        raise SystemExit(f"{path} is empty — run curate.py first.")
    step = max(1, len(notes) // n)
    return [json.loads(notes[i]) for i in range(0, len(notes), step)][:n]


class GpuWatch(threading.Thread):
    """Poll nvidia-smi in the background; report the peak we actually saw."""

    def __init__(self, interval: float = 0.25):
        super().__init__(daemon=True)
        self.interval = interval
        self.samples: list[tuple[int, int]] = []
        self._stop = threading.Event()
        self.error: str | None = None

    def run(self) -> None:
        while not self._stop.is_set():
            try:
                out = subprocess.run(
                    ["nvidia-smi", "--query-gpu=memory.used,utilization.gpu",
                     "--format=csv,noheader,nounits"],
                    capture_output=True, text=True, timeout=5)
                mem, util = out.stdout.strip().splitlines()[0].split(",")
                self.samples.append((int(mem), int(util)))
            except Exception as e:      # a missing nvidia-smi must not fail the bench
                self.error = str(e)
                return
            self._stop.wait(self.interval)

    def stop(self) -> dict:
        self._stop.set()
        self.join(timeout=3)
        if not self.samples:
            return {"error": self.error or "no samples"}
        mems = [m for m, _ in self.samples]
        utils = [u for _, u in self.samples]
        return {
            "vram_peak_mib": max(mems),
            "vram_mean_mib": round(sum(mems) / len(mems)),
            "gpu_util_peak": max(utils),
            "gpu_util_mean": round(sum(utils) / len(utils)),
            "samples": len(self.samples),
        }


def nvidia_compute_apps() -> list:
    try:
        out = subprocess.run(
            ["nvidia-smi", "--query-compute-apps=pid,process_name,used_memory",
             "--format=csv,noheader"], capture_output=True, text=True, timeout=5)
        return [l.strip() for l in out.stdout.strip().splitlines() if l.strip()]
    except Exception:
        return []


def main() -> int:
    ap = argparse.ArgumentParser(description="Benchmark a local model on Japanese vocabulary prompts.")
    ap.add_argument("--model", default=config.LLM_MODEL)
    ap.add_argument("--endpoint", default=config.LLM_ENDPOINT)
    ap.add_argument("--curated", default=str(config.CURATED_JSONL))
    ap.add_argument("--sample", type=int, default=30, help="number of words to generate")
    ap.add_argument("--limit", type=int, default=config.IMAGE_GENERATION_LIMIT,
                    help="draw the sample from the first N curated notes")
    ap.add_argument("--temperature", type=float, default=config.LLM_TEMPERATURE)
    ap.add_argument("--reasoning-effort", default=config.LLM_REASONING_EFFORT)
    ap.add_argument("--json-out", default="", help="also write the raw results here")
    ap.add_argument("--show", type=int, default=8, help="how many generated scenes to print")
    args = ap.parse_args()

    notes = load_sample(Path(args.curated), args.sample, args.limit)
    client = llm.LLMClient(endpoint=args.endpoint, model=args.model,
                           temperature=args.temperature,
                           reasoning_effort=args.reasoning_effort)

    print(f"model     : {args.model}")
    print(f"endpoint  : {args.endpoint}")
    print(f"sample    : {len(notes)} words from the first {args.limit:,} curated notes")
    print(f"gpu procs : {nvidia_compute_apps() or ['(none)']}")

    t0 = time.time()
    client.preflight()
    print(f"preflight : ok ({time.time() - t0:.2f}s — includes any just-in-time model load)")

    watch = GpuWatch()
    watch.start()
    results, failures = [], []
    for i, note in enumerate(notes, 1):
        t = time.time()
        try:
            got = client.scene_for(note)
            dt = time.time() - t
            results.append({
                "jmdict_id": note["jmdict_id"], "expression": note["expression"],
                "reading": note["reading"], "gloss": note.get("primary_gloss"),
                "meaning": got["meaning"], "scene": got["scene"],
                "seconds": round(dt, 3), "attempts": got["attempts"],
                "completion_tokens": got["usage"].get("completion_tokens"),
            })
        except Exception as e:
            dt = time.time() - t
            failures.append({"jmdict_id": note["jmdict_id"], "expression": note["expression"],
                             "error": f"{type(e).__name__}: {e}", "seconds": round(dt, 3)})
        print(f"  [{i}/{len(notes)}] {note['expression']:<12} {dt:5.2f}s", flush=True)
    gpu = watch.stop()

    times = [r["seconds"] for r in results]
    steady = times[1:] or times            # drop the first call (cache/JIT warm-up)
    toks = [r["completion_tokens"] for r in results if r["completion_tokens"]]
    stats = {
        "model": args.model,
        "sample": len(notes),
        "ok": len(results),
        "failed": len(failures),
        "first_call_s": round(times[0], 3) if times else None,
        "steady_mean_s": round(sum(steady) / len(steady), 3) if steady else None,
        "steady_median_s": round(sorted(steady)[len(steady) // 2], 3) if steady else None,
        "steady_min_s": round(min(steady), 3) if steady else None,
        "steady_max_s": round(max(steady), 3) if steady else None,
        "mean_completion_tokens": round(sum(toks) / len(toks), 1) if toks else None,
        "tokens_per_s": round(sum(toks) / sum(steady), 1) if toks and steady else None,
        "retries_used": sum(r["attempts"] - 1 for r in results),
        "gpu": gpu,
    }

    print("\n──────── results ────────")
    for r in results[:args.show]:
        print(f"  {r['expression']} ({r['reading']}) — {r['gloss']}")
        print(f"    meaning: {r['meaning']}")
        print(f"    scene  : {r['scene']}")
    for f in failures:
        print(f"  FAILED {f['expression']}: {f['error']}")
    print("\n──────── stats ────────")
    for k, v in stats.items():
        print(f"  {k:<22} {v}")
    target = "PASS" if (stats["steady_mean_s"] or 99) <= 2.0 else "FAIL"
    print(f"\n  <= 2s/prompt target: {target}")

    if args.json_out:
        Path(args.json_out).write_text(
            json.dumps({"stats": stats, "results": results, "failures": failures},
                       ensure_ascii=False, indent=2), encoding="utf8")
        print(f"  wrote {args.json_out}")
    return 0 if not failures else 1


if __name__ == "__main__":
    raise SystemExit(main())
