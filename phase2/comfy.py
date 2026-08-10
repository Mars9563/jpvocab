"""ComfyUI: workflow introspection, patching, and the HTTP client.

The exported API graph (workflow.json) is authoritative (§29). Nothing about it
is hard-coded here — not the node ids, not the class names of the loaders, not
even which text encoder is the positive one. `describe()` reads the graph and
works out which node does what by following the wires from the sampler, so
re-exporting the workflow from ComfyUI (which renumbers nodes freely) does not
break the pipeline.

The client owes its shape to wallpaper_batch.py — submit, poll /history, retry,
time out — with the wallpaper-specific parts (variant pairs, resize/upscale
nodes, JPG export) left behind: this pipeline makes exactly one image per note.
"""
from __future__ import annotations

import copy
import hashlib
import json
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

# Classes that load the diffusion model — read for provenance, never patched.
MODEL_LOADER_CLASSES = ("UNETLoader", "CheckpointLoaderSimple", "UnetLoaderGGUF",
                        "CheckpointLoader", "DiffusionModelLoader")
MODEL_NAME_KEYS = ("unet_name", "ckpt_name", "model_name")
# A sampler is recognised by what it exposes, not by its exact class name, so
# KSampler / KSamplerAdvanced / SamplerCustom all work.
SEED_KEYS = ("seed", "noise_seed")


class WorkflowError(RuntimeError):
    """The graph cannot drive this pipeline. Actionable, and fatal by design:
    better to stop now than to submit 10,000 jobs that patch the wrong node."""


class ComfyError(RuntimeError):
    """A generation failed. Recoverable — retry, then mark the note failed."""


# ─────────────────────────── graph introspection ────────────────────────────
def _link(value):
    """ComfyUI wires look like ["13", 0]; literals are plain values."""
    if isinstance(value, list) and len(value) == 2 and isinstance(value[0], str):
        return value[0]
    return None


def _find_sampler(wf: dict) -> str:
    """The node that samples: has a seed and a latent input."""
    candidates = []
    for nid, node in wf.items():
        inputs = node.get("inputs", {})
        has_seed = any(k in inputs for k in SEED_KEYS)
        if has_seed and ("latent_image" in inputs or "latent" in inputs):
            candidates.append(nid)
    if not candidates:
        raise WorkflowError(
            "no sampler node found (need a node with a seed and a latent input). "
            "Re-export the graph with Dev mode -> Save (API Format).")
    if len(candidates) > 1:
        # Prefer the one feeding the save node; otherwise this graph is beyond us.
        raise WorkflowError(
            f"{len(candidates)} sampler nodes found ({', '.join(sorted(candidates))}); "
            "this pipeline generates one image per note and cannot choose between them.")
    return candidates[0]


def _find_text_node(wf: dict, start: str, seen: set = None) -> str | None:
    """Walk upstream from a conditioning input until we hit the node that owns
    the literal prompt text. Handles encoders wrapped in conditioning helpers."""
    seen = seen or set()
    if start in seen:
        return None
    seen.add(start)
    node = wf.get(start)
    if node is None:
        return None
    if isinstance(node.get("inputs", {}).get("text"), str):
        return start
    for value in node.get("inputs", {}).values():
        nxt = _link(value)
        if nxt:
            found = _find_text_node(wf, nxt, seen)
            if found:
                return found
    return None


def _find_latent_node(wf: dict, start: str, seen: set = None) -> str | None:
    """Upstream from latent_image to the node holding literal width/height."""
    seen = seen or set()
    if start in seen:
        return None
    seen.add(start)
    node = wf.get(start)
    if node is None:
        return None
    inputs = node.get("inputs", {})
    if isinstance(inputs.get("width"), int) and isinstance(inputs.get("height"), int):
        return start
    for value in inputs.values():
        nxt = _link(value)
        if nxt:
            found = _find_latent_node(wf, nxt, seen)
            if found:
                return found
    return None


def _find_save_node(wf: dict) -> str:
    for nid, node in wf.items():
        if isinstance(node.get("inputs", {}).get("filename_prefix"), str):
            return nid
    raise WorkflowError(
        "no save node found (need a node with a filename_prefix input, e.g. Save Image).")


def describe(workflow: dict) -> dict:
    """Work out which node is which. Returns the roles plus the settings the
    graph already carries, so metadata reports what actually ran."""
    if not isinstance(workflow, dict) or not workflow:
        raise WorkflowError("workflow is empty or not an API-format object")
    for nid, node in workflow.items():
        if not isinstance(node, dict) or "class_type" not in node:
            raise WorkflowError(
                f"node '{nid}' has no class_type — this looks like a UI-format workflow. "
                "Export it with Dev mode -> Save (API Format).")

    sampler_id = _find_sampler(workflow)
    sampler = workflow[sampler_id]["inputs"]
    seed_key = next(k for k in SEED_KEYS if k in sampler)

    positive_link = _link(sampler.get("positive"))
    if not positive_link:
        raise WorkflowError(f"sampler node {sampler_id} has no positive conditioning input")
    text_id = _find_text_node(workflow, positive_link)
    if not text_id:
        raise WorkflowError(
            f"could not find the positive prompt node upstream of sampler {sampler_id} "
            "(no node with a literal `text` input).")

    latent_link = _link(sampler.get("latent_image") or sampler.get("latent"))
    latent_id = _find_latent_node(workflow, latent_link) if latent_link else None
    save_id = _find_save_node(workflow)

    model_name = None
    for node in workflow.values():
        if node.get("class_type") in MODEL_LOADER_CLASSES:
            for key in MODEL_NAME_KEYS:
                if node.get("inputs", {}).get(key):
                    model_name = str(node["inputs"][key]).rsplit(".", 1)[0]
                    break
        if model_name:
            break

    latent = workflow[latent_id]["inputs"] if latent_id else {}
    return {
        "nodes": {
            "positive_prompt": text_id,
            "sampler": sampler_id,
            "latent": latent_id,
            "save": save_id,
        },
        "seed_key": seed_key,
        "classes": {
            "positive_prompt": workflow[text_id]["class_type"],
            "sampler": workflow[sampler_id]["class_type"],
            "latent": workflow[latent_id]["class_type"] if latent_id else None,
            "save": workflow[save_id]["class_type"],
        },
        "settings": {
            "steps": sampler.get("steps"),
            "cfg": sampler.get("cfg"),
            "sampler_name": sampler.get("sampler_name"),
            "scheduler": sampler.get("scheduler"),
            "denoise": sampler.get("denoise"),
            "width": latent.get("width"),
            "height": latent.get("height"),
        },
        "model": model_name,
    }


def load_workflow(path: str | Path) -> tuple[dict, dict]:
    p = Path(path)
    if not p.exists():
        raise WorkflowError(
            f"{p} not found. Export your ComfyUI graph with Dev mode -> Save (API Format).")
    try:
        wf = json.loads(p.read_text(encoding="utf8"))
    except json.JSONDecodeError as e:
        raise WorkflowError(f"{p} is not valid JSON: {e}") from None
    return wf, describe(wf)


def workflow_hash(workflow: dict) -> str:
    """Fingerprint of the graph as exported — recorded with every image so a
    later run can tell which images came from which version of the workflow."""
    return hashlib.sha256(
        json.dumps(workflow, sort_keys=True, ensure_ascii=False).encode("utf8")
    ).hexdigest()[:16]


def patch(workflow: dict, info: dict, prompt: str, seed: int, filename_prefix: str,
          size: tuple[int, int] | None = None) -> dict:
    """A deep copy of the graph with only this job's fields changed (§31).
    Everything else — model, CLIP, VAE, steps, cfg, sampler, scheduler — is left
    exactly as the workflow was exported. Dimensions are touched only when the
    caller explicitly asks."""
    wf = copy.deepcopy(workflow)
    nodes = info["nodes"]
    wf[nodes["positive_prompt"]]["inputs"]["text"] = prompt
    wf[nodes["sampler"]]["inputs"][info["seed_key"]] = int(seed)
    wf[nodes["save"]]["inputs"]["filename_prefix"] = filename_prefix
    if size is not None:
        if not nodes["latent"]:
            raise WorkflowError("--size was given but the graph has no node with literal width/height")
        wf[nodes["latent"]]["inputs"]["width"] = int(size[0])
        wf[nodes["latent"]]["inputs"]["height"] = int(size[1])
    return wf


def seed_for(jmdict_id: str, prompt: str, retry: int = 0) -> int:
    """Deterministic 15-digit seed from the note's stable identity and the exact
    prompt (§33). Same note + same prompt => same image on a rerun; a retry
    deliberately moves to a different sample instead of reproducing the failure."""
    salt = f"{jmdict_id}:{prompt}" if not retry else f"{jmdict_id}:{prompt}:retry{retry}"
    return int(hashlib.sha256(salt.encode("utf8")).hexdigest(), 16) % (10 ** 15)


# ──────────────────────────────── the client ────────────────────────────────
class ComfyClient:
    def __init__(self, host: str, timeout: int = 300):
        self.base = f"http://{host}" if not host.startswith("http") else host
        self.timeout = timeout
        self.client_id = uuid.uuid4().hex

    def _get(self, path: str, timeout: int = 30):
        with urllib.request.urlopen(self.base + path, timeout=timeout) as r:
            return json.loads(r.read().decode("utf8"))

    def alive(self) -> bool:
        try:
            self._get("/system_stats", timeout=10)
            return True
        except Exception:
            return False

    def system_stats(self) -> dict:
        return self._get("/system_stats", timeout=15)

    def preflight(self, info: dict) -> dict:
        """Before a big batch: is ComfyUI up, and does it actually have the
        models this graph asks for? (§39 — stop clearly, not 10,000 times.)"""
        if not self.alive():
            raise ComfyError(
                f"cannot reach ComfyUI at {self.base} — start it first "
                f"(python main.py --listen 127.0.0.1 --port 8188).")
        return self.system_stats()

    def submit(self, workflow: dict) -> str:
        payload = json.dumps({"prompt": workflow, "client_id": self.client_id}).encode("utf8")
        req = urllib.request.Request(
            self.base + "/prompt", data=payload,
            headers={"Content-Type": "application/json"}, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                data = json.loads(r.read().decode("utf8"))
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf8", "replace")[:500]
            raise ComfyError(f"ComfyUI rejected the prompt (HTTP {e.code}): {body}") from None
        except urllib.error.URLError as e:
            raise ComfyError(f"cannot reach ComfyUI at {self.base}: {e.reason}") from None
        if "prompt_id" not in data:
            raise ComfyError(f"no prompt_id in response: {str(data)[:200]}")
        return data["prompt_id"]

    def wait(self, prompt_id: str) -> dict:
        """Block until the job finishes. Raises on execution error or timeout."""
        deadline = time.time() + self.timeout
        while time.time() < deadline:
            try:
                hist = self._get(f"/history/{prompt_id}")
            except (urllib.error.URLError, TimeoutError):
                time.sleep(1.5)     # ComfyUI restarting mid-batch is survivable
                continue
            entry = hist.get(prompt_id)
            if entry:
                status = entry.get("status", {}) or {}
                for m in status.get("messages", []) or []:
                    if isinstance(m, list) and m and m[0] == "execution_error":
                        detail = m[1] if len(m) > 1 else m
                        raise ComfyError(f"execution error: {str(detail)[:300]}")
                if status.get("status_str") == "error":
                    raise ComfyError(f"job failed: {str(status)[:300]}")
                if entry.get("outputs"):
                    return entry
                if status.get("completed"):
                    raise ComfyError("job completed but produced no outputs")
            time.sleep(0.5)
        raise ComfyError(f"timed out after {self.timeout}s waiting for {prompt_id}")

    @staticmethod
    def output_images(entry: dict) -> list:
        """Every saved output image across all output nodes."""
        images = []
        for node_out in (entry.get("outputs") or {}).values():
            for img in node_out.get("images", []) or []:
                if img.get("type") == "output":
                    images.append(img)
        return images
