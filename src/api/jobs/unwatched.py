"""Watch detached work an agent left running with nothing watching it.

An agent that starts work with ``nohup`` / ``setsid`` / ``&`` (or over ``ssh``)
instead of ``systemd-run`` + ``job_watch watch-unit`` leaves a process that
outlives its turn with no card and nothing to wake the chat when it ends: the
chat looks idle while work runs, and the result is never read. The process
still carries the chat's run markers (``api.jobs.processes``), so Cuttle can
close the gap itself: once the chat's turn is over, each such detached root
gets an ordinary pid watch (``job_watch.register_unit_watch``). The chat shows
the background card, and the host resumes it once when the process exits.

Not adopted: work that already reports its own end — a pid or unit watch on
it, a Claude background hand-off (``agent_harness.background_handoff``) or its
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


def candidates(index: Dict[str, Dict[str, Any]], *, busy_chats: Set[str], handed_off: Set[int],
               known_ids: Set[str], now: float) -> List[Dict[str, Any]]:
    """Detached roots to adopt, as ``{chat, node}`` (pure)."""
    out = []
    for chat, entry in index.items():
        if chat in busy_chats or entry.get("waits"):
            continue
        watched = {int(w.get("pid") or 0) for w in entry.get("watches") or ()}
        for root in entry.get("roots") or ():
            if not root.get("detached"):
                continue
            if now - float(root.get("create_time") or now) < GRACE_SEC:
                continue
            nodes = list(_tree(root))
            pids = {int(n["pid"]) for n in nodes}
            if pids & (watched | handed_off):
                continue
            if any(_OWN_REPORTING.search(str(n.get("cmdline") or "")) for n in nodes):
                continue
            if watch_id(root) in known_ids:
                continue
            out.append({"chat": chat, "node": root})
    return out


def describe(node: Dict[str, Any]) -> str:
    cmd = " ".join(str(node.get("cmdline") or node.get("name") or "").split())
    return cmd if len(cmd) <= 120 else cmd[:117] + "…"


def resume_message(node: Dict[str, Any]) -> str:
    return (
        "A background process this chat started has ended. It was left running with nothing watching it, "
        f"so Cuttle watched it: `{describe(node)}` (PID {int(node['pid'])}). Read its output or results, "
        "tell the user what happened, and continue the task. Next time, start detached work with "
        "systemd-run + `python -m api.job_watch watch-unit` (headless-turns.md) so its card shows real steps."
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
    from api.job_watch import register_unit_watch
    from api.jobs import work_tree

    now = time.time() if now is None else now
    index = work_tree.index()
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
            )
        except ValueError:
            continue  # exited meanwhile, or the chat is gone
        done.append({"chat": item["chat"], "pid": int(node["pid"]), "id": res["id"]})
    if done:
        work_tree.invalidate()
    return done
