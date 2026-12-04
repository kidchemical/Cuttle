"""An agent can give up the wake for background work, and ending work cancels it (``api.jobs.wake_release``)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time

import pytest

from api import job_watch as jw
from api.agent_harness import background_handoff as bh
from api.chat_ops import store
from api.jobs import processes, unwatched, wake_release

CHAT = 7301


@pytest.fixture(autouse=True)
def home(monkeypatch, tmp_path):
    monkeypatch.setenv("CUTTLE_HOME", str(tmp_path / "home"))
    monkeypatch.delenv("CUTTLE_CHAT_SESSION_ID", raising=False)
    (tmp_path / "home" / "output").mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(processes, "scan", lambda **kw: [])
    monkeypatch.setattr(processes, "invalidate", lambda: None)


def _notices():
    return [o for o in store.listing(CHAT) if o["kind"] == "notice"]


def _live(monkeypatch, *records):
    rows = [{"chat_session_id": str(CHAT), "ppid": 1, "create_time": 50.0, "cmdline": "job", "unit": "", **r}
            for r in records]
    monkeypatch.setattr(processes, "scan", lambda **kw: [dict(r) for r in rows])


def _handoff(procs, *, task_id="b9"):
    path = bh.records_dir() / "claude-7301-abc.json"
    path.write_text(json.dumps({
        "id": "claude-7301-abc", "chat_session_id": CHAT, "agent": "claude", "waited_sec": 0,
        "created_ts": time.time(),
        "tasks": [{"task_id": task_id, "label": "build", "output_file": "", "procs": procs,
                   "handback": "", "notified": False}]}), encoding="utf-8")
    return path


def test_a_released_pid_watch_never_wakes_the_chat_and_is_not_adopted_again(monkeypatch):
    monkeypatch.setattr(jw, "pid_alive", lambda pid: True)
    _live(monkeypatch, {"pid": 4242}, {"pid": 4243, "ppid": 4242, "create_time": 51.0})
    info = jw.register_unit_watch(pid=4242, chat_session_id=CHAT, resume_message="Pick it up.")
    out = wake_release.release(CHAT, pid=4242)
    assert out["released"] == [{"kind": "watch", "id": info["id"], "label": "Running: pid 4242"}]
    assert jw.unit_watch_records() == [] and _notices() == []
    assert jw.read_status(info["id"])["state"] == "done", "the card ends; the job was not stopped"
    monkeypatch.setattr(jw, "pid_alive", lambda pid: False)
    assert jw.poll_unit_watches() == [] and _notices() == []
    # The process and its child are still running with no watch: the sweep leaves them alone.
    assert wake_release.is_released(CHAT, 4242, 50.0) and wake_release.is_released(CHAT, 4243, 51.0)
    assert {"bg-4242-50", "bg-4243-51"} <= unwatched._known_ids([str(CHAT)])
    assert jw.recent_unit_results(CHAT)[0]["handoff"] == "cancelled"
    assert all(not r.get("marker") for r in jw.recent_unit_results(CHAT, limit=10))


def test_release_by_watch_id_or_unit_and_only_in_the_callers_chat(monkeypatch):
    monkeypatch.setattr(jw, "unit_state", lambda unit: {"queried": True, "running": True, "pid": 4242})
    jw.register_unit_watch(unit="dev-server", chat_session_id=CHAT, job_id="dev")
    with pytest.raises(LookupError):
        wake_release.release(CHAT + 1, job_id="dev")
    with pytest.raises(LookupError):
        wake_release.release(CHAT, job_id="something-else")
    assert len(jw.unit_watch_records()) == 1
    assert wake_release.release(CHAT, unit="dev-server.service")["released"][0]["id"] == "dev"
    assert jw.unit_watch_records() == []


def test_a_process_nothing_watches_yet_can_be_released_before_the_sweep_adopts_it(monkeypatch):
    _live(monkeypatch, {"pid": 500, "cmdline": "google-chrome http://x"}, {"pid": 501, "ppid": 500},
          {"pid": 900, "cmdline": "another job"})
    out = wake_release.release(CHAT, pid=500)
    assert out["released"][0]["kind"] == "process" and out["processes"] == 2
    index = {str(CHAT): {"roots": [
        {"pid": 500, "create_time": 50.0, "cmdline": "google-chrome", "detached": True, "children": []},
        {"pid": 900, "create_time": 50.0, "cmdline": "another job", "detached": True, "children": []}],
        "waits": [], "watches": []}}
    found = unwatched.candidates(index, busy_chats=set(), handed_off=set(),
                                 known_ids=unwatched._known_ids(index), now=10_000.0)
    assert [f["node"]["pid"] for f in found] == [900]
    with pytest.raises(LookupError):
        wake_release.release(CHAT, pid=12345)


def test_a_released_background_task_is_dropped_from_its_handoff(monkeypatch):
    import psutil

    me = {"pid": os.getpid(), "create_time": psutil.Process().create_time()}
    path = _handoff([me])
    assert wake_release.release(CHAT, task="b9")["released"][0] == {"kind": "background_task", "id": "b9", "label": "build"}
    assert bh.pending_for_chat(CHAT) == []
    assert bh.check(path) is True and not path.exists() and _notices() == []
    with pytest.raises(LookupError):
        wake_release.release(CHAT, task="b9")


def test_a_task_released_during_its_turn_is_not_handed_off(monkeypatch):
    import psutil

    me = {"pid": os.getpid(), "create_time": psutil.Process().create_time()}
    _live(monkeypatch, me)
    wake_release.release(CHAT, pid=me["pid"])
    monkeypatch.setattr(bh, "_spawn_watcher", lambda path, sid: pytest.fail("watched a released task"))
    assert bh.start(CHAT, [{"task_id": "b1", "label": "dev server", "output_file": "", "procs": [me]}],
                    waited_sec=0) is None


@pytest.mark.skipif(os.name == "nt", reason="POSIX process environment")
def test_ending_a_process_cancels_the_wake_for_its_end(monkeypatch):
    import psutil

    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"],
                             env={**os.environ, processes.CHAT_ENV: str(CHAT)})
    try:
        created = psutil.Process(child.pid).create_time()
        watch = jw.register_unit_watch(pid=child.pid, chat_session_id=CHAT)
        path = _handoff([{"pid": child.pid, "create_time": created}])
        processes.end_process(child.pid, created)
        child.wait(5)
        monkeypatch.setattr(jw, "pid_alive", lambda pid: False)
        done = jw.poll_unit_watches()
        assert done and done[0]["id"] == watch["id"] and done[0]["resume"] == "cancelled"
        assert bh.check(path) is True
        assert _notices() == [], "ended on purpose: nothing to tell the chat"
    finally:
        if child.poll() is None:
            child.kill()
