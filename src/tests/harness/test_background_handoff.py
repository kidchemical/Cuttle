"""Background work a turn stopped waiting on (``api.agent_harness.background_handoff``).

The wait cap must not kill still-running work (``kill_process_tree`` ``keep``)
and the chat must hear when it ends (a Cuttle ``notice`` turn on the
``api.chat_ops`` outbox). The end-to-end path through the Claude CLI tool is in
``test_claude_background_detach.py``.
"""

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from api.agent_harness import background_handoff as bh  # noqa: E402
from api.chat_ops import store  # noqa: E402

posix_only = pytest.mark.skipif(os.name == "nt", reason="uses /proc and POSIX sessions")


def _dead_proc():
    p = subprocess.Popen([sys.executable, "-c", "pass"])
    p.wait()
    return {"pid": p.pid, "create_time": time.time() - 5}


def _self_proc():
    import psutil

    return {"pid": os.getpid(), "create_time": psutil.Process().create_time()}


def _record(tmp_path, procs, *, created_ts=None, output="", sid=7101):
    path = tmp_path / "rec.json"
    path.write_text(json.dumps({
        "id": "claude-7101-abc", "chat_session_id": sid, "agent": "claude", "waited_sec": 3000,
        "created_ts": created_ts or time.time(),
        "tasks": [{"task_id": "b9", "label": "render", "output_file": output, "procs": procs,
                   "handback": "", "notified": False}],
    }), encoding="utf-8")
    return path


def _notices(sid):
    return [o for o in store.listing(sid) if o["kind"] == "notice"]


def test_output_paths_read_the_run_in_background_tool_result():
    line = json.dumps({"type": "user", "message": {"content": [{"type": "tool_result", "content":
        "Command running in background with ID: b0bxi2w00. Output is being written to: "
        "/tmp/claude-1000/-mnt-x/ed8b/tasks/b0bxi2w00.output. You will be notified when it completes."}]}})
    assert bh.output_paths(line.encode()) == {"b0bxi2w00": "/tmp/claude-1000/-mnt-x/ed8b/tasks/b0bxi2w00.output"}
    assert bh.output_paths(b'{"type": "assistant"}') == {}


def test_tasks_continue_line_skips_project_lists_of_other_chats(monkeypatch):
    from api.gizmos import tasks as gizmo_tasks
    import api.auth_db as auth_db

    class _DB:
        def get_chat_session_by_id(self, sid):
            return {"user_id": 1}

    monkeypatch.setattr(auth_db, "get_auth_db", lambda: _DB())
    item = [{"text": "Unrelated reminder", "done": False}]
    lists = [{"title": "Project reminders", "scope": "project", "session_id": None, "linked_sessions": [],
              "payload": {"items": item}}]
    monkeypatch.setattr(gizmo_tasks, "list_tasks", lambda **kw: list(lists))
    assert bh.tasks_continue_line(7120) == ""
    lists.append({"title": "Mine", "scope": "session", "session_id": 7120, "linked_sessions": [],
                  "payload": {"items": [{"text": "Own step", "done": False}]}})
    assert "**Own step**" in bh.tasks_continue_line(7120)
    lists[0]["linked_sessions"] = [7120]
    assert "**Unrelated reminder**" in bh.tasks_continue_line(7120)


def test_finished_task_posts_one_notice_with_its_output_tail(tmp_path):
    out = tmp_path / "b9.output"
    out.write_text("frame 1\nframe 2\n\x1b[32mall done\x1b[0m\n", encoding="utf-8")
    path = _record(tmp_path, [_dead_proc()], output=str(out), sid=7101)
    assert bh.check(path) is True and not path.exists()
    ops = _notices(7101)
    assert len(ops) == 1 and ops[0]["actor"] == ops[0]["target"] == 7101
    assert ops[0]["payload"]["label"] == "Background work finished"
    text = ops[0]["payload"]["text"]
    assert "stopped waiting on it after 50 min" in text and "`render` (task b9)" in text
    assert "all done" in text and "\x1b[" not in text and str(out) in text


def test_enrich_notice_appends_next_open_tasks_item(monkeypatch):
    monkeypatch.setattr(bh, "tasks_continue_line", lambda sid: (
        'Supervision: "Voice" still has open items. Continue with the next one: **Install**.'
        if int(sid) == 7109 else ""))
    base = "Background work finished.\nContinue the task with this result."
    out = bh.enrich_notice(7109, base)
    assert "Continue with the next one: **Install**" in out
    assert out.startswith("Background work finished")
    assert bh.enrich_notice(7110, base) == base


def test_finished_notice_includes_tasks_continue_when_present(tmp_path, monkeypatch):
    monkeypatch.setattr(bh, "tasks_continue_line", lambda sid: (
        'Supervision: "Voice" still has open items. Continue with the next one: **Install**.'))
    out = tmp_path / "b9.output"
    out.write_text("ok\n", encoding="utf-8")
    path = _record(tmp_path, [_dead_proc()], output=str(out), sid=7111)
    assert bh.check(path) is True
    text = _notices(7111)[0]["payload"]["text"]
    assert "Continue with the next one: **Install**" in text


def test_running_task_is_not_reported_until_it_ends(tmp_path):
    path = _record(tmp_path, [_self_proc()], sid=7102)
    assert bh.check(path) is False and path.exists()
    assert _notices(7102) == []


def test_watch_gives_up_after_the_cap_and_says_it_still_runs(tmp_path):
    path = _record(tmp_path, [_self_proc()], created_ts=time.time() - bh.MAX_WATCH_SEC - 60, sid=7103)
    assert bh.check(path) is True and not path.exists()
    (op,) = _notices(7103)
    assert "stopped watching" in op["payload"]["text"] and "still running" in op["payload"]["text"]


def test_start_skips_subagent_runs_and_finished_work(tmp_path, monkeypatch):
    launched = []
    monkeypatch.setattr(bh, "_spawn_watcher", lambda path, sid: launched.append((path, sid)))
    sub = {"task_id": "s1", "label": "spawn", "procs": [_self_proc()], "handback": "subagents"}
    done = {"task_id": "d1", "label": "done", "procs": [_dead_proc()], "handback": ""}
    assert bh.start("7104", [sub, done], waited_sec=3000) is None
    assert launched == []
    live = {"task_id": "l1", "label": "live", "output_file": "", "procs": [_self_proc()], "handback": ""}
    path = bh.start("CH-007104", [sub, live], waited_sec=3000)
    assert launched == [(path, 7104)]
    rec = json.loads(path.read_text(encoding="utf-8"))
    assert [t["task_id"] for t in rec["tasks"]] == ["l1"] and rec["chat_session_id"] == 7104
    path.unlink()


@posix_only
def test_collect_finds_the_process_writing_the_task_file_and_flags_subagents(tmp_path):
    out = tmp_path / "t.output"
    script = (
        "import subprocess, sys, time\n"
        f"fh = open({str(out)!r}, 'w')\n"
        "c = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)', 'api.subagents', 'spawn', '--wait'],"
        " stdout=fh, stderr=fh)\n"
        "print(c.pid, flush=True)\n"
        "time.sleep(30)\n"
    )
    parent = subprocess.Popen([sys.executable, "-c", script], stdout=subprocess.PIPE, text=True, encoding="utf-8")
    try:
        child_pid = int(parent.stdout.readline())
        (entry,) = bh.collect(parent.pid, [{"task_id": "t", "description": "x"}], {"t": str(out)}, None,
                              lambda t: t["description"])
        assert [p["pid"] for p in entry["procs"]] == [child_pid]
        assert entry["handback"] == "subagents" and bh.running(entry)
    finally:
        from api.chat_run_registry import kill_process_tree

        kill_process_tree(parent)


def _alive(pid):
    """``/proc`` probe: signalling a reparented pid trips the test kill guard."""
    try:
        return Path(f"/proc/{pid}/stat").read_text(encoding="utf-8").split(")")[-1].split()[0] not in ("Z", "X")
    except OSError:
        return False


def _until_gone(pid, timeout):
    deadline = time.time() + timeout
    while _alive(pid):
        if time.time() > deadline:
            return False
        time.sleep(0.05)
    return True


@posix_only
def test_kill_process_tree_spares_kept_pids():
    """The wait-cap reap kills the CLI but not the work handed off to outlive it.

    The root ignores SIGTERM (as a CLI busy shutting down does), so the sweep
    runs while the children are still its descendants and must skip ``keep``.
    """
    from api.chat_run_registry import kill_process_tree

    script = (
        "import signal, subprocess, sys, time\n"
        "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
        "c = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(20)'])\n"
        "d = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
        "print(c.pid, d.pid, flush=True)\n"
        "time.sleep(60)\n"
    )
    parent = subprocess.Popen([sys.executable, "-c", script], stdout=subprocess.PIPE, text=True, encoding="utf-8")
    kept, other = (int(x) for x in parent.stdout.readline().split())
    kill_process_tree(parent, keep=[kept])
    assert parent.poll() is not None
    assert _until_gone(other, 5), "unkept descendants are still swept"
    assert _alive(kept), "the kept pid must survive the tree kill"
    # The kept child then finishes on its own (it is no longer ours to signal).


@posix_only
def test_kill_process_tree_spares_kept_pids_of_a_root_that_cleans_up_on_sigterm():
    """Claude Code stops its background shells when it gets SIGTERM (their
    output ends "[killed]"; verified on 2.1.302), so hand-off spared nothing.
    A root with spared work gets no chance to run that shutdown."""
    from api.chat_run_registry import kill_process_tree

    script = (
        "import os, signal, subprocess, sys, time\n"
        "c = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(8)'], start_new_session=True)\n"
        "def bye(*_):\n"
        "    os.kill(c.pid, signal.SIGKILL); sys.exit(0)\n"
        "signal.signal(signal.SIGTERM, bye)\n"
        "print(c.pid, flush=True)\n"
        "time.sleep(60)\n"
    )
    parent = subprocess.Popen([sys.executable, "-c", script], stdout=subprocess.PIPE, text=True, encoding="utf-8")
    kept = int(parent.stdout.readline())
    kill_process_tree(parent, keep=[kept])
    assert parent.poll() is not None
    time.sleep(0.3)
    assert _alive(kept), "the root must not get to take the kept work down with it"


def _as_host(body):
    """Run ``body`` in a separate Python, as Flask would: the test kill guard
    (rightly) refuses pids that reparented away from pytest, and pytest is not
    the subreaper the orphans go to."""
    src = str(Path(__file__).resolve().parents[2])
    out = subprocess.run([sys.executable, "-c", "import sys; sys.path.insert(0, %r)\n" % src + body],
                         capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert out.returncode == 0, out.stderr
    return out.stdout.split()


_ORPHANING_ROOT = (
    "import os, signal, subprocess, sys, time\n"
    "sh = subprocess.Popen(['bash', '-c', 'set -m; sleep 40 | cat & echo $! $(jobs -p); wait'],\n"
    "                      start_new_session=True, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)\n"
    "print(sh.stdout.readline().strip(), flush=True)\n"
    "def bye(*_):\n"
    "    os.killpg(sh.pid, signal.SIGKILL); sys.exit(0)\n"
    "signal.signal(signal.SIGTERM, bye)\n"
    "time.sleep(60)\n"
)


@posix_only
def test_kill_process_tree_ends_children_its_root_orphans_on_sigterm():
    """Claude Code stops a tool shell on SIGTERM but not a pipeline that shell
    put in its own process group; it reparents mid-kill and must still go."""
    pids = _as_host(
        "import subprocess\n"
        "from api.chat_run_registry import kill_process_tree\n"
        "p = subprocess.Popen([sys.executable, '-c', %r], stdout=subprocess.PIPE, text=True)\n"
        "pids = p.stdout.readline().split()\n"
        "kill_process_tree(p)\n"
        "assert p.poll() is not None\n"
        "print(*pids)\n" % _ORPHANING_ROOT)
    assert len(pids) == 2
    assert all(_until_gone(int(p), 5) for p in pids), "the reparented pipeline is still running"


@posix_only
def test_sweep_snapshot_ends_what_an_exited_root_left_and_spares_kept_work():
    root = (
        "import subprocess, sys\n"
        "quiet = dict(start_new_session=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)\n"
        "a = subprocess.Popen(['sleep', '30'], **quiet)\n"
        "b = subprocess.Popen(['sleep', '30'], **quiet)\n"
        "print(a.pid, b.pid, flush=True)\n"
        "sys.stdin.read()\n"
    )
    kept, other, swept, again = _as_host(
        "import os, subprocess\n"
        "from api.chat_run_registry import descendant_snapshot, same_process, sweep_snapshot\n"
        "p = subprocess.Popen([sys.executable, '-c', %r], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)\n"
        "kept, other = (int(x) for x in p.stdout.readline().split())\n"
        "born = descendant_snapshot(p.pid, keep=[kept])\n"
        "assert other in born and kept not in born\n"
        "p.stdin.close(); p.wait(timeout=5)\n"
        "assert same_process(other, born[other]), 'orphaned, as an exiting CLI leaves it'\n"
        "swept = sweep_snapshot({**born, 999999: 1.0}, keep=[kept])\n"
        "again = sweep_snapshot({kept: born[other] - 100})\n"
        "print(kept, other, swept == [other], again == [])\n" % root)
    assert swept == "True", "the orphan is ended, the unknown pid ignored"
    assert again == "True", "a pid whose create time does not match is left alone"
    assert _until_gone(int(other), 5)
    assert _alive(int(kept)), "kept work survives the sweep"
    subprocess.run(["kill", kept])


def test_notice_turn_renders_as_cuttle_with_its_label():
    from api.chat_metadata import chat_op_metadata

    op = bh.post_notice(7105, "Background work from an earlier turn finished.", "Background work finished")
    meta = chat_op_metadata({"chat_op_id": op["id"]}, session_id="db_session_7105")
    assert meta["speaker"] == "Cuttle" and meta["parent_label"] == "Background work finished"
    assert chat_op_metadata({"chat_op_id": op["id"]}, session_id="9999") == {"chat_op_id": op["id"]}
