"""Stage adapters: mesh job types that drive a long-running provider.

Each adapter module exposes ``TYPE`` (the job type it runs) and two functions:

``validate(params) -> (ok, error)``
    Host-side submit check (no network, no provider calls).
``run(params) -> result``
    Worker-side. Reports progress through ``params["_on_progress"]`` with the
    store's progress fields (``units_done``/``units_total``, ``stage``,
    ``step``/``steps``, ``message``, ``preview_url``), stops when
    ``params["_cancelled"]()`` turns true, and recovers its provider-side work
    (same external id) when the job is retried after a worker restart.
    Raises ``JobExecError`` for permanent failures, and ``WorkloadStillRunning``
    when it gives up on a job whose provider-side work may still be going (a
    cancel the provider did not acknowledge), so the reservation stays held.
    Results may carry ``peak_ram_mb`` / ``peak_vram_mb`` (``api.device_workers.metrics``).
``stop(params) -> bool``
    Worker-side. Stop the provider-side work of an ended job (``params["_job_id"]``);
    True once nothing of it runs. The worker releases the job's reservation only then.

``requirements(params, reqs) -> reqs`` (optional)
    Host-side: capabilities a worker needs for this job, added at submit
    (``admission.with_service``), e.g. ``command`` needs the program it names.

The built-in executor types (``shell`` recipes, ``blender_render``, ``file_copy``)
stay in ``executor.py``; new providers go here. ``command`` runs what an agent
wrote (Unity builds, Blender scripts, …) with no recipe to register.
"""

from __future__ import annotations

from types import ModuleType
from typing import Dict, List, Optional

from api.device_workers.adapters import command, comfyui

_ADAPTERS: Dict[str, ModuleType] = {mod.TYPE: mod for mod in (comfyui, command)}


def get(job_type: str) -> Optional[ModuleType]:
    return _ADAPTERS.get((job_type or "").strip())


def names() -> List[str]:
    return sorted(_ADAPTERS)
