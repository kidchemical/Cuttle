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
``POLICY`` (optional)
    Defaults for ``queue_ttl``, ``max_attempts``, ``idle_timeout``,
    ``hard_timeout`` (seconds) and ``progress_mode`` (``api.device_workers.job_policy``).
``cost_basis(params)`` (optional)
    What makes two runs cost the same (``api.device_workers.metrics.config_key``).

The built-in executor types (``shell`` recipes, ``file_copy``) stay in
``executor.py``. ``command`` runs what an agent wrote (a build, a script, …)
with no recipe to register. App-specific job types come from enabled mesh packs
(``api.device_workers.packs``).
"""

from __future__ import annotations

from types import ModuleType
from typing import Dict, List, Optional

from api.device_workers.adapters import command


def _adapters() -> Dict[str, ModuleType]:
    from api.device_workers import packs

    return {mod.TYPE: mod for mod in (command, *packs.adapters())}


def get(job_type: str) -> Optional[ModuleType]:
    return _adapters().get((job_type or "").strip())


def names() -> List[str]:
    return sorted(_adapters())


def policy(job_type: str, key: str) -> Optional[object]:
    """``POLICY[key]`` of the adapter that runs ``job_type``, else None."""
    adapter = get(job_type)
    return (getattr(adapter, "POLICY", None) or {}).get(key) if adapter is not None else None
