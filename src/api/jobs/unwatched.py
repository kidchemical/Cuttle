"""Watch detached work an agent left running with nothing watching it.

An agent that starts work with ``nohup`` / ``setsid`` / ``&`` (or over ``ssh``)
instead of ``systemd-run`` + ``job_watch watch-unit`` leaves a process that
outlives its turn with no card and nothing to wake the chat when it ends: the
chat looks idle while work runs, and the result is never read. The process
still carries the chat's run markers (``api.jobs.processes``), so Cuttle can
close the gap itself: once the chat's turn is over, each such detached root
gets an ordinary pid watch (``job_watch.register_unit_watch``). The chat shows
the background card, and the host resumes it once when the process exits.

An adopted watch covers the whole process tree, not only the root: children
it had (and gains while watched) are recorded on the watch, so one that
outlives the root keeps the watch pending instead of being adopted again as a
second job. The chat is resumed once, when the last of them exits.

Not adopted: work that already reports its own end — a pid watch on it or on
the tree it belongs to, a process inside a systemd unit with a ``watch-unit``
watch, a Claude background hand-off (``agent_harness.background_handoff``) or its
watcher, ``api.subagents`` runs (their hand-back), Cuttle's own watchers —
and anything in a chat whose turn is still running or waiting on background
work (the turn may still register a watch itself).

Runs in Flask's chat-ops pump only: process attribution treats the polling
process and its parent as the host, so the daemon would see every attached
CLI as detached.
"""

from __future__ import annotations

import re
import time
from typing import Any, Dict, Iterable, List, Optional, Set

# A turn that just ended gets this long to register its own watch.
GRACE_SEC = 60.0
_OWN_REPORTING = re.compile(r"\bapi\.(subagents|agent_harness\.background_handoff|job_watch)\b")


def _tree(node: Dict[str, Any]) -> Iterable[Dict[str, Any]]:
    yield node
    for child in node.get("children") or ():
        yield from _tree(child)


def watch_id(node: Dict[str, Any]) -> str:
    return f"bg-{int(node['pid'])}-{int(float(node.get('create_time') or 0))}"


def _unit_name(raw: Any) -> str:
    return str(raw or "").strip().removesuffix(".service")


def _watched(entry: Dict[str, Any]) -> tuple:
    """(pids, unit names) a chat's pending watches already cover."""
    pids: Set[int] = set()
    units: Set[str] = set()
    for w in entry.get("watches") or ():
        pids.add(int(w.get("pid") or 0))
        pids.update(int(p) for p in w.get("also_pids") or ())
        units.add(_unit_name(w.get("unit")))
    return pids - {0}, units - {""}


def candidates(index: Dict[str, Dict[str, Any]], *, busy_chats: Set[str], handed_off: Set[int],
               known_ids: Set[str], now: float) -> List[Dict[str, Any]]:
    """Detached roots to adopt, as ``{chat, node}`` (pure)."""
    out = []
    for chat, entry in index.items():
        if chat in busy_chats or entry.get("waits"):
            continue
        watched, units = _watched(entry)
        for root in entry.get("roots") or ():
            if not root.get("detached"):
                continue
            if now - float(root.get("create_time") or now) < GRACE_SEC:
                continue
            nodes = list(_tree(root))
            pids = {int(n["pid"]) for n in nodes}
            if pids & (watched | handed_off):
                continue
            if units and any(_unit_name(n.get("unit")) in units for n in nodes):
                continue  # inside a unit its own watch-unit watch follows
            if any(_OWN_REPORTING.search(str(n.get("cmdline") or "")) for n in nodes):
                continue
            if watch_id(root) in known_ids:
                continue
            out.append({"chat": chat, "node": root})
    return out


def _pairs(nodes: Iterable[Dict[str, Any]]) -> List[List[Any]]:
    return [[int(n["pid"]), float(n.get("create_time") or 0)] for n in nodes]


def tree_growth(index: Dict[str, Dict[str, Any]]) -> Dict[str, List[List[Any]]]:
    """New processes of already-adopted trees, by watch id (pure).

    A root still covered by an adopted ``bg-`` watch (its own pid, or a former
    child now re-parented) may have started more processes since; they join
    that watch so they are not adopted on their own when the root exits."""
    out: Dict[str, List[List[Any]]] = {}
    for entry in index.values():
        for w in entry.get("watches") or ():
            job = str(w.get("job_id") or "")
            if not job.startswith("bg-"):
                continue
            covered = {int(w.get("pid") or 0), *(int(p) for p in w.get("also_pids") or ())} - {0}
            new = [n for root in entry.get("roots") or () if int(root["pid"]) in covered
                   for n in _tree(root) if int(n["pid"]) not in covered]
            if new:
                out[job] = _pairs(new)
    return out


def describe(node: Dict[str, Any]) -> str:
    cmd = " ".join(str(node.get("cmdline") or node.get("name") or "").split())
    return cmd if len(cmd) <= 120 else cmd[:117] + "…"


def resume_message(node: Dict[str, Any]) -> str:
    return (
        "A background process this chat started has ended. It was left running with nothing watching it, "
        f"so Cuttle watched it: `{describe(node)}` (PID {int(node['pid'])}). If it was a job whose result "
        "you need, read its output and continue the task. If it was only a helper (a browser, a language "
        "server, a compiler daemon), say so in one line: do not investigate it or repeat earlier results. "
        "Next time, start detached work with systemd-run + `python -m api.job_watch watch-unit` "
        "(headless-turns.md) so its card shows real steps."
    )


# ── effects ─────────────────────────────────────────────────────────────────


def _busy_chats() -> Set[str]:
    from api.jobs import work_tree

    return {work_tree._bare(r.get("chat_session_id")) for r in work_tree._active_runs()} - {""}


def _handed_off_pids() -> Set[int]:
    import json

    from api.agent_harness.background_handoff import records_dir

    pids: Set[int] = set()
    try:
        paths = list(records_dir().glob("*.json"))
    except OSError:
        return pids
    for path in paths:
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        for task in record.get("tasks") or ():
            pids.update(int(p["pid"]) for p in task.get("procs") or () if p.get("pid"))
    return pids


def _known_ids(chats: Iterable[str]) -> Set[str]:
    """Ids already adopted: pending records, and finished receipts (so a pid is adopted once)."""
    from api.job_watch import unit_watch_dir, unit_watch_records

    ids = {str(r.get("id") or "") for r in unit_watch_records()}
    for chat in chats:
        try:
            ids |= {p.stem for p in (unit_watch_dir() / "finished" / chat).glob("bg-*.json")}
        except OSError:
            continue
    return ids


def sweep(*, now: Optional[float] = None) -> List[Dict[str, Any]]:
    """Adopt unwatched detached processes; the watches registered this pass."""
    from api.job_watch import extend_watch_pids, register_unit_watch
    from api.jobs import work_tree

    now = time.time() if now is None else now
    index = work_tree.index()
    for job, pairs in tree_growth(index).items():
        extend_watch_pids(job, pairs)
    found = candidates(index, busy_chats=_busy_chats(), handed_off=_handed_off_pids(),
                       known_ids=_known_ids(index), now=now)
    done = []
    for item in found:
        node = item["node"]
        try:
            res = register_unit_watch(
                pid=int(node["pid"]), chat_session_id=item["chat"], job_id=watch_id(node),
                label=f"Background process: {describe(node)}"[:200],
                title="Background process nothing was watching",
                resume_message=resume_message(node),
                also_pids=_pairs(list(_tree(node))[1:]),
            )
        except ValueError:
            continue  # exited meanwhile, or the chat is gone
        done.append({"chat": item["chat"], "pid": int(node["pid"]), "id": res["id"]})
    if done:
        work_tree.invalidate()
    return done
