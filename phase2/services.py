"""Bringing the two GPU services up and down — one at a time, on purpose.

This machine has 8 GB of VRAM and 24 GB of RAM. ComfyUI pins about 9.5 GB of
host RAM at startup so it can stream the 13 GB Krea 2 weights through an 8 GB
card, and the prompt model wants another 6 GB of VRAM plus its mmap. Running
both together is what makes the desktop swap and stall, so the pipeline never
does: prompts run with only LM Studio up, images run with only ComfyUI up, and
this module is what enforces the handover.

LM Studio's HTTP server keeps running after the app window is closed, so
"is the server up" and "is a model loaded" are separate questions here — the
first is answered by the port, the second by `lms ps`.
"""
from __future__ import annotations

import json
import subprocess
import time
import urllib.error
import urllib.request
from pathlib import Path

LMS = Path.home() / ".lmstudio" / "bin" / "lms"


class ServiceError(RuntimeError):
    pass


def _run(cmd: list, timeout: int = 180) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)


def _http_ok(url: str, timeout: int = 3) -> bool:
    try:
        with urllib.request.urlopen(url, timeout=timeout):
            return True
    except (urllib.error.URLError, TimeoutError, OSError):
        return False


def free_ram_gib() -> float:
    """MemAvailable — what a new process can actually get without swapping."""
    for line in Path("/proc/meminfo").read_text().splitlines():
        if line.startswith("MemAvailable:"):
            return int(line.split()[1]) / 1024 / 1024
    return 0.0


def vram_used_mib() -> int:
    try:
        out = _run(["nvidia-smi", "--query-gpu=memory.used", "--format=csv,noheader,nounits"], 10)
        return int(out.stdout.strip().splitlines()[0])
    except Exception:
        return -1


# ─────────────────────────────── LM Studio ──────────────────────────────────
def lms_available() -> bool:
    return LMS.exists()


def lms_server_up(endpoint: str = "http://127.0.0.1:1234/v1") -> bool:
    return _http_ok(endpoint.rstrip("/") + "/models")


def lms_server_start(endpoint: str = "http://127.0.0.1:1234/v1") -> None:
    """`lms server start` — the same command you would type. Idempotent: the
    server surviving a closed app window is normal, not an error."""
    if lms_server_up(endpoint):
        return
    if not lms_available():
        raise ServiceError(f"LM Studio CLI not found at {LMS}")
    out = _run([str(LMS), "server", "start"])
    if out.returncode != 0:
        raise ServiceError(f"`lms server start` failed: {(out.stderr or out.stdout).strip()[:300]}")
    for _ in range(30):
        if lms_server_up(endpoint):
            return
        time.sleep(1)
    raise ServiceError("`lms server start` reported success but the API never answered")


def lms_loaded() -> list:
    """Identifiers of the models actually resident in memory right now."""
    if not lms_available():
        return []
    out = _run([str(LMS), "ps", "--json"], 60)
    if out.returncode != 0:
        return []
    try:
        data = json.loads(out.stdout or "[]")
    except json.JSONDecodeError:
        return []
    rows = data if isinstance(data, list) else data.get("models", [])
    ids = []
    for row in rows:
        if isinstance(row, dict):
            ids.append(row.get("identifier") or row.get("modelKey") or row.get("path") or "?")
    return ids


def lms_load(model: str, gpu: str = "max", context: int = 4096,
             identifier: str | None = None) -> float:
    """Load a model fully onto the GPU. Returns the load time in seconds."""
    if not lms_available():
        raise ServiceError(f"LM Studio CLI not found at {LMS}")
    cmd = [str(LMS), "load", model, "--gpu", gpu, "-c", str(context), "-y"]
    if identifier:
        cmd += ["--identifier", identifier]
    t0 = time.time()
    out = _run(cmd, timeout=900)
    if out.returncode != 0:
        raise ServiceError(f"`lms load {model}` failed: {(out.stderr or out.stdout).strip()[:400]}")
    return time.time() - t0


def lms_unload_all() -> None:
    """Free the VRAM before handing the GPU to ComfyUI."""
    if not lms_available():
        return
    _run([str(LMS), "unload", "--all"], 120)


# ──────────────────────────────── ComfyUI ───────────────────────────────────
COMFY_UNIT = "comfyui-jpvocab"


def comfy_up(host: str = "127.0.0.1:8188") -> bool:
    return _http_ok(f"http://{host}/system_stats")


def comfy_start(comfy_dir: Path, host: str = "127.0.0.1:8188", extra_args: list = None) -> None:
    """Start ComfyUI as a transient user service, so it outlives this shell and
    can be stopped by name. Already running is fine."""
    if comfy_up(host):
        return
    python = comfy_dir / ".venv" / "bin" / "python"
    if not python.exists():
        python = Path("python3")
    listen, port = host.split(":")
    cmd = [
        "systemd-run", "--user", f"--unit={COMFY_UNIT}", "--collect",
        f"--working-directory={comfy_dir}",
        str(python), "main.py", "--listen", listen, "--port", port,
    ] + (extra_args or [])
    out = _run(cmd, 60)
    if out.returncode != 0:
        raise ServiceError(f"could not start ComfyUI: {(out.stderr or out.stdout).strip()[:300]}")
    for _ in range(120):
        if comfy_up(host):
            return
        time.sleep(2)
    raise ServiceError("ComfyUI did not answer /system_stats within 240s")


def comfy_stop() -> None:
    _run(["systemctl", "--user", "stop", COMFY_UNIT], 60)
