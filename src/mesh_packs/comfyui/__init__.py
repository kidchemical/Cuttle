"""ComfyUI mesh pack: the ``comfyui_prompt`` job type and the ComfyUI server as a service.

Enable with ``device_workers.packs: ["comfyui"]`` (``api.device_workers.packs``).
A worker running ComfyUI reports it under ``load.services.comfyui``; admission
credits the memory it already holds (cached models) back to its own jobs.
"""

from __future__ import annotations

from typing import Callable, List

from mesh_packs.comfyui import adapter

ADAPTERS = (adapter,)
SERVICE_JOB_TYPES = {adapter.TYPE: "comfyui"}
MODULES = ("mesh_packs.comfyui.adapter",)


def classify_service(name: str, cmdline: List[str], cwd: Callable[[], str]) -> str:
    """ComfyUI is usually ``python main.py`` started from its own folder, so the
    working directory counts as much as the command line."""
    joined = " ".join(cmdline or []).replace("\\", "/").lower()
    if not name.startswith("python") or "main.py" not in joined:
        return ""
    return "comfyui" if "comfyui" in (joined + " " + (cwd() or "").lower()) else ""
