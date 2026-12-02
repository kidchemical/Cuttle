"""Detached work an agent left with nothing watching it gets a pid watch."""

from api.jobs import unwatched

NOW = 10_000.0


def root(pid, *, detached=True, age=600, cmd="bash ./render.sh", children=()):
    return {"pid": pid, "create_time": NOW - age, "cmdline": cmd, "detached": detached,
            "children": list(children)}


def entry(*roots, waits=(), watches=()):
    return {"roots": list(roots), "waits": list(waits), "watches": list(watches)}


def pick(index, busy=(), handed_off=(), known=()):
    found = unwatched.candidates(index, busy_chats=set(busy), handed_off=set(handed_off),
                                 known_ids=set(known), now=NOW)
    return [(f["chat"], f["node"]["pid"]) for f in found]


def test_a_detached_root_in_an_idle_chat_is_adopted():
    assert pick({"7": entry(root(100))}) == [("7", 100)]


def test_work_that_reports_its_own_end_or_may_still_be_claimed_is_left_alone():
    assert pick({"7": entry(root(100, detached=False))}) == []  # still under the turn's CLI
    assert pick({"7": entry(root(100))}, busy={"7"}) == []  # turn still running
    assert pick({"7": entry(root(100), waits=[{"job_id": "w"}])}) == []  # turn waiting on it
    assert pick({"7": entry(root(100, age=10))}) == []  # just detached: grace for its own watch
    assert pick({"7": entry(root(100), watches=[{"pid": 100}])}) == []  # already pid-watched
    child = root(101, cmd="sleep 600")
    assert pick({"7": entry(root(100, children=[child]))}, handed_off={101}) == []  # Claude hand-off
    assert pick({"7": entry(root(100, cmd="python -m api.subagents spawn --wait"))}) == []
    assert pick({"7": entry(root(100, cmd="python -m api.agent_harness.background_handoff watch r"))}) == []


def test_a_process_is_adopted_once():
    node = root(100)
    assert pick({"7": entry(node)}, known={unwatched.watch_id(node)}) == []


def test_sweep_registers_a_pid_watch_on_the_owning_chat(monkeypatch):
    from api import job_watch
    from api.jobs import work_tree

    calls = []
    monkeypatch.setattr(work_tree, "index", lambda: {"7": entry(root(100, cmd="setsid nohup ./suite.sh"))})
    monkeypatch.setattr(unwatched, "_busy_chats", set)
    monkeypatch.setattr(unwatched, "_handed_off_pids", set)
    monkeypatch.setattr(unwatched, "_known_ids", lambda chats: set())
    monkeypatch.setattr(job_watch, "register_unit_watch", lambda **kw: calls.append(kw) or {"id": kw["job_id"]})
    assert unwatched.sweep(now=NOW) == [{"chat": "7", "pid": 100, "id": f"bg-100-{int(NOW - 600)}"}]
    kw = calls[0]
    assert kw["pid"] == 100 and kw["chat_session_id"] == "7"
    assert "setsid nohup ./suite.sh" in kw["label"] and "watch-unit" in kw["resume_message"]


def test_a_process_that_exits_before_it_is_registered_is_skipped(monkeypatch):
    from api import job_watch
    from api.jobs import work_tree

    def gone(**kw):
        raise ValueError("pid 100 is not running")

    monkeypatch.setattr(work_tree, "index", lambda: {"7": entry(root(100))})
    monkeypatch.setattr(unwatched, "_busy_chats", set)
    monkeypatch.setattr(unwatched, "_handed_off_pids", set)
    monkeypatch.setattr(unwatched, "_known_ids", lambda chats: set())
    monkeypatch.setattr(job_watch, "register_unit_watch", gone)
    assert unwatched.sweep(now=NOW) == []


def test_a_unit_watch_covers_every_process_in_its_unit():
    # CH-002946: a systemd-run job registered with watch-unit was adopted again by pid.
    rsync = {**root(3042336, cmd="rsync -rt …"), "unit": "win-backup-more.service"}
    script = {**root(3042334, cmd="/bin/bash temp/win-backup-more.sh", children=[rsync]),
              "unit": "win-backup-more.service"}
    unit_watch = {"job_id": "win-backup-more", "kind": "unit", "unit": "win-backup-more", "pid": 0}
    assert pick({"2946": entry(script, watches=[unit_watch])}) == []
    other = {**script, "unit": "other-job.service", "children": []}
    assert pick({"2946": entry(other, watches=[unit_watch])}) == [("2946", 3042334)]


def test_a_child_left_behind_by_an_adopted_root_is_not_adopted_again():
    adopted = {"job_id": "bg-100-9400", "kind": "unit", "unit": "", "pid": 100, "also_pids": [101]}
    orphan = root(101, cmd="sleep 600")  # re-parented to systemd --user once 100 exited
    assert pick({"7": entry(orphan, watches=[adopted])}) == []


def test_processes_an_adopted_tree_starts_later_join_its_watch():
    adopted = {"job_id": "bg-100-9400", "kind": "unit", "unit": "", "pid": 100, "also_pids": [101]}
    late = root(102, age=30, cmd="ffmpeg …")
    tree = root(100, children=[root(101, cmd="make", children=[late])])
    assert unwatched.tree_growth({"7": entry(tree, watches=[adopted])}) == {"bg-100-9400": [[102, NOW - 30]]}
    orphan = root(101, cmd="make", children=[late])  # the root exited, its child carries on
    assert unwatched.tree_growth({"7": entry(orphan, watches=[adopted])}) == {"bg-100-9400": [[102, NOW - 30]]}
    other = {"job_id": "win-backup", "kind": "unit", "unit": "win-backup", "pid": 0}
    assert unwatched.tree_growth({"7": entry(tree, watches=[other])}) == {}


def test_sweep_watches_the_whole_tree_and_extends_adopted_watches(monkeypatch):
    from api import job_watch
    from api.jobs import work_tree

    calls, extended = [], []
    adopted = {"job_id": "bg-200-9400", "kind": "unit", "unit": "", "pid": 200, "also_pids": []}
    index = {"7": entry(root(100, children=[root(101, cmd="sleep 600")])),
             "8": entry(root(200, children=[root(201, cmd="make")]), watches=[adopted])}
    monkeypatch.setattr(work_tree, "index", lambda: index)
    monkeypatch.setattr(unwatched, "_busy_chats", set)
    monkeypatch.setattr(unwatched, "_handed_off_pids", set)
    monkeypatch.setattr(unwatched, "_known_ids", lambda chats: set())
    monkeypatch.setattr(job_watch, "register_unit_watch", lambda **kw: calls.append(kw) or {"id": kw["job_id"]})
    monkeypatch.setattr(job_watch, "extend_watch_pids", lambda job, pairs: extended.append((job, pairs)) or True)
    assert [d["pid"] for d in unwatched.sweep(now=NOW)] == [100]
    assert calls[0]["also_pids"] == [[101, NOW - 600]]
    assert extended == [("bg-200-9400", [[201, NOW - 600]])]
