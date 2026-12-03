"""Chat project chip → filesystem cwd for every harness agent.

The kernel owns this. Adapters may refine the path (WSL conversion, nested
git already applied here) but must not jump to a different project to
preserve a CLI ``--resume`` id.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Optional


def _norm(path: str) -> str:
    try:
        return str(Path(path).resolve())
    except Exception:
        return str(path or "")


def _inside_repo(path: Path) -> bool:
    """True when ``path`` or one of its parents holds ``.git`` (filesystem only)."""
    return any((d / ".git").exists() for d in (path, *path.parents))


def nested_git_roots(root: Path) -> list:
    """Git repos one level below a registered folder that is not a repo itself.

    A project can be registered at a folder whose repository sits in a child
    (any name: ``source/``, ``repo/`` …). Filesystem checks only, no ``git``.
    """
    try:
        if not root.is_dir() or _inside_repo(root):
            return []
        from scripts.utilities.git_pending_changes import _iter_git_child_dirs
        return [child for child in _iter_git_child_dirs(root) if (child / ".git").exists()]
    except OSError:
        return []


def cwd_alias_candidates(cwd: str) -> list:
    """Same-project aliases so a CLI session survives the cwd flipping between them:
    a repo root and its ``src/``, and a registered folder and the repo nested
    directly under it. Unrelated projects never alias each other.
    """
    out: list = []
    seen = set()

    def _add(raw: str) -> None:
        n = _norm(raw)
        if not n:
            return
        key = n.lower()
        if key in seen:
            return
        seen.add(key)
        out.append(n)

    _add(cwd)
    try:
        p = Path(cwd).resolve()
    except Exception:
        return out
    if p.name.lower() == "src" and p.parent.exists():
        _add(str(p.parent))
    if (p / "src").is_dir():
        _add(str(p / "src"))
    try:
        if (p / ".git").exists() and not _inside_repo(p.parent):
            _add(str(p.parent))  # nested repo → the folder it was registered under
    except OSError:
        pass
    for child in nested_git_roots(p):
        _add(str(child))
    return out


def same_project(left: str, right: str) -> bool:
    """True when both paths are the same folder or an alias of it (``cwd_alias_candidates``)."""
    if not left or not right:
        return False
    a = {p.lower() for p in cwd_alias_candidates(left)}
    b = {p.lower() for p in cwd_alias_candidates(right)}
    return bool(a & b)


def constrain_to_project(requested: str, candidate: str) -> str:
    """Keep ``candidate`` only when it is the requested project (or alias)."""
    if candidate and requested and same_project(requested, candidate):
        return _norm(candidate) or candidate
    return _norm(requested) or requested or candidate


def resolve_harness_cwd(
    project_path: Optional[str],
    *,
    fallback: Optional[str] = None,
) -> str:
    """Resolve the chat project chip to a directory the CLI should run in.

    Preference:
    1. Existing directory from ``project_path`` (absolute)
    2. Nested git worktree one level down (``nested_git_roots``)
    3. ``fallback`` (registered default project), then process cwd

    Never replace a valid project directory with process cwd. This keeps the CLI in the project selected by the user.
    """
    chosen = _existing_dir(project_path)
    if not chosen:
        chosen = _existing_dir(fallback)
    if not chosen:
        chosen = os.getcwd()
    try:
        from scripts.utilities.git_pending_changes import resolve_git_workdir

        git_ws = resolve_git_workdir(chosen)
        if git_ws:
            git_n = _norm(git_ws)
            if not chosen or same_project(chosen, git_n):
                return git_n or git_ws
            try:
                if Path(git_n).parent.resolve() == Path(chosen).resolve():
                    return git_n or git_ws
            except Exception:
                pass
    except Exception:
        pass
    return chosen


def _existing_dir(raw: Optional[str]) -> Optional[str]:
    text = (raw or "").strip()
    if not text:
        return None
    try:
        p = Path(text).expanduser()
        if not p.is_absolute():
            p = Path(os.path.abspath(str(p)))
        else:
            p = p.resolve()
        if p.is_dir():
            return str(p)
    except OSError:
        return None
    return None
