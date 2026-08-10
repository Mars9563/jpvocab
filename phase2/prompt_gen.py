#!/usr/bin/env python3
"""Stage 1 — turn the first N curated notes into image prompts with a local LLM.

    python prompt_gen.py                  # the first 10,000 curated notes
    python prompt_gen.py --limit 20       # a small slice, for trying things out
    python prompt_gen.py --retry-failed   # only the ones that failed last time

Resumable by construction: every note's prompt is written to
out/image_prompts.jsonl as soon as it exists, and a rerun skips any note that
already has a valid cached prompt. Nothing is ever regenerated because the
script happened to run twice (§35) — only because the model or the house style
changed (the cache key), or because you asked (--force).

The LLM stage is deliberately separate from the image stage: this machine has
8 GB of VRAM and the Krea 2 graph wants most of it, so the two never hold the
GPU at the same time.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

import config
import llm
import records
import selection


def needs_prompt(rec: dict | None, cache_key: str, force: bool, retry_failed: bool) -> bool:
    if rec is None or force:
        return True
    if rec.get("status") == records.FAILED and rec.get("failed_stage") == "prompt":
        return retry_failed
    if not rec.get("prompt"):
        return True
    # A prompt made by a different model or under a different house style is
    # stale; one made by this setup is not, however many times we re-run.
    return rec.get("prompt_config_hash") != cache_key


def main() -> int:
    ap = argparse.ArgumentParser(description="Generate image prompts for curated vocabulary.")
    ap.add_argument("--curated", default=str(config.CURATED_JSONL))
    ap.add_argument("--records", default=str(config.RECORDS_JSONL))
    ap.add_argument("--image-limit", type=int, default=config.IMAGE_GENERATION_LIMIT,
                    help="how many curated notes are in scope for images at all")
    ap.add_argument("--limit", type=int, default=0,
                    help="process at most N notes this run (0 = all outstanding)")
    ap.add_argument("--start", type=int, default=0, help="skip the first N curated notes")
    ap.add_argument("--model", default=config.LLM_MODEL)
    ap.add_argument("--endpoint", default=config.LLM_ENDPOINT)
    ap.add_argument("--temperature", type=float, default=config.LLM_TEMPERATURE)
    ap.add_argument("--retries", type=int, default=config.LLM_RETRIES)
    ap.add_argument("--timeout", type=int, default=config.LLM_TIMEOUT)
    ap.add_argument("--reasoning-effort", default=config.LLM_REASONING_EFFORT)
    ap.add_argument("--force", action="store_true",
                    help="regenerate prompts even when a valid cached one exists")
    ap.add_argument("--retry-failed", action="store_true",
                    help="also re-attempt notes whose prompt generation failed before")
    ap.add_argument("--only", default="", help="comma-separated jmdict_ids to process")
    ap.add_argument("--stop-file", default="",
                    help="checked between notes; when it appears, finish the current "
                         "note, save, and exit cleanly")
    ap.add_argument("--debug", action="store_true", help="print the model's full reply on failure")
    ap.add_argument("--clean-stale", action="store_true",
                    help="drop prompts written under an older model or house style "
                         "(they would be rewritten anyway; this makes the state honest) "
                         "and exit")
    args = ap.parse_args()

    curated = Path(args.curated)
    if not curated.exists():
        print(f"error: {curated} not found — run curate.py first.", file=sys.stderr)
        return 2

    client = llm.LLMClient(endpoint=args.endpoint, model=args.model,
                           temperature=args.temperature, timeout=args.timeout,
                           reasoning_effort=args.reasoning_effort)
    cache_key = llm.prompt_config_hash(args.model)

    # Fail early, loudly, before touching 10,000 notes.
    try:
        t0 = time.time()
        client.preflight()
        print(f"LLM      : {args.model} at {args.endpoint} (preflight {time.time() - t0:.1f}s)")
    except llm.LLMError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2

    store = records.RecordStore(args.records)
    only = {x.strip() for x in args.only.split(",") if x.strip()}

    if args.clean_stale:
        # A stale prompt is never rendered (comfy_images refuses it) and is
        # rewritten on the next pass, so this is bookkeeping rather than repair
        # — but it means the counts you see are the counts that matter.
        # Completed images keep their record: the picture is already made, and
        # the prompt that made it is part of its provenance.
        cleaned = 0
        for rec in list(store.records.values()):
            if rec.get("status") != records.PROMPT_GENERATED:
                continue
            if rec.get("prompt_config_hash") == cache_key:
                continue
            rec.update({
                "status": records.PENDING, "prompt": None, "concept": None,
                "meaning_used": None, "category": None, "imageability": None,
                "confusable_with": None, "prompt_config_hash": None,
                "base_seed": None, "seed": None,
            })
            store.put(rec)
            cleaned += 1
        store.compact()
        print(f"cleaned {cleaned:,} stale prompt(s); current cache key {cache_key}")
        print(f"records: {store.counts()}")
        return 0

    if not only:
        # Statically-deferred notes are recorded once, cheaply, before the LLM
        # is asked anything — they release their slot to the next note down.
        wrote = 0
        for rank, note in selection.iter_curated(curated):
            reason = selection.static_defer_reason(note)
            if not reason:
                continue
            rec = store.get(note["jmdict_id"])
            if rec and rec.get("status") == records.DEFERRED:
                continue
            # A static defer is a policy decision, so it wins even over a note
            # that already has an image: those images were made before the
            # policy existed (お drew an archery bow, さん drew a signboard) and
            # are exactly the ones it exists to stop shipping. The files stay on
            # disk; the deck simply stops referencing them.
            rec = rec or records.new_record(note, rank)
            rec.update({"status": records.DEFERRED, "defer_reason": reason,
                        "curated_rank": rank})
            store.put(rec)
            wrote += 1
        if wrote:
            print(f"deferred : {wrote:,} note(s) newly deferred by part of speech")

    def build_queue():
        """The outstanding work, re-derived from the store each pass."""
        if only:
            return [(rank, note) for rank, note in selection.iter_curated(curated)
                    if note["jmdict_id"] in only
                    and needs_prompt(store.get(note["jmdict_id"]), cache_key,
                                     args.force, args.retry_failed)]
        p = selection.plan(curated, store, args.image_limit, cache_key)
        return p["todo"], p

    stop_file = Path(args.stop_file) if args.stop_file else None
    ok = failed = deferred_now = 0
    times: list[float] = []
    t_start = time.time()
    stopped = False
    first_pass = True

    # Deferring a note frees its slot, so the queue has to be re-planned until
    # the budget is genuinely full — one pass would stop short by exactly the
    # number of words the model turned down.
    while True:
        if only:
            queue = build_queue()
        else:
            queue, plan = build_queue()
            if first_pass:
                for line in selection.summary_lines(plan, args.image_limit):
                    print(f"  {line}")
        if args.limit:
            queue = queue[:args.limit]
        if first_pass:
            print(f"records  : {len(store):,} known — {store.counts() or '{}'}")
            print(f"to do    : {len(queue):,} prompt(s) this run")
            first_pass = False
        if not queue:
            break

        try:
            for i, (rank, note) in enumerate(queue, 1):
                if stop_file is not None and stop_file.exists():
                    print(f"stop requested — {ok} done this run, re-run to continue.")
                    stopped = True
                    break
                rec = store.get(note["jmdict_id"]) or records.new_record(note, rank)
                rec["curated_rank"] = rank
                t = time.time()
                try:
                    got = client.scene_for(note, attempts=args.retries)
                    dt = time.time() - t
                    times.append(dt)
                    defer = selection.dynamic_defer_reason(got["imageability"])
                    if defer and not only:
                        # No picture can teach this word. Record why, and let the
                        # slot go to the next curated note rather than spending
                        # seven seconds of Krea 2 on something misleading.
                        rec.update({
                            "status": records.DEFERRED,
                            "defer_reason": defer,
                            "category": got["category"],
                            "imageability": got["imageability"],
                            "meaning_used": got["meaning"],
                            "concept": got["scene"],
                            "prompt": None,
                            "prompt_model": args.model,
                            "prompt_config_hash": cache_key,
                            "prompt_attempts": rec.get("prompt_attempts", 0) + got["attempts"],
                            "prompt_ts": records.now(),
                        })
                        store.put(rec)
                        deferred_now += 1
                        print(f"[{i}/{len(queue)}] #{rank} {note['expression']} ({note['reading']}) "
                              f"{dt:.2f}s DEFERRED non-imageable")
                        continue
                    rec.update({
                        "status": records.PROMPT_GENERATED,
                        "failed_stage": None,
                        "error": None,
                        "prompt": got["prompt"],          # the only thing ComfyUI sees
                        "concept": got["scene"],
                        "meaning_used": got["meaning"],
                        # internal metadata (§9) — recorded, never sent to ComfyUI
                        "category": got["category"],
                        "imageability": got["imageability"],
                        "confusable_with": got["confusable_with"],
                        "prompt_model": args.model,
                        "prompt_config_hash": cache_key,
                        "prompt_attempts": rec.get("prompt_attempts", 0) + got["attempts"],
                        "prompt_ts": records.now(),
                    })
                    # The prompt is what the seed is derived from, so a changed
                    # prompt must not silently reuse the old image's seed.
                    rec["base_seed"] = None
                    rec["seed"] = None
                    store.put(rec)
                    ok += 1
                    flag = "" if got["imageability"] == "imageable" else f" [{got['imageability']}]"
                    risk = f" ~{got['confusable_with']}" if got["confusable_with"] else ""
                    print(f"[{i}/{len(queue)}] #{rank} {note['expression']} ({note['reading']}) "
                          f"{dt:.2f}s{flag}{risk} — {got['scene'][:68]}")
                except Exception as e:
                    dt = time.time() - t
                    rec.update({
                        "status": records.FAILED,
                        "failed_stage": "prompt",
                        "error": f"{type(e).__name__}: {e}"[:400],
                        "prompt_attempts": rec.get("prompt_attempts", 0) + args.retries,
                        "prompt_ts": records.now(),
                    })
                    store.put(rec)
                    failed += 1
                    print(f"[{i}/{len(queue)}] #{rank} {note['expression']} FAILED after {dt:.1f}s: {e}",
                          file=sys.stderr)
                    if args.debug:
                        print(f"    user message was:\n{llm.build_user_message(note)}", file=sys.stderr)
        except KeyboardInterrupt:
            print("\ninterrupted — everything generated so far is saved; re-run to resume.")
            stopped = True

        if stopped or args.limit or only:
            break

    store.compact()

    elapsed = time.time() - t_start
    print(f"\ndone: {ok} generated, {deferred_now} deferred, {failed} failed, {elapsed:.0f}s total")
    if times:
        mean = sum(times) / len(times)
        steady = times[1:] or times
        print(f"latency: mean {mean:.2f}s | steady-state mean {sum(steady) / len(steady):.2f}s "
              f"| min {min(times):.2f}s | max {max(times):.2f}s")
    remaining = sum(1 for r in store.records.values() if r.get("status") == records.PENDING)
    print(f"records: {store.counts()}" + (f" | pending {remaining}" if remaining else ""))
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
