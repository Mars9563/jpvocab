"""The persistent per-note image record — the pipeline's memory.

One record per vocabulary note, keyed by jmdict_id, holding everything about
that note's image: the prompt the LLM wrote, which sense it used, the seed, the
file that came out, and where it is in the state machine. Both the prompt stage
and the image stage read and write these records, and enrich.py merges them into
the deck's data contract.

Storage is an append-only JSONL log (out/image_prompts.jsonl): the last record
for a jmdict_id wins. Append-only is what makes the pipeline crash-safe — a
kill -9 mid-run can lose at most the record being written, never the ones
already on disk, and there is no multi-megabyte rewrite after every image.
`compact()` collapses the log when a run finishes cleanly.

STATES (§34)
    pending           nothing done yet
    prompt_generated  a validated image prompt exists, no image yet
    generating        submitted to ComfyUI (crash here => retryable)
    complete          image file exists, was validated, and is recorded
    failed            gave up after retries; `failed_stage` says which stage
    deferred          deliberately has no image (§ selection.py); still a normal
                      deck note, and does not consume an image slot
"""
from __future__ import annotations

import json
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path

PENDING = "pending"
DEFERRED = "deferred"          # no picture can teach this word; slot given to the next note
PROMPT_GENERATED = "prompt_generated"
GENERATING = "generating"
COMPLETE = "complete"
FAILED = "failed"

TERMINAL = (COMPLETE,)


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def new_record(note: dict, rank: int) -> dict:
    """A blank record for a curated note. `rank` is the note's 1-based position
    in the curated snapshot — useful for progress output and ordering, but never
    used as identity (§6)."""
    return {
        "jmdict_id": note["jmdict_id"],
        "curated_rank": rank,
        "expression": note["expression"],
        "reading": note["reading"],
        "pos_primary": note.get("pos_primary"),
        "status": PENDING,
        "failed_stage": None,
        "defer_reason": None,      # set when status == DEFERRED
        "error": None,
        # prompt stage — `prompt` is the only thing ComfyUI ever sees; the rest
        # is internal metadata about how that prompt was arrived at (§9).
        "prompt": None,
        "concept": None,
        "meaning_used": None,
        "category": None,          # concrete_object, existence, demonstrative, ...
        "imageability": None,      # imageable | difficult | non_imageable
        "confusable_with": None,   # a Japanese word this picture might be read as
        "prompt_model": None,
        "prompt_config_hash": None,
        "prompt_attempts": 0,
        "prompt_ts": None,
        # image stage — the PNG is the reproducible generation source, the JPEG
        # is the derived artifact the deck ships (§16).
        "base_seed": None,
        "retry_count": 0,
        "seed": None,
        "image_path": None,       # generated PNG, e.g. "out/images/1358280.png"
        "image_sha256": None,     # of the PNG — the determinism check hangs off this
        "media_path": None,       # optimized JPEG, e.g. "out/media/jpvocab-1358280.jpg"
        "media_file": None,       # its basename = the name inside the .apkg
        "media_sha256": None,
        "media_bytes": None,
        "image_bytes": None,
        "image_attempts": 0,
        "image_ts": None,
        "width": None,
        "height": None,
        "workflow_hash": None,
        "comfy_model": None,
    }


class RecordStore:
    """Load-once / append-as-you-go store keyed by jmdict_id."""

    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.records: dict[str, dict] = {}
        self._fh = None
        self._appended = 0
        self._load()

    def _load(self) -> None:
        if not self.path.exists():
            return
        with open(self.path, encoding="utf8") as f:
            for line_no, line in enumerate(f, 1):
                line = line.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                except json.JSONDecodeError:
                    # A torn last line from a hard kill: everything before it is
                    # still good, so keep going rather than losing the run.
                    print(f"  warning: {self.path.name}:{line_no} is not valid JSON, ignored")
                    continue
                jid = rec.get("jmdict_id")
                if jid:
                    self.records[jid] = rec

    # ---- reads ----
    def get(self, jmdict_id: str) -> dict | None:
        return self.records.get(jmdict_id)

    def __contains__(self, jmdict_id: str) -> bool:
        return jmdict_id in self.records

    def __len__(self) -> int:
        return len(self.records)

    def counts(self) -> dict:
        out: dict[str, int] = {}
        for rec in self.records.values():
            out[rec.get("status", PENDING)] = out.get(rec.get("status", PENDING), 0) + 1
        return out

    # ---- writes ----
    def put(self, rec: dict) -> None:
        """Record the current state of one note, durably."""
        rec["updated"] = now()
        self.records[rec["jmdict_id"]] = rec
        if self._fh is None:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self._fh = open(self.path, "a", encoding="utf8")
        self._fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
        self._fh.flush()
        os.fsync(self._fh.fileno())
        self._appended += 1

    def close(self) -> None:
        if self._fh is not None:
            self._fh.close()
            self._fh = None

    def compact(self) -> None:
        """Rewrite the log with one line per note, in curated order. Atomic:
        a crash mid-compaction leaves the previous log untouched."""
        self.close()
        if not self.records:
            return
        ordered = sorted(self.records.values(),
                         key=lambda r: (r.get("curated_rank") or 1 << 30, r["jmdict_id"]))
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=str(self.path.parent), prefix=".records-", suffix=".jsonl")
        try:
            with os.fdopen(fd, "w", encoding="utf8") as f:
                for rec in ordered:
                    f.write(json.dumps(rec, ensure_ascii=False) + "\n")
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, self.path)
        except BaseException:
            os.unlink(tmp)
            raise
        self._appended = 0
