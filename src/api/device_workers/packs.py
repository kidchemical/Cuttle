"""Optional mesh packs: what the mesh knows about specific applications.

Core mesh code (this package) names no application. Everything app-shaped (where
an editor installs, which process is a person's open session, a renderer's job
type, a service's API) lives in a pack under ``src/mesh_packs/<name>/``, and a
pack does nothing until this install enables it:

* ``settings.json`` → ``device_workers.packs`` (a list of pack names; default none),
* ``CUTTLE_MESH_PACKS`` (comma-separated) for one process,
* on a remote worker, also the packs its coordinator announced on register, so
  enabling a pack on the Host enables it on every worker paired to it.

A pack is a Python package; every attribute below is optional:

``PROGRAMS``
    ``{name: program}`` for ``command`` jobs. A program has ``find(args, params)``
    (absolute path, ``LookupError`` with the reason when missing), ``installed()``
    (what to advertise: versions, ``True``, or ``None`` when absent) and
    ``prepare_args(args)`` (arguments the program always needs).
``classify_process(exe, name, args)``
    ``(label, headless)`` when the process is this app, else ``None``. A labelled
    process that is not headless is a person's session (``load.interactive``).
``INTERACTIVE_BURST``
    ``{label: (ram_mb, vram_mb)}`` kept free while that session is open.
``classify_service(name, cmdline, cwd)``
    Name of the long-lived service the process is, else ``""``; ``cwd`` is a
    callable (reading another process's folder is not free).
``SERVICE_JOB_TYPES``
    ``{job_type: service}`` for job types that run inside a service.
``ADAPTERS``
    Job-type modules (contract: ``api.device_workers.adapters``).
``capabilities()``
    Extra heartbeat capabilities.
``classify_intent(text)`` / ``plan(classification, online, self_worker_id)``
    Hooks for ``workers plan`` (``api.device_workers.intent``).
``on_job_complete(store, worker_id, job)``
    Called on the Host after a job succeeds.
``BLUEPRINT``
    Flask routes, mounted under ``/api/workers``; they check :func:`is_enabled`.
``add_cli(sub)``
    Adds subcommands to ``python -m api.device_workers.cli``; returns
    ``{verb: handler(args, env) -> result}``.
``MODULES``
    Module names the hot-reload refreshes (``capabilities.RELOAD_ORDER``).
"""

from __future__ import annotations

import importlib
import os
import pkgutil
from types import ModuleType
from typing import Any, Callable, Dict, Iterator, List, Optional, Tuple

PACKAGE = "mesh_packs"

# Names a coordinator announced to this worker (``worker_loop``); in-process only.
_announced: List[str] = []


def available() -> List[str]:
    """Every pack shipped with this checkout, enabled or not."""
    try:
        root = importlib.import_module(PACKAGE)
    except ImportError:
        return []
    return sorted(m.name for m in pkgutil.iter_modules(root.__path__) if m.ispkg)


def _clean(names: Any) -> List[str]:
    if isinstance(names, str):
        names = names.split(",")
    if not isinstance(names, (list, tuple, set)):
        return []
    return [str(n).strip().lower() for n in names if str(n).strip()]


def configured() -> List[str]:
    """Packs this install turned on (settings + env), before announcements."""
    from api.device_workers.config import _settings_block

    names = _clean(_settings_block().get("packs")) + _clean(os.environ.get("CUTTLE_MESH_PACKS") or "")
    return sorted(set(names))


def enabled_names() -> List[str]:
    known = set(available())
    return sorted(n for n in set(configured()) | set(_announced) if n in known)


def is_enabled(name: str) -> bool:
    return (name or "").strip().lower() in enabled_names()


def set_announced(names: Any) -> None:
    """Adopt the packs a coordinator enabled (the register response's ``mesh_packs``)."""
    _announced[:] = sorted(set(_clean(names)))


def load(name: str) -> Optional[ModuleType]:
    try:
        return importlib.import_module(f"{PACKAGE}.{name}")
    except ImportError:
        return None


def enabled() -> List[ModuleType]:
    return [m for m in (load(n) for n in enabled_names()) if m is not None]


def _each(attr: str) -> Iterator[Any]:
    for pack in enabled():
        value = getattr(pack, attr, None)
        if value is not None:
            yield value


def programs() -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    for table in _each("PROGRAMS"):
        out.update(table)
    return out


def adapters() -> List[ModuleType]:
    return [mod for mods in _each("ADAPTERS") for mod in mods]


def classify_process(exe: str, name: str, args: List[str]) -> Optional[Tuple[str, bool]]:
    for fn in _each("classify_process"):
        hit = fn(exe, name, args)
        if hit:
            return hit
    return None


def classify_service(name: str, cmdline: List[str], cwd: Callable[[], str]) -> str:
    for fn in _each("classify_service"):
        hit = fn(name, cmdline, cwd)
        if hit:
            return hit
    return ""


def interactive_burst() -> Dict[str, Tuple[int, int]]:
    out: Dict[str, Tuple[int, int]] = {}
    for table in _each("INTERACTIVE_BURST"):
        out.update(table)
    return out


def service_job_types() -> Dict[str, str]:
    out: Dict[str, str] = {}
    for table in _each("SERVICE_JOB_TYPES"):
        out.update(table)
    return out


def capabilities() -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    for fn in _each("capabilities"):
        try:
            out.update(fn())
        except Exception:
            continue
    return out


def on_job_complete(store: Any, worker_id: str, job: Dict[str, Any]) -> None:
    import logging

    for fn in _each("on_job_complete"):
        try:
            fn(store, worker_id, job)
        except Exception:
            logging.getLogger(__name__).exception("mesh pack completion hook failed")


def intent_hooks() -> List[ModuleType]:
    return [p for p in enabled() if hasattr(p, "classify_intent")]


def blueprints() -> List[Any]:
    """Every shipped pack's routes (mounted always; each route checks ``is_enabled``)."""
    return [bp for bp in (getattr(load(n), "BLUEPRINT", None) for n in available()) if bp is not None]


def reload_modules() -> List[str]:
    return [m for pack in enabled() for m in getattr(pack, "MODULES", ())] + [
        f"{PACKAGE}.{n}" for n in enabled_names()]
