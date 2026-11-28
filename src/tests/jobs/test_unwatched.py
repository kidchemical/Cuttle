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
