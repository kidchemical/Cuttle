"""Programs a worker can run for a ``command`` job, found without any setup.

A command job names a program (``unity``, ``blender``, ``ffmpeg`` …) instead of a
path, and the worker finds it: Unity editors through Unity Hub's install folders,
Blender through ``capabilities.find_blender_executable``, everything else on PATH.
Nothing has to be registered first; a program the worker cannot find fails the
job with the reason.

``installed()`` is what the worker advertises in its heartbeat (``program_<name>``
capabilities, so placement skips machines without the program) and what agents
read in ``workers list``.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import sys
import time
from pathlib import Path
from typing import Dict, List, Optional

# Looked up on every machine and advertised when found. Any other name still
# runs where it is on PATH; it just is not used for placement.
KNOWN = ("unity", "blender", "ffmpeg", "git", "python", "node", "godot", "dotnet", "magick")

_CACHE_TTL = 60.0
_cache: Dict[str, object] = {"at": 0.0, "value": None}


def _hub_config_dir() -> Path:
    if os.name == "nt":
        return Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming") / "UnityHub"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "UnityHub"
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "UnityHub"


def _editor_roots() -> List[Path]:
    """Unity Hub's default editor folder for this OS plus its custom install path, if set."""
    if os.name == "nt":
        roots = [Path(os.environ.get("ProgramFiles") or r"C:\Program Files") / "Unity" / "Hub" / "Editor"]
    elif sys.platform == "darwin":
        roots = [Path("/Applications/Unity/Hub/Editor")]
    else:
        roots = [Path.home() / "Unity" / "Hub" / "Editor"]
    try:
        custom = json.loads((_hub_config_dir() / "secondaryInstallPath.json").read_text(encoding="utf-8"))
        if isinstance(custom, str) and custom.strip():
            roots.append(Path(custom.strip()))
    except (OSError, ValueError):
        pass
    return roots


def _editor_exe(version_dir: Path) -> Path:
    if os.name == "nt":
        return version_dir / "Editor" / "Unity.exe"
    if sys.platform == "darwin":
        return version_dir / "Unity.app" / "Contents" / "MacOS" / "Unity"
    return version_dir / "Editor" / "Unity"


def unity_editors() -> Dict[str, str]:
    """Installed Unity editors: version → executable path."""
    found: Dict[str, str] = {}
    env = (os.environ.get("UNITY_PATH") or "").strip()
    if env and Path(env).is_file():
        found["UNITY_PATH"] = env
    for root in _editor_roots():
        try:
            children = list(root.iterdir()) if root.is_dir() else []
        except OSError:
            continue
        for child in children:
            exe = _editor_exe(child)
            if exe.is_file():
                found.setdefault(child.name, str(exe))
    return found


def project_unity_version(project: str) -> str:
    """The editor version a Unity project was saved with ('' when it is not a Unity project)."""
    try:
        text = (Path(project) / "ProjectSettings" / "ProjectVersion.txt").read_text(encoding="utf-8")
    except OSError:
        return ""
    m = re.search(r"m_EditorVersion:\s*(\S+)", text)
    return m.group(1) if m else ""


def _version_key(version: str) -> tuple:
    """6000.0.3f1 → (1, ['6000', …]) sortable; 'a' < 'b' < 'f' < 'p' orders alpha/beta/final/patch.

    Non-version keys (``UNITY_PATH``) sort first, so the newest Hub editor wins."""
    if not version[:1].isdigit():
        return (0, [])
    return (1, [p.zfill(8) for p in re.findall(r"\d+|[a-z]+", version.lower())])


def find_unity(project: str = "", version: str = "") -> str:
    """The editor for ``version`` (else the one ``project`` was saved with, else the newest)."""
    editors = unity_editors()
    if not editors:
        raise LookupError("Unity is not installed here (no Unity Hub editors found)")
    wanted = version or (project_unity_version(project) if project else "")
    if wanted:
        if wanted in editors:
            return editors[wanted]
        raise LookupError(f"Unity {wanted} is not installed here (installed: {', '.join(sorted(editors))})")
    return editors[max(editors, key=_version_key)]


def find(name: str, *, project: str = "", version: str = "") -> str:
    """Absolute path of program ``name`` on this machine; ``LookupError`` saying why when it is missing.

    An absolute path is used as given."""
    raw = (name or "").strip()
    if not raw:
        raise LookupError("no program named")
    if os.path.isabs(raw):
        if Path(raw).is_file():
            return raw
        raise LookupError(f"{raw} does not exist here")
    key = raw.lower()
    if key == "unity":
        return find_unity(project, version)
    if key == "blender":
        from api.device_workers.capabilities import find_blender_executable

        path = find_blender_executable()
        if path:
            return path
        raise LookupError("Blender is not installed here")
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
    editors = unity_editors()
    if editors:
        out["unity"] = sorted(editors, key=_version_key)
    for name in KNOWN:
        if name == "unity":
            continue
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
    return key if key in KNOWN else None
