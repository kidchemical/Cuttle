"""The per-toggle System care sweeps (job hygiene, machine resources) and the host-measured wake triggers:
job finished while idle, job output gone quiet, GPU overlap."""

from __future__ import annotations

import pytest

from api.chat_ops import checkpoints as cp, machine_sweep as ms, service, store, system_care, triggers
from tests.chat_ops.test_chat_ops import _ch, _snap, _tick, chats, isolated_home  # noqa: F401

NOW = 1_800_000_000.0


def _owner(chat, *, state="watch", watches=(), processes=()):
    return {"chat_session_id": str(chat), "handle": f"CH-{int(chat):06d}", "state": state, "children": [],
            "watches": list(watches), "waits": [], "processes": list(processes)}


def _proc(pid, *children, name="app"):
    return {"pid": pid, "name": name, "create_time": 1.0, "rss": 1, "children": list(children)}


def _schedule(chats, **kw):
    db, _owner_, sup, target, _foreign = chats
    return service.supervise(_ch(target), _ch(sup), every=900, db=db, **kw)["operation"]


def _checkins(checkins, cid):
    return [c for c in checkins if c["payload"].get("checkpoint") == cid]


def test_quiet_job_heavy_overlap_disk_and_finished_news_are_measured():
    rows = [{"job_id": "a", "unit": "bake", "kind": "unit", "scheduled": False, "progress_at": NOW - 1500},
            {"job_id": "b", "unit": "", "kind": "unit", "scheduled": False, "progress_at": None},
            {"job_id": "c", "unit": "nightly", "kind": "unit", "scheduled": True, "progress_at": NOW - 9999}]
    assert [r["job_id"] for r in ms.stalled(rows, 20, NOW)] == ["a"]  # no signal / armed timer: never "quiet"
    assert ms.stalled(rows, 30, NOW) == []

    # Any program on the GPU counts, found through the agent's process tree (a child of its root here).
    tree = {"owners": [_owner(2, processes=[_proc(10, _proc(11))]), _owner(5, processes=[_proc(20)])]}
    gpu = [{"pid": 11, "name": "renderer", "used_mb": 900}, {"pid": 20, "name": "trainer", "used_mb": 400}]
    both = ms.overlap(ms.heavy(tree, gpu, ["2"]))
    assert sorted((r["handle"], r["root"], r["name"]) for r in both) == [("CH-000002", 10, "renderer"),
                                                                          ("CH-000005", 20, "trainer")]
    assert ms.overlap(ms.heavy(tree, gpu, ["7"])) == []  # neither is this chat's
    assert ms.overlap(ms.heavy(tree, gpu[:1], ["2"])) == []  # an agent process off the GPU is not a GPU job
    foreign = [gpu[0], {"pid": 99, "name": "desktop", "used_mb": 900}]
    assert ms.overlap(ms.heavy(tree, foreign, ["2"])) == []  # a GPU app no agent started is listed, not an overlap

    assert ms.disk_low({"total": 100 * 1024 ** 3, "free": 2 * 1024 ** 3})
    assert not ms.disk_low({"total": 10 * 1024 ** 4, "free": 200 * 1024 ** 3})

    receipts = [{"chat_session_id": 2, "finished_ts": NOW - 300}, {"chat_session_id": 5, "finished_ts": NOW - 200},
                {"chat_session_id": 2, "finished_ts": NOW - 10}]
    news, mark = ms.finished_news(receipts, NOW - 1000, NOW, working={"5"})
    assert [r["chat_session_id"] for r in news] == [2] and mark == NOW - 200  # the fresh one waits out the grace


def test_each_sweep_is_in_the_check_in_only_when_its_toggle_is_on(chats, monkeypatch):
    monkeypatch.setattr(ms, "_disks", lambda paths: [{"path": "/w", "total": 2 * 1024 ** 4, "free": 1024 ** 4,
                                                       "low": False}])
    monkeypatch.setattr(ms, "_timers", lambda: [{"unit": "run-bake.timer", "next_ts": 1.0}])
    texts = {}
    for system in ("processes", "memory", "none"):
        sched = _schedule(chats, system=system, checkpoints={})
        texts[system] = next(c["payload"]["text"] for c in _tick(chats, sched, _snap("idle"), monkeypatch)
                             if c["payload"]["schedule_id"] == sched["id"])
        store.cancel(sched["id"], chats[2])
    hygiene, resources = "**Job hygiene sweep**", "**Machine resources**"
    assert hygiene in texts["processes"] and "`run-bake.timer`" in texts["processes"]
    assert resources not in texts["processes"] and "Disk `/w`" not in texts["processes"]
    assert resources in texts["memory"] and "Disk `/w`: 1.0 TB free" in texts["memory"]
    assert hygiene not in texts["memory"] and "run-bake" not in texts["memory"]
    assert hygiene not in texts["none"] and resources not in texts["none"]


def test_quiet_output_and_gpu_overlap_wake_the_supervisor_once_each(chats, monkeypatch):
    db, _o, sup, target, _f = chats
    other = db.create_chat_session(_o, "other lane")
    watch = {"job_id": "bake", "kind": "unit", "unit": "bake.service", "label": "Light bake", "started_at": 1.0}
    tree = {"owners": [_owner(target, watches=[watch], processes=[_proc(10)]), _owner(other, processes=[_proc(20)])]}
    monkeypatch.setattr(system_care, "_work_tree", lambda: tree)
    monkeypatch.setattr(ms, "_nvidia_apps", lambda: (True, [{"pid": 10, "name": "bake", "used_mb": 700},
                                                            {"pid": 20, "name": "trainer", "used_mb": 900}]))
    monkeypatch.setattr(ms, "progress_at", lambda row: __import__("time").time() - 40 * 60 - 30)
    sched = _schedule(chats, system="none", checkpoints={"log_stalled": {"minutes": 30}, "gpu_overlap": {}})
    checkins = _tick(chats, sched, _snap("busy"), monkeypatch)
    quiet, gpu = _checkins(checkins, "log_stalled"), _checkins(checkins, "gpu_overlap")
    assert len(quiet) == 1 and "Light bake" in quiet[0]["payload"]["text"] and "quiet 40 min" in quiet[0]["payload"]["text"]
    assert len(gpu) == 1 and f"CH-{other:06d} GPU app `trainer`" in gpu[0]["payload"]["text"]
    for c in checkins:
        store.finish(c["id"], "done", {})
    assert len(_tick(chats, sched, _snap("busy"), monkeypatch)) == len(checkins)  # already told: no new wake


def test_finished_job_wakes_only_when_its_chat_stays_idle(chats, monkeypatch):
    import time
    db, _o, sup, target, _f = chats
    receipts = []
    monkeypatch.setattr(ms, "_receipts", lambda chats_: list(receipts))
    sched = _schedule(chats, system="none", checkpoints={"job_finished": {}})
    first = _tick(chats, sched, _snap("idle"), monkeypatch)  # baseline
    for c in first:
        store.finish(c["id"], "done", {})
    assert store.find(sched["id"])["result"]["jobs_finished_seen"] >= time.time() - 100
    store.patch_result(sched["id"], jobs_finished_seen=time.time() - 1000)  # the baseline, 1000 s ago
    receipts.append({"id": "build", "unit": "build.service", "chat_session_id": target, "handoff": "delivered",
                     "finished_ts": time.time() - 200, "outcome": {"label": "build.service exited (status 0)"}})
    hit = _checkins(_tick(chats, sched, _snap("idle"), monkeypatch), "job_finished")
    assert len(hit) == 1 and "build.service exited (status 0)" in hit[0]["payload"]["text"]
    store.finish(hit[0]["id"], "done", {})
    receipts.append({"id": "b2", "chat_session_id": target, "finished_ts": time.time() - 150, "outcome": {}})
    monkeypatch.setattr(system_care, "_work_tree", lambda: {"owners": [_owner(target, state="running")]})
    after = _checkins(_tick(chats, sched, _snap("busy"), monkeypatch), "job_finished")
    assert [c["id"] for c in after] == [hit[0]["id"]]  # its chat is working on it: no second wake


def test_a_resolved_watch_pulls_the_check_forward_and_defaults_apply(chats):
    db, _o, sup, target, _f = chats
    sched = _schedule(chats)  # no checkpoints given: the defaults
    assert set(sched["payload"]["checkpoints"]) == set(cp.DEFAULT_CHECKPOINTS)
    assert sched["payload"]["system"] == {"processes": True, "memory": False, "display": False}
    assert "checkpoints" not in _schedule(chats, checkpoints={})["payload"]  # {} = none
    assert triggers.on_jobs_finished([target], db=db, now=0) == [sched["id"]]
    assert store.find(sched["id"])["due"] <= ms.JOB_FINISHED_GRACE_SEC + 5
    with pytest.raises(ValueError, match="5–240"):
        cp.parse_checkpoints({"log_stalled": {"minutes": 2}})
