"""Agent-owned process attribution: run markers, detached roots, guarded End."""

import os
import random
import subprocess
import sys
import time

import psutil
import pytest

from tests.process_tree import kill_tree, settled_children

from api.jobs import processes as P


def rec(pid, ppid, chat, t=100.0, **kw):
    return {"pid": pid, "ppid": ppid, "chat_session_id": chat, "create_time": t, "name": f"p{pid}", **kw}


def test_same_chat_nests_and_host_launched_root_is_attached():
    forest = P.build_forest([
        rec(10, 5, "1821", 100), rec(11, 10, "1821", 101), rec(12, 11, "1821", 102),
    ], host_pids={5})
    e = forest["1821"]
    assert e["process_count"] == 3 and e["detached_count"] == 0
    [root] = e["roots"]
    assert root["pid"] == 10 and not root["detached"]
    assert root["children"][0]["pid"] == 11 and root["children"][0]["children"][0]["pid"] == 12


def test_chat_processes_lists_one_chats_rows_parent_first():
    forest = P.build_forest([
        rec(10, 5, "1821", 100, cmdline="claude -p"), rec(11, 10, "1821", 101), rec(20, 1, "1821", 90),
        rec(30, 5, "7", 100),
    ], host_pids={5})
    rows = P.chat_processes("CH-001821-4", tree=forest, now=160.0)
    assert [(r["pid"], r["depth"], r["detached"]) for r in rows] == [(20, 0, True), (10, 0, False), (11, 1, False)]
    assert rows[1]["command"] == "claude -p" and rows[2]["command"] == "p11"
    assert rows[1]["age_sec"] == 60.0 and rows[1]["create_time"] == 100.0
    assert P.chat_processes("CH-009999", tree=forest) == []


def test_reparented_root_is_detached_but_keeps_its_owner():
    # nohup'd build: parent is systemd --user (not a Cuttle host) — still CH-1821's.
    forest = P.build_forest([rec(10, 5, "1821", 100), rec(20, 2563, "1821", 105), rec(21, 20, "1821", 106)],
                            host_pids={5})
    roots = {n["pid"]: n for n in forest["1821"]["roots"]}
    assert set(roots) == {10, 20}
    assert roots[20]["detached"] and not roots[10]["detached"]
    assert forest["1821"]["detached_count"] == 1
    assert roots[20]["children"][0]["pid"] == 21


def test_sub_agent_chat_records_the_chat_that_started_it():
    # Parent chat's CLI ran `python -m api.subagents spawn`, which launched the child's CLI.
    forest = P.build_forest([rec(10, 5, "1", 100), rec(11, 10, "1", 101), rec(30, 11, "2", 102)],
                            host_pids={5})
    child_root = forest["2"]["roots"][0]
    assert child_root["parent_chat"] == "1" and not child_root["detached"]
    assert forest["2"]["spawned_by"] == {"1": 11}
    assert forest["1"]["process_count"] == 2  # each chat lists only its own processes


def test_reused_parent_pid_is_not_an_ancestor():
    # pid 10 was reused by a process younger than the child: the child is detached.
    forest = P.build_forest([rec(10, 5, "1", 500), rec(11, 10, "1", 100)], host_pids={5})
    assert {n["pid"] for n in forest["1"]["roots"]} == {10, 11}
    assert next(n for n in forest["1"]["roots"] if n["pid"] == 11)["detached"]


def test_chat_ids_normalize_and_junk_is_ignored():
    forest = P.build_forest([rec(10, 1, "db_session_7"), rec(11, 1, "CH-000007"), rec(1, 0, "7"),
                             {"pid": "x"}, rec(12, 1, "")])
    assert set(forest) == {"7"} and forest["7"]["process_count"] == 2


def test_managed_cmdline_only_matches_the_real_host_scripts():
    assert P._managed_cmdline("/x/.venv/bin/python3 /x/src/api/web_chat_api.py")
    assert P._managed_cmdline("python.exe src\\scripts\\cuttle_daemon.py")
    assert not P._managed_cmdline("vim src/api/web_chat_api.py")
    assert not P._managed_cmdline("grep -rn cuttle_daemon.py .")


def test_a_harness_workers_children_are_not_detached(monkeypatch):
    worker = ("/home/u/.local/share/cursor-agent/versions/1/node "
              "/home/u/.local/share/cursor-agent/versions/1/index.js worker-server")
    assert P._harness_worker_cmdline(worker)
    assert not P._harness_worker_cmdline("npm exec typescript-language-server --stdio")
    assert not P._harness_worker_cmdline("vim /home/u/.local/share/cursor-agent/notes worker-server.md")

    class Proc:
        def __init__(self, pid):
            assert pid == 50

        def cmdline(self):
            return worker.split()

    monkeypatch.setattr(psutil, "Process", Proc)
    monkeypatch.setattr(P, "scan", lambda max_age=0: [rec(60, 50, "7", cmdline="npm exec typescript-language-server")])
    assert P.forest()["7"]["roots"][0]["detached"] is False


@pytest.fixture
def marked_child():
    """A real child process carrying a Cuttle run marker, with a grandchild."""
    chat = str(random.randint(10**8, 10**9))  # unique per test: no cross-run strays
    env = {**os.environ, "CUTTLE_CHAT_SESSION_ID": chat, "CUTTLE_AGENT_RUN_ID": "run1", "CUTTLE_AGENT_ID": "claude"}
    code = "import subprocess,sys,time; subprocess.Popen([sys.executable,'-c','import time; time.sleep(60)']); time.sleep(60)"
    proc = subprocess.Popen([sys.executable, "-c", code], env=env)
    proc.chat = chat
    # The whole tree must be up before a scan: with a venv launcher on Windows
    # the grandchild is a launcher + interpreter pair that starts late.
    settled_children(proc.pid, want=1)
    yield proc
    if proc.poll() is None:
        kill_tree(proc.pid)
    proc.wait(timeout=5)


def test_scan_attributes_marked_processes(marked_child):
    found = [r for r in P.scan(max_age=0) if r["chat_session_id"] == marked_child.chat]
    assert {r["pid"] for r in found} >= {marked_child.pid}
    root = next(r for r in found if r["pid"] == marked_child.pid)
    assert root["run_id"] == "run1" and root["agent_id"] == "claude"
    # Every descendant inherited the marker (the grandchild; on Windows a venv
    # python.exe is a launcher, so each spawn is a launcher + interpreter pair).
    descendants = {c.pid for c in psutil.Process(marked_child.pid).children(recursive=True)}
    assert descendants and descendants <= {r["pid"] for r in found}
    assert len(found) == 1 + len(descendants)


def test_shadow_instance_neither_sees_nor_ends_host_processes(marked_child, monkeypatch, tmp_path):
    """A shadow dev child is sandboxed: reading other processes' environments
    trips its file guard, and the live install's work is not its to end."""
    monkeypatch.setenv("CUTTLE_SHADOW_DATA", str(tmp_path))
    assert P.scan(max_age=0) == []
    ctime = psutil.Process(marked_child.pid).create_time()
    with pytest.raises(PermissionError, match="shadow"):
        P.end_process(marked_child.pid, ctime)
    assert marked_child.poll() is None
    monkeypatch.delenv("CUTTLE_SHADOW_DATA")
    assert any(r["pid"] == marked_child.pid for r in P.scan(max_age=0))


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="liveness probe shim reads /proc")
def test_end_process_requires_identity_then_ends_the_tree(marked_child, monkeypatch):
    # psutil.wait_procs probes reaped grandchildren with kill(pid, 0); the
    # suite's kill guard (conftest) refuses non-descendants, even for probes.
    guarded = os.kill

    def probe_or_guard(pid, sig):
        if sig == 0:
            if not os.path.exists(f"/proc/{int(pid)}"):
                raise ProcessLookupError(pid)
            return None
        return guarded(pid, sig)

    monkeypatch.setattr(os, "kill", probe_or_guard)
    with pytest.raises(LookupError):
        P.end_process(marked_child.pid, None)
    with pytest.raises(LookupError):
        P.end_process(marked_child.pid, psutil.Process(marked_child.pid).create_time() + 5)
    grandchild = psutil.Process(marked_child.pid).children()[0].pid
    out = P.end_process(marked_child.pid, psutil.Process(marked_child.pid).create_time(), grace=3)
    assert out["chat_session_id"] == marked_child.chat and out["ended"] == 2
    marked_child.wait(timeout=5)
    try:
        assert psutil.Process(grandchild).status() == psutil.STATUS_ZOMBIE
    except psutil.NoSuchProcess:
        pass


def test_end_process_refuses_unmarked_and_protected_processes():
    proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"],
                            env={k: v for k, v in os.environ.items() if k != "CUTTLE_CHAT_SESSION_ID"})
    try:
        with pytest.raises(PermissionError):
            P.end_process(proc.pid, psutil.Process(proc.pid).create_time())
        assert proc.poll() is None
    finally:
        proc.kill()
        proc.wait(timeout=5)
    me = psutil.Process(os.getpid())
    with pytest.raises(PermissionError):
        P.end_process(me.pid, me.create_time())
    with pytest.raises(LookupError):
        P.end_process(1 if os.name != "nt" else 0, 0)


def test_systemd_unit_is_the_service_a_process_runs_in(tmp_path):
    from api.jobs.processes import systemd_unit

    def cgroup(pid, text):
        (tmp_path / str(pid)).mkdir()
        (tmp_path / str(pid) / "cgroup").write_text(text, encoding="utf-8")

    cgroup(10, "0::/user.slice/user-1000.slice/user@1000.service/app.slice/win-backup-more.service\n")
    cgroup(11, "0::/user.slice/user-1000.slice/user@1000.service/app.slice/app-gnome-ghostty-123.scope\n")
    cgroup(12, "0::/user.slice/user-1000.slice/user@1000.service/init.scope\n")
    cgroup(13, "12:pids:/\n1:name=systemd:/user.slice/user-1000.slice/user@1000.service/app.slice/build.service\n")
    assert systemd_unit(10, proc_root=str(tmp_path)) == "win-backup-more.service"
    assert systemd_unit(11, proc_root=str(tmp_path)) == ""
    assert systemd_unit(12, proc_root=str(tmp_path)) == ""
    assert systemd_unit(13, proc_root=str(tmp_path)) == "build.service"
    assert systemd_unit(99, proc_root=str(tmp_path)) == ""
