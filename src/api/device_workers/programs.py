"""Programs a worker can run for a ``command`` job, found without any setup.

A command job names a program (``ffmpeg``, ``git`` …) instead of a path, and the
worker finds it: on PATH, or through an enabled mesh pack that knows where its
app installs (``api.device_workers.packs``: editors under their own launcher's
folders, version picked from the project). Nothing has to be registered first;
a program the worker cannot find fails the job with the reason.

``installed()`` is what the worker advertises in its heartbeat (``program_<name>``
capabilities, so placement skips machines without the program) and what agents
read in ``workers list``.
"""

from __future__ import annotations

import os
import re
import shutil
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

# Looked up on every machine and advertised when found. Any other name still
# runs where it is on PATH; it just is not used for placement.
KNOWN = ("ffmpeg", "git", "python", "node", "dotnet", "magick")

_CACHE_TTL = 60.0
_cache: Dict[str, object] = {"at": 0.0, "value": None}


def _pack_programs() -> Dict[str, Any]:
    from api.device_workers import packs

    return packs.programs()


def find(name: str, *, args: Optional[List[str]] = None, params: Optional[Dict[str, Any]] = None) -> str:
    """Absolute path of program ``name`` on this machine; ``LookupError`` saying why when it is missing.

    An absolute path is used as given. A pack's program may pick a version from
    the job (``args``, ``params``)."""
    raw = (name or "").strip()
    if not raw:
        raise LookupError("no program named")
    if os.path.isabs(raw):
        if Path(raw).is_file():
            return raw
        raise LookupError(f"{raw} does not exist here")
    key = raw.lower()
    program = _pack_programs().get(key)
    if program is not None:
        return program.find(list(args or []), dict(params or {}))
    if key == "python":
        return sys.executable
    path = shutil.which(raw)
    if path:
        return path
    raise LookupError(f"{raw} is not installed here (not on PATH)")


def installed() -> Dict[str, object]:
    """``{name: versions-or-True}`` for the known programs this machine has (cached a minute)."""
    now = time.time()
    if _cache["value"] is not None and now - float(_cache["at"]) < _CACHE_TTL:
        return dict(_cache["value"])  # type: ignore[arg-type]
    out: Dict[str, object] = {}
    for name, program in _pack_programs().items():
        try:
            found = program.installed()
        except Exception:
            found = None
        if found:
            out[name] = found
    for name in KNOWN:
        try:
            find(name)
            out[name] = True
        except LookupError:
            pass
    _cache.update(at=now, value=out)
    return dict(out)


def capability_key(name: str) -> str:
    return "program_" + re.sub(r"[^a-z0-9]+", "_", (name or "").strip().lower()).strip("_")


def known(name: str) -> Optional[str]:
    """``name`` normalised when it is one of the advertised programs, else None."""
    key = (name or "").strip().lower()
    return key if key in KNOWN or key in _pack_programs() else None


def prepare_args(name: str, args: List[str]) -> List[str]:
    """``args`` plus what a pack's program always needs (e.g. its log to stdout)."""
    program = _pack_programs().get((name or "").strip().lower())
    return program.prepare_args(list(args)) if program is not None and hasattr(program, "prepare_args") else args
