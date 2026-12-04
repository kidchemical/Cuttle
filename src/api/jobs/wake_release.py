"""Cancel the wake-up a chat would get when background work ends.

Cuttle wakes a chat when work that outlived a turn ends: a ``job_watch
watch-unit`` watch, a Claude background task (``agent_harness.background_handoff``)
or a detached process nothing was watching (``api.jobs.unwatched``). That is the
default because an agent that forgets to ask for the wake would otherwise lose
its job. The agent can still know better, so this is the opt-out:

* ``release`` — "do not wake me for this": the work keeps running, its wake is
  cancelled (``python -m api.job_watch release``). For a browser left open, a
  dev server, a build whose result no longer matters.
* ``ended`` — the work was ended on purpose through Cuttle
  (``processes.end_process``: ``python -m api.jobs end-process``, End in the
  UI). Ending means the chat is not woken to hear that it ended (a build the
  agent itself stopped woke it eight minutes later to say so, CH-002941-151).

A released process must not be picked up again by the unwatched sweep, so its
tree is marked with the same receipts the sweep leaves for work it already
reported (``unit_watch/finished/<chat>/bg-<pid>-<create_time>.json``).
"""

from __future__ import annotations

from typing import Any, Dict, Iterable, List, Set


def _chat(raw: Any) -> str:
    from api.jobs.processes import _bare_chat

    return _bare_chat(raw)


def _marker_id(pid: Any, create_time: Any) -> str:
    return f"bg-{int(pid)}-{int(float(create_time or 0))}"


def is_released(chat: Any, pid: Any, create_time: Any) -> bool:
    """Whether this process was released (or already reported) for the chat."""
    from api.job_watch import unit_watch_dir

    try:
        return (unit_watch_dir() / "finished" / _chat(chat) / (_marker_id(pid, create_time) + ".json")).is_file()
    except (OSError, TypeError, ValueError):
        return False


def _trees(chat: str, pids: Set[int], units: Set[str]) -> List[Dict[str, Any]]:
    """Live processes of the chat under ``pids`` (or inside ``units``), descendants included."""
    from api.jobs import processes

    records = [r for r in processes.scan(max_age=0) if r.get("chat_session_id") == chat]
    wanted = {int(r["pid"]) for r in records
              if int(r["pid"]) in pids or str(r.get("unit") or "").removesuffix(".service") in units}
    grew = True
    while grew:
        more = {int(r["pid"]) for r in records if int(r.get("ppid") or 0) in wanted} - wanted
        grew = bool(more)
        wanted |= more
    return [r for r in records if int(r["pid"]) in wanted]


def _mark(chat: str, nodes: Iterable[Dict[str, Any]]) -> int:
    from api.job_watch import _archive_unit

    count = 0
    for node in nodes:
        try:
            _archive_unit({"id": _marker_id(node["pid"], node.get("create_time")), "chat_session_id": int(chat),
                           "pid": int(node["pid"]), "label": str(node.get("cmdline") or node.get("name") or "")[:200],
                           "marker": True},
                          {"state": "done", "exit": None, "result": "", "released": True, "label": "wake released"})
            count += 1
        except (OSError, TypeError, ValueError):
            continue
    return count


def _watch_pids(record: Dict[str, Any]) -> Set[int]:
    pids = {int(record.get("pid") or 0)}
    for pair in record.get("also_pids") or ():
        try:
            pids.add(int(pair[0]))
        except (TypeError, ValueError, IndexError):
            continue
    return pids - {0}


def release(chat_session_id: Any, *, job_id: str = "", pid: int = 0, unit: str = "",
            task: str = "") -> Dict[str, Any]:
    """Cancel the wake for one piece of this chat's background work; it keeps running.

    Name it by watch id, pid (the watched one or any process of the job), systemd
    unit, or Claude background task id. Raises ``LookupError`` when nothing of
    this chat matches."""
    from api import job_watch
    from api.agent_harness import background_handoff

    chat = _chat(chat_session_id)
    if not chat.isdigit():
        raise LookupError("no chat: pass --chat CH-… (or run where CUTTLE_CHAT_SESSION_ID is set)")
    job_id, unit, task = str(job_id or "").strip(), str(unit or "").strip().removesuffix(".service"), str(task or "").strip()
    pid = int(pid or 0)
    if not (job_id or pid or unit or task):
        raise LookupError("name the work: --id <watch id>, --pid <n>, --unit <name> or --task <id>")
    released: List[Dict[str, Any]] = []
    pids: Set[int] = {pid} - {0}
    units: Set[str] = set()
    for record in job_watch.unit_watch_records(chat):
        record_unit = str(record.get("unit") or "").removesuffix(".service")
        if not ((job_id and record.get("id") == job_id) or (unit and record_unit == unit)
                or (pid and pid in _watch_pids(record))):
            continue
        if job_watch.release_unit_watch(record):
            released.append({"kind": "watch", "id": record.get("id"), "label": record.get("label") or ""})
            pids |= _watch_pids(record)
            if record_unit:
                units.add(record_unit)
    for item in background_handoff.release(chat, task_id=task, pids=pids):
        released.append({"kind": "background_task", "id": item.get("task_id"), "label": item.get("label") or ""})
        pids |= {int(p["pid"]) for p in item.get("procs") or () if p.get("pid")}
    if unit:
        units.add(unit)
    nodes = _trees(chat, pids, units)
    marked = _mark(chat, nodes)
    if not released and not marked:
        raise LookupError("nothing of this chat matches: see `python -m api.jobs processes` and "
                          "`python -m api.job_watch units`")
    if not released:
        released.append({"kind": "process", "id": pid or unit, "label": str((nodes[0].get("cmdline") or "") if nodes else "")[:120]})
    try:
        from api.jobs import work_tree

        work_tree.invalidate()
    except Exception:
        pass
    return {"ok": True, "chat_session_id": int(chat), "released": released, "processes": marked}


def ended(chat_session_id: Any, pids: Iterable[int]) -> List[Dict[str, Any]]:
    """Processes of the chat were ended on purpose: cancel the wake for their end."""
    from api import job_watch
    from api.agent_harness import background_handoff

    chat, gone = _chat(chat_session_id), {int(p) for p in pids if p}
    if not chat.isdigit() or not gone:
        return []
    out: List[Dict[str, Any]] = []
    for record in job_watch.unit_watch_records(chat):
        if gone & _watch_pids(record) and not record.get("stopped_by_user"):
            # The watch resolves on the next poll, once the rest of its tree is gone too.
            record["stopped_by_user"] = True
            job_watch._rewrite_pending(record)
            out.append({"kind": "watch", "id": record.get("id")})
    for item in background_handoff.release(chat, pids=gone):
        out.append({"kind": "background_task", "id": item.get("task_id")})
    return out
