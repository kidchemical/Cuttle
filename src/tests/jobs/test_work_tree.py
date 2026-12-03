"""Live work tree: owners, nesting, chat background summary, routes."""

import pytest
from flask import Flask

from api.jobs import processes, work_tree
from api.jobs.routes import jobs_bp


def node(pid, chat, *, detached=False, parent_chat=None, children=(), t=1000.0):
    return {"pid": pid, "ppid": 1, "name": f"p{pid}", "status": "sleeping", "create_time": t, "cmdline": "x",
            "rss": 1, "cpu_sec": 0, "run_id": "r", "agent_id": "claude", "model": "", "chat_session_id": chat,
            "detached": detached, "parent_chat": parent_chat, "children": list(children)}


@pytest.fixture
def sources(monkeypatch):
    """Every source of the tree, replaced; tests fill in what they need."""
    state = {"forest": {}, "waits": [], "watches": {}, "units": {}, "schedules": {}, "runs": [], "meta": {},
             "parents": {}, "mesh": []}
    monkeypatch.setattr(processes, "forest", lambda max_age=None: state["forest"])
    monkeypatch.setattr(work_tree, "_waits", lambda: state["waits"])
    monkeypatch.setattr(work_tree, "_watches", lambda skip: {c: [w for w in rows if w["job_id"] not in skip]
                                                             for c, rows in state["watches"].items()})
    monkeypatch.setattr(work_tree, "_unit_watches", lambda: state["units"])
    monkeypatch.setattr(work_tree, "_schedules", lambda jobs=None: state["schedules"])
    state["chat_ops"] = []
    monkeypatch.setattr(work_tree, "_chat_op_jobs", lambda: state["chat_ops"])
    monkeypatch.setattr(work_tree, "_active_runs", lambda: state["runs"])
    monkeypatch.setattr(work_tree, "_chat_meta", lambda chats: state["meta"])
    monkeypatch.setattr(work_tree, "_subagent_parents", lambda chats: state["parents"])
    monkeypatch.setattr(work_tree, "_mesh_active", lambda: state["mesh"])
    # Parent chats with working sub-agent children (own DB query, not the index).
    state["busy_parents"] = set()
    monkeypatch.setattr(work_tree, "_subagent_busy_parents", lambda: set(state["busy_parents"]))
    monkeypatch.setattr(work_tree, "_feed_enabled", lambda: True)
    work_tree.invalidate()
    yield state
    work_tree.invalidate()


def test_detached_wait_and_processes_make_one_owner(sources):
    # The CH-001821 shape: turn finished, Claude CLI waiting, a nohup'd gate running.
    sources["forest"] = {"1821": {"roots": [node(17376, "1821", children=[node(2, "1821")]),
                                            node(214882, "1821", detached=True)],
                                  "process_count": 3, "detached_count": 1, "spawned_by": {}}}
    sources["waits"] = [{"job_id": "claude-bg-1821-x", "label": "Waiting on: fg12", "started_at": "2026-11-01T01:53:20",
                         "started_ts": 1793523200.0, "pid": 17376, "chat_session_id": "1821", "agent": "claude"}]
    sources["meta"] = {"1821": {"title": "Multiplayer orchestrator", "project": "/p"}}
    tree = work_tree.work_tree()
    [owner] = tree["owners"]
    assert owner["handle"] == "CH-001821" and owner["state"] == "waiting"
    assert owner["label"] == "Waiting on: fg12" and owner["title"] == "Multiplayer orchestrator"
    assert owner["process_count"] == 3 and owner["detached_count"] == 1
    assert [p["pid"] for p in owner["processes"]] == [17376, 214882]
    assert owner["processes"][1]["detached"] is True
    assert tree["totals"] == {"chats": 1, "processes": 3, "detached": 1}

    bg = work_tree.background_summary("db_session_1821")
    assert bg["label"] == "Waiting on: fg12" and bg["process_count"] == 3 and bg["detached_count"] == 1
    assert bg["working"] is True and bg["feed"] is True and bg["waits"][0]["job_id"] == "claude-bg-1821-x"
    assert bg["waits"][0]["started_at"] == 1793523200.0  # epoch wins over the naive local ISO string
    assert work_tree.background_summary(42) is None


def test_children_nest_under_parents_and_cycles_stay_visible(sources):
    sources["forest"] = {
        "1": {"roots": [node(10, "1")], "process_count": 1, "detached_count": 0, "spawned_by": {}},
        "2": {"roots": [node(30, "2", parent_chat="1")], "process_count": 1, "detached_count": 0, "spawned_by": {"1": 11}},
        "8": {"roots": [node(80, "8")], "process_count": 1, "detached_count": 0, "spawned_by": {}},
        "9": {"roots": [node(90, "9")], "process_count": 1, "detached_count": 0, "spawned_by": {}},
    }
    sources["runs"] = [{"query_id": "q3", "agent_id": "codex", "chat_session_id": "3", "started_at": 5}]
    sources["parents"] = {"3": "1", "8": "9", "9": "8"}  # 3: Flask-thread sub-agent; 8<->9: corrupt links
    tree = work_tree.work_tree()
    top = {o["chat_session_id"]: o for o in tree["owners"]}
    assert "2" not in top and "3" not in top
    kids = {c["chat_session_id"]: c for c in top["1"]["children"]}
    assert set(kids) == {"2", "3"} and kids["3"]["state"] == "running"
    assert kids["2"]["parent"] == {"chat_session_id": "1", "handle": "CH-000001", "via_pid": 11}
    assert {"8", "9"} <= set(top)  # a parent cycle never hides both chats


def test_schedules_alone_do_not_light_the_activity_dot(sources):
    sources["schedules"] = {"1822": [{"id": "op1", "label": "Supervise CH-001821", "detail": "every 15m",
                                      "status": "running", "target": "CH-001821", "cancellable": True}]}
    sources["forest"] = {"5": {"roots": [node(50, "5")], "process_count": 1, "detached_count": 0, "spawned_by": {}}}
    [sup, procs] = sorted(work_tree.work_tree()["owners"], key=lambda o: o["chat_session_id"])
    assert sup["state"] == "scheduled" and sup["label"] == "Supervise CH-001821 · every 15m"
    assert work_tree.background_session_ids() == {"5"}
    bg = work_tree.background_summary(1822)
    assert bg["working"] is False and bg["schedules"][0]["label"] == "Supervise CH-001821"
    assert bg["schedules"][0]["target"] == "CH-001821"  # the card links to the supervised chat
    rows = [{"id": 5, "generating": False}, {"id": 1822}, {"id": 7}, {"id": 5, "generating": True}]
    work_tree.mark_background(rows)
    assert [r["background"] for r in rows] == [True, False, False, False]


def test_a_unit_watch_shows_as_running_detached_work(sources):
    """CH-001821's laptop build: a watch-unit record is visible in the chat's background state."""
    sources["units"] = {"1821": [{"job_id": "unit-ch1821-rig-build-ab12cd", "kind": "unit",
                                  "label": "Running: ch1821-rig-build", "unit": "ch1821-rig-build", "pid": 0,
                                  "sub_state": "running", "percent": None, "started_at": 1793523200.0}]}
    # Its card also bound the job id to the chat: shown once.
    sources["watches"] = {"1821": [{"job_id": "unit-ch1821-rig-build-ab12cd", "label": "dup", "percent": 0}]}
    bg = work_tree.background_summary(1821)
    assert bg["working"] is True and bg["label"] == "Running: ch1821-rig-build"
    assert bg["watches"] == [{"job_id": "unit-ch1821-rig-build-ab12cd", "label": "Running: ch1821-rig-build",
                              "percent": None, "started_at": 1793523200.0, "kind": "unit",
                              "unit": "ch1821-rig-build", "sub_state": "running"}]
    assert work_tree.background_session_ids() == {"1821"}
    [owner] = work_tree.work_tree()["owners"]
    assert owner["state"] == "watch" and owner["label"] == "Running: ch1821-rig-build"


def test_unit_watch_source_reads_records_and_clears_when_they_go(monkeypatch, tmp_path):
    from api import job_watch as jw

    monkeypatch.setenv("CUTTLE_HOME", str(tmp_path / "home"))
    (tmp_path / "home" / "output").mkdir(parents=True)
    calls = []

    def state(unit):
        calls.append(unit)
        return {"queried": True, "running": True, "active_state": "active", "sub_state": "running", "pid": 9}

    monkeypatch.setattr(jw, "unit_state", state)
    monkeypatch.setattr(work_tree, "_unit_state_cache", {})
    info = jw.register_unit_watch(unit="ch1821-rig-build", chat_session_id="CH-001821")
    [row] = work_tree._unit_watches()["1821"]
    assert row["label"] == "Running: ch1821-rig-build" and row["unit"] == "ch1821-rig-build"
    assert row["sub_state"] == "running" and row["kind"] == "unit" and row["job_id"] == info["id"]
    assert row["started_at"] == pytest.approx(jw.time.time(), abs=60)
    calls.clear()
    work_tree._unit_watches()
    assert calls == []  # SubState cached between index builds
    jw.Path(info["record"]).unlink()  # the watch fired or was removed
    assert work_tree._unit_watches() == {}


def test_a_failing_source_degrades_to_nothing(sources, monkeypatch):
    monkeypatch.setattr(processes, "forest", lambda max_age=None: (_ for _ in ()).throw(OSError("no /proc")))
    work_tree.invalidate()
    assert work_tree.background_session_ids() == set()
    assert work_tree.background_summary(1) is None


def test_live_status_extras_carries_background(sources):
    from api.chat_live_extras import live_status_extras

    sources["waits"] = [{"job_id": "j", "label": "Waiting on: build", "chat_session_id": "7"}]
    extras = live_status_extras("7")
    assert set(extras) == {"subagents", "background", "orchestration", "thinking", "steers"}
    assert extras["background"]["label"] == "Waiting on: build"
    assert live_status_extras("8")["background"] is None


def test_supervised_chat_summary_names_its_watchers(sources):
    """An idle supervised chat with no work of its own still gets a summary: its
    supervisor's next check is what will wake it (paused: nothing will)."""
    def op(oid, actor, target, status, next_at):
        return {"id": oid, "status": status, "target": f"CH-{target:06d}", "origin": {"chat_session_id": str(actor)},
                "meta": {"op_kind": "supervise", "every": 1800, "next_at": next_at}}

    sources["chat_ops"] = [op("a", 2404, 2353, "running", 5000.0), op("b", 2404, 2360, "paused", None),
                           {"id": "c", "status": "queued", "target": "CH-002353", "origin": {"chat_session_id": "9"},
                            "meta": {"op_kind": "send"}},
                           op("d", 2404, 2361, "cancelled", None)]
    bg = work_tree.background_summary("2353")
    assert bg["working"] is False
    assert bg["watchers"] == [{"id": "a", "status": "running", "supervisor": "CH-002404", "every": 1800, "next_at": 5000.0}]
    assert work_tree.background_summary("2360")["watchers"][0]["status"] == "paused"
    assert work_tree.background_summary("2361") is None
    # Being watched is not background work: no chat-list badge.
    assert "2353" not in work_tree.background_session_ids()
    # Running now lists the live supervisor and its target, not the paused pair's target.
    listed = {o["chat_session_id"] for o in work_tree.work_tree()["owners"]}
    assert listed == {"2353"}


def test_paused_schedules_are_not_running_work(sources):
    """A supervisor whose schedules are all paused, and the chats they watch, are not in Running now."""
    def op(oid, actor, target, status):
        return {"id": oid, "status": status, "target": f"CH-{target:06d}", "origin": {"chat_session_id": str(actor)},
                "meta": {"op_kind": "supervise", "every": 1800}}

    sources["chat_ops"] = [op("a", 1705, 1699, "paused"), op("b", 2740, 2750, "running")]
    sources["schedules"] = {"1705": [{"id": "a", "status": "paused", "kind": "supervise", "target": "CH-001699"}],
                            "2740": [{"id": "b", "status": "running", "kind": "supervise", "target": "CH-002750"}]}
    tree = work_tree.work_tree()
    assert {o["chat_session_id"] for o in tree["owners"]} == {"2740", "2750"}
    assert tree["totals"]["chats"] == 2


@pytest.fixture
def client(owner_session):
    app = Flask(__name__)
    app.config["TESTING"] = True
    app.register_blueprint(jobs_bp)
    return owner_session.sign_in(app.test_client())


def test_routes_are_owner_only():
    app = Flask(__name__)
    app.config["TESTING"] = True
    app.register_blueprint(jobs_bp)
    anon = app.test_client()
    assert anon.get("/api/jobs/work-tree").status_code == 401
    assert anon.post("/api/jobs/processes/123/end", json={"create_time": 1}).status_code == 401
    assert anon.post("/api/jobs/chats/1/end-processes").status_code == 401


def test_work_tree_and_end_routes(client, sources, monkeypatch):
    sources["forest"] = {"4": {"roots": [node(40, "4")], "process_count": 1, "detached_count": 0, "spawned_by": {}}}
    body = client.get("/api/jobs/work-tree").get_json()
    assert body["schema_version"] == 1 and body["owners"][0]["handle"] == "CH-000004"

    calls = []

    def fake_end(pid, create_time):
        calls.append((pid, create_time))
        if pid == 1:
            raise PermissionError("process 1 is protected")
        if pid == 2:
            raise LookupError("process 2 is no longer running")
        return {"pid": pid, "name": "sleep", "chat_session_id": "4", "ended": 1, "still_running": []}

    monkeypatch.setattr(processes, "end_process", fake_end)
    ok = client.post("/api/jobs/processes/40/end", json={"create_time": 1000.0})
    assert ok.status_code == 200 and ok.get_json()["ended"] == 1 and calls[-1] == (40, 1000.0)
    assert client.post("/api/jobs/processes/1/end", json={"create_time": 1}).status_code == 403
    assert client.post("/api/jobs/processes/2/end", json={"create_time": 1}).status_code == 404

    monkeypatch.setattr(processes, "end_chat_processes", lambda chat: {"chat_session_id": chat, "ended": [], "errors": []})
    res = client.post("/api/jobs/chats/4/end-processes")
    assert res.status_code == 200 and res.get_json()["chat_session_id"] == "4"


def test_a_running_subagent_child_lights_its_parent_chat(sources):
    """CH-002112's report: a chat whose only live work is a sub-agent looked idle.

    The parent is idle while the child runs, and the child chat is not a
    process/watch the parent owns, so `background` has to come from the
    sub-agent store (`_subagent_busy_parents`).
    """
    sources["busy_parents"] = {"1822"}
    assert work_tree.background_session_ids() == {"1822"}
    rows = [{"id": 1822, "generating": False}, {"id": 7, "generating": False},
            {"id": 1822, "generating": True}]
    work_tree.mark_background(rows)
    # Generating chats keep the live-run spinner, not the background one.
    assert [r["background"] for r in rows] == [True, False, False]


def test_an_auto_compacting_chat_is_not_history_background(sources):
    """CH-002922: compaction must not hide the unread (green) dot behind any spinner."""
    from api import chat_delivery, chat_live_status

    assert chat_delivery.try_begin("9", background=True)
    chat_live_status.set_live_status("9", "Auto-compacting…", background=True)
    try:
        assert "9" not in work_tree.background_session_ids()
        rows = [{"id": 9, "generating": False}]
        work_tree.mark_background(rows)
        assert rows[0]["background"] is False
        assert "9" in chat_delivery.busy_session_ids(background=True)
        assert "9" not in chat_delivery.busy_session_ids()
    finally:
        chat_delivery.end("9", publish=False)
        chat_live_status.clear_live_status("9")


def test_subagent_parents_and_owned_work_both_count(sources):
    sources["forest"] = {"5": {"roots": [node(50, "5")], "process_count": 1, "detached_count": 0,
                               "spawned_by": {}}}
    sources["units"] = {"6": [{"job_id": "unit-x", "kind": "unit", "label": "Running: build",
                               "unit": "build", "pid": 0, "sub_state": "running", "percent": None,
                               "started_at": 1.0}]}
    sources["busy_parents"] = {"7"}
    assert work_tree.background_session_ids() == {"5", "6", "7"}


def test_unit_label_prefers_a_real_title_over_the_default_label():
    rec = {"label": "Running: ch1821-p9l5", "title": "Bots P9 L5 lane (bot-farmstead-cycle)"}
    assert work_tree._unit_label(rec, "ch1821-p9l5", 0) == "Bots P9 L5 lane (bot-farmstead-cycle)"
    # job_watch's default title only names the unit again; a custom label always wins.
    assert work_tree._unit_label({"label": "Running: u1", "title": "Detached job — u1"}, "u1", 0) == "Running: u1"
    assert work_tree._unit_label({"label": "Nightly build", "title": "Other"}, "u1", 0) == "Nightly build"


def test_a_unit_whose_process_tree_runs_api_subagents_is_flagged():
    import subprocess
    import sys

    code = "import subprocess,sys,time; subprocess.Popen([sys.executable,'-c','import time; time.sleep(30)','api.subagents','spawn']); time.sleep(30)"
    root = subprocess.Popen([sys.executable, "-c", code])
    plain = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    try:
        import time

        deadline = time.time() + 5
        while time.time() < deadline and not work_tree._runs_subagents(root.pid):
            time.sleep(0.05)
        assert work_tree._runs_subagents(root.pid)
        assert not work_tree._runs_subagents(plain.pid)
        assert not work_tree._runs_subagents(0)
    finally:
        from tests.process_tree import kill_tree

        for p in (root, plain):
            kill_tree(p.pid)
