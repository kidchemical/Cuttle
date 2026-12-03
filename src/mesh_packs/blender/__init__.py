"""Blender mesh pack: the ``blender_render`` job type and a frame-sharding render farm.

Enable with ``device_workers.packs: ["blender"]`` (``api.device_workers.packs``).

* ``blender_render`` (:mod:`mesh_packs.blender.render`) renders a frame range headless.
* The farm (:mod:`mesh_packs.blender.farm`) shards a range across workers that
  advertise ``capabilities.blender``, watches the batch and gap-fills missing frames;
  CLI verbs ``blender-shard`` / ``batch-status`` / ``gap-fill`` / ``batch-watch``
  (:mod:`mesh_packs.blender.cli`) and ``/api/workers/jobs/blender-shard`` +
  ``/jobs/batch/…`` (:mod:`mesh_packs.blender.routes`).
* Each worker's sec/frame is kept in its meta (:mod:`mesh_packs.blender.profiles`);
  finished batches can post to a chat (:mod:`mesh_packs.blender.render_results`).
* ``command`` jobs may name ``blender``; an open Blender a person is using is an
  interactive session, and admission keeps :data:`INTERACTIVE_BURST` free for it.
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Tuple

from mesh_packs.blender import render
from mesh_packs.blender.routes import BLUEPRINT  # noqa: F401  (mounted by api.device_workers.routes)

LABEL = "Blender"
ADAPTERS = (render,)
# Kept free while a person has Blender open (their next bake or render): RAM MB, VRAM MB.
INTERACTIVE_BURST = {LABEL: (2048, 2048)}
MODULES = ("mesh_packs.blender.render", "mesh_packs.blender.profiles", "mesh_packs.blender.farm")
# ``workers submit`` reads these from action params and requires ``blender`` for renders.
SUBMIT_FIELDS = ("blend_file", "frame_start", "frame_end", "engine", "blender_bin")
SUBMIT_REQUIREMENTS = {render.TYPE: ("blender",)}
_EXES = {"blender", "blender.exe"}
_INTENT = re.compile(r"\b(blender|render\s+frames?|frame\s*range|\.blend\b|optix|cycles|eevee)\b", re.I)


class _Blender:
    def find(self, args: List[str], params: Dict[str, Any]) -> str:
        path = render.find_blender_executable(str(params.get("blender_bin") or ""))
        if path:
            return path
        raise LookupError("Blender is not installed here")

    def installed(self) -> Optional[bool]:
        return True if render.find_blender_executable() else None


PROGRAMS = {"blender": _Blender()}


def classify_process(exe: str, name: str, args: List[str]) -> Optional[Tuple[str, bool]]:
    if exe not in _EXES and name not in _EXES:
        return None
    # A background run (blender -b) is a job, not a person's session.
    return LABEL, bool({"-b", "--background"} & set(args))


def capabilities() -> Dict[str, Any]:
    from api.device_workers.capabilities import _which

    path = render.find_blender_executable()
    return {"blender": bool(path), "blender_bin": path or None,
            "blender_gpu": "optix" if _which("nvidia-smi") else None,
            "blender_python_expr": True}


def classify_intent(text: str) -> Optional[Dict[str, Any]]:
    if _INTENT.search(text or ""):
        return {"kind": render.TYPE, "reason": "blender_keywords", "confidence": 0.75}
    return None


def plan(classification: Dict[str, Any], online: List[Dict[str, Any]], self_worker_id: str) -> Dict[str, Any]:
    from mesh_packs.blender.farm import pick_blender_workers

    targets = pick_blender_workers(online, prefer_remote=True, self_worker_id=self_worker_id)
    out: Dict[str, Any] = {"blender_workers": [w.get("worker_id") for w in targets], "advice": []}
    if classification.get("kind") != render.TYPE:
        return out
    if not targets:
        out["advice"].append("no online worker reports capabilities.blender")
    elif len(targets) >= 2:
        out["advice"].append(f"ready to shard across {len(targets)} blender workers via workers.blender-shard")
    if targets:
        out["next"] = "workers.blender-shard"
    return out


def on_job_complete(store: Any, worker_id: str, job: Dict[str, Any]) -> None:
    from mesh_packs.blender.profiles import maybe_record_job_result
    from mesh_packs.blender.render_results import reconcile_job

    try:
        maybe_record_job_result(store, worker_id, job)
    finally:
        reconcile_job(store, job)


def add_cli(sub: Any) -> Dict[str, Any]:
    from mesh_packs.blender.cli import add_cli as add

    return add(sub)
