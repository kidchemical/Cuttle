"""Unity mesh pack: find Unity editors for ``command`` jobs and spot an open Editor.

Enable with ``device_workers.packs: ["unity"]`` (``api.device_workers.packs``).

* ``command`` jobs may name ``unity``: the editor matching the project's
  ``ProjectSettings/ProjectVersion.txt`` (``-projectPath``) is picked from
  Unity Hub's install folders, or ``params.unity_version`` pins one; ``-logFile -``
  is added when absent so the log streams into the job's output.
* An Editor a person has open (``-projectPath`` without ``-batchmode``) is an
  interactive session: admission keeps :data:`INTERACTIVE_BURST` free for it.
"""

from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path
from typing import Dict, List, Optional, Tuple

LABEL = "Unity Editor"
# Kept free for the Editor's next spike (entering Play, a bake): RAM MB, VRAM MB.
INTERACTIVE_BURST = {LABEL: (3072, 2048)}
_EXES = {"unity", "unity.exe"}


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


def _project(args: List[str]) -> str:
    for i, a in enumerate(args[:-1]):
        if a.lower() in ("-projectpath", "--projectpath"):
            return args[i + 1]
    return ""


class _Unity:
    def find(self, args: List[str], params: Dict[str, object]) -> str:
        return find_unity(_project(args), str(params.get("unity_version") or params.get("version") or ""))

    def installed(self) -> Optional[List[str]]:
        editors = unity_editors()
        return sorted(editors, key=_version_key) if editors else None

    def prepare_args(self, args: List[str]) -> List[str]:
        return args if any(a.lower() == "-logfile" for a in args) else args + ["-logFile", "-"]


PROGRAMS = {"unity": _Unity()}


def classify_process(exe: str, name: str, args: List[str]) -> Optional[Tuple[str, bool]]:
    # The Editor renames its main thread ("Unity Main Thre"), so match the executable.
    if exe not in _EXES and name not in _EXES:
        return None
    # Unity Hub's own `unity serve` helper is not the Editor.
    if "-projectpath" not in args:
        return None
    return LABEL, "-batchmode" in args


def capabilities() -> Dict[str, bool]:
    return {"unity": bool(unity_editors())}
