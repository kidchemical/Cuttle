"""``command`` mesh jobs: the agent writes the command, the worker finds the program,
the run card shows the exact command, and only machines that let agents run work
take it. Nothing is registered first (``adapters/command.py``, ``programs.py``)."""

from __future__ import annotations

import sys

import pytest

from api.device_workers import programs
from api.device_workers.adapters import command
from api.device_workers.executor import JobExecError


@pytest.fixture()
def worker_db(tmp_path, monkeypatch):
    monkeypatch.setenv("CUTTLE_DEVICE_WORKERS_DB", str(tmp_path / "device_workers.db"))
    monkeypatch.setenv("CUTTLE_DEVICE_WORKERS_ENABLED", "1")
    monkeypatch.setenv("CUTTLE_HOME", str(tmp_path / "home"))
    monkeypatch.delenv("CUTTLE_CHAT_SESSION_ID", raising=False)
    (tmp_path / "home" / "output").mkdir(parents=True, exist_ok=True)
    import api.device_workers.store as store_mod

    store_mod._store = None
    yield store_mod.get_store()
    store_mod._store = None


def _fake_hub(tmp_path, monkeypatch, versions):
    root = tmp_path / "Editor"
    for v in versions:
        exe = programs._editor_exe(root / v)
        exe.parent.mkdir(parents=True)
        exe.write_text("", encoding="utf-8")
    monkeypatch.setattr(programs, "_editor_roots", lambda: [root])
    monkeypatch.delenv("UNITY_PATH", raising=False)
    return root


def test_unity_is_found_without_setup_and_matches_the_projects_version(tmp_path, monkeypatch):
    root = _fake_hub(tmp_path, monkeypatch, ["2022.3.9f1", "6000.0.3f1", "6000.0.10f1"])
    assert programs.find("unity") == str(programs._editor_exe(root / "6000.0.10f1"))  # newest
    project = tmp_path / "Game" / "ProjectSettings"
    project.mkdir(parents=True)
    (project / "ProjectVersion.txt").write_text("m_EditorVersion: 2022.3.9f1\nm_EditorVersionWithRevision: x\n", encoding="utf-8")
    assert programs.find("unity", project=str(tmp_path / "Game")).endswith(
        str(programs._editor_exe(root / "2022.3.9f1"))[-40:])
    with pytest.raises(LookupError, match="Unity 2021.1.0f1 is not installed here"):
        programs.find("unity", version="2021.1.0f1")


def test_a_command_needs_a_program_and_list_args():
    assert command.validate({"program": "unity", "args": ["-batchmode"]}) == (True, "")
    assert not command.validate({"args": ["x"]})[0]
    assert not command.validate({"program": "unity", "args": "-batchmode -quit"})[0]


def test_placement_needs_the_opt_in_and_the_program():
    from api.device_workers.admission import with_service
    from api.device_workers.store import _requirements_met

    reqs = with_service("command", {"program": "Unity", "args": []}, None)
    assert reqs == {"agent_commands": True, "program_unity": True}
    assert _requirements_met(reqs, {"agent_commands": True, "program_unity": True})
    assert not _requirements_met(reqs, {"agent_commands": False, "program_unity": True})
    assert not _requirements_met(reqs, {"agent_commands": True})
    # A program Cuttle does not look for still runs wherever the opt-in is on.
    assert with_service("command", {"program": "my-tool"}, None) == {"agent_commands": True}


def test_the_run_card_shows_the_command_and_only_offers_machines_that_can_run_it(worker_db):
    from api.action_forms import normalize_action_form_spec
    from api.device_workers import runs

    load = {"ram_total_gb": 32.0, "ram_available_gb": 24.0}
    worker_db.upsert_worker(worker_id="lap", hostname="lap", load=load,
                            capabilities={"agent_commands": True, "program_unity": True})
    worker_db.upsert_worker(worker_id="desk", hostname="desk", load=load,
                            capabilities={"agent_commands": False, "program_unity": True})
    spec = {"title": "Build", "jobs": [{"type": "command", "label": "build", "params": {
        "program": "unity", "args": ["-batchmode", "-quit", "-projectPath", "D:/My Game", "-executeMethod", "B.All"],
        "cwd": "D:/My Game"}}]}
    form = runs.plan(spec, chat_session_id="CH-002819")["form"]
    assert form["commands"] == ['unity -batchmode -quit -projectPath "D:/My Game" -executeMethod B.All  (in D:/My Game)']
    assert normalize_action_form_spec(form)["commands"] == form["commands"]
    tiles = {m["name"]: m for m in form["machines"]}
    assert tiles["lap"]["option"] == "on-lap" and tiles["lap"]["state"] == "free"
    assert tiles["desk"]["status"] == "Agent work is off" and tiles["desk"]["option"] == ""
    assert "agent_exec.enabled is off" in tiles["desk"]["detail"]


def test_the_worker_refuses_unless_its_owner_lets_agents_run_work(monkeypatch, tmp_path):
    monkeypatch.setenv("CUTTLE_NODE_AGENT_EXEC", "0")
    with pytest.raises(JobExecError, match="does not take agent commands"):
        command.run({"program": "python", "args": ["-c", "print(1)"], "_job_id": "j0"})

    monkeypatch.setenv("CUTTLE_NODE_AGENT_EXEC", "1")
    out = command.run({"program": "python", "args": ["-c", "import os; print('hi', os.getcwd())"],
                       "cwd": str(tmp_path), "_job_id": "j1"})
    assert out["ok"] and out["argv"][0] == sys.executable and out["stdout"] == f"hi {tmp_path}"
    with pytest.raises(JobExecError, match="exit 3"):
        command.run({"program": "python", "args": ["-c", "raise SystemExit(3)"], "_job_id": "j2"})
    with pytest.raises(JobExecError, match="not installed here"):
        command.run({"program": "no-such-program-xyz", "_job_id": "j3"})


def test_unity_logs_stream_into_the_job_output(tmp_path, monkeypatch):
    _fake_hub(tmp_path, monkeypatch, ["6000.0.3f1"])
    argv, _ = command.resolve({"program": "unity", "args": ["-batchmode", "-quit"]})
    assert argv[-2:] == ["-logFile", "-"]
    argv, _ = command.resolve({"program": "unity", "args": ["-logFile", "/tmp/u.log"]})
    assert argv.count("-logFile") == 1


def test_commands_start_only_from_the_users_pick_on_the_card(worker_db):
    from api.device_workers import platform, runs

    assert "approved run card" in platform.submit_job(job_type="command", params={"program": "unity"})["error"]
    with pytest.raises(ValueError):
        worker_db.submit_job(job_type="command", params={"program": "unity"}, submitted_by="agent")
    worker_db.upsert_worker(worker_id="lap", hostname="lap", load={"ram_total_gb": 32.0, "ram_available_gb": 24.0},
                            capabilities={"agent_commands": True})
    plan = runs.plan({"title": "T", "jobs": [{"type": "command", "params": {"program": "my-tool"}}]},
                     chat_session_id="CH-002819")
    digest = plan["spec_sha256"]
    assert "user's pick" in runs.submit(plan["run_id"], spec_sha256=digest, from_card=False)["error"]
    assert runs.submit(plan["run_id"], spec_sha256=digest)["success"]


# ── Inputs: a build copied from the Host before the command runs ─────────────

def _build(root, marker):
    (root / "Game_Data").mkdir(parents=True)
    (root / "Game.exe").write_bytes(b"exe-" + marker)
    (root / "Game_Data" / "level0").write_bytes(marker * 1000)
    return root


def test_inputs_must_name_existing_host_paths(tmp_path, monkeypatch):
    from api.device_workers import staging

    monkeypatch.setenv("CUTTLE_HOME", str(tmp_path / "home"))
    ok = {"inputs": [{"from_host": str(_build(tmp_path / "b", b"1")), "to": "builds/latest"}]}
    assert staging.validate(ok) == "" and command.validate(ok) == (True, "")  # copy-only job
    assert "absolute" in staging.validate({"inputs": [{"from_host": "b", "to": "x"}]})
    assert "does not exist" in staging.validate({"inputs": [{"from_host": str(tmp_path / "nope"), "to": "x"}]})
    assert "to is required" in staging.validate({"inputs": [{"from_host": str(tmp_path / "b")}]})
    from core.runtime_paths import secrets_dir

    secrets_dir().mkdir(parents=True, exist_ok=True)
    assert "secrets" in staging.validate({"inputs": [{"from_host": str(secrets_dir()), "to": "x"}]})


def test_the_newest_build_replaces_the_last_one_and_nothing_else(tmp_path, monkeypatch):
    from api.device_workers import staging

    monkeypatch.setenv("CUTTLE_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(staging, "is_local_host", lambda: True)
    dest = tmp_path / "laptop" / "builds-win" / "latest"
    _build(dest, b"old")
    (dest / "stale.txt").write_text("from the old build", encoding="utf-8")
    neighbour = dest.parent / "notes.txt"
    neighbour.write_text("keep", encoding="utf-8")
    new = _build(tmp_path / "host" / "Build", b"new")
    placed = staging.fetch_inputs({"inputs": [{"from_host": str(new), "to": str(dest)}]})
    assert placed == [str(dest)]
    assert (dest / "Game.exe").read_bytes() == b"exe-new" and (dest / "Game_Data" / "level0").read_bytes() == b"new" * 1000
    assert not (dest / "stale.txt").exists() and neighbour.read_text(encoding="utf-8") == "keep"
    assert not dest.with_name("latest.cuttle-part").exists()
    with pytest.raises(staging.StagingError, match="will not replace"):
        staging.fetch_inputs({"inputs": [{"from_host": str(new), "to": str(tmp_path.home())}]})


def test_the_host_serves_an_input_only_to_the_worker_running_its_job(worker_db, tmp_path, monkeypatch):
    import io
    import tarfile

    from flask import Flask

    from api.device_workers import runs, staging
    from api.device_workers.routes import workers_bp

    monkeypatch.setattr("api.device_workers.routes.resolve_worker_identity",
                        lambda req: (True, req.headers.get("X-Test-Worker") or None, ""))
    app = Flask(__name__)
    app.register_blueprint(workers_bp)
    client = app.test_client()
    new = _build(tmp_path / "host" / "Build", b"new")
    worker_db.upsert_worker(worker_id="lap", hostname="lap", load={"ram_total_gb": 32.0, "ram_available_gb": 24.0},
                            capabilities={"agent_commands": True})
    spec = {"title": "Stage", "jobs": [{"type": "command", "params": {
        "inputs": [{"from_host": str(new), "to": "C:/Users/me/ep-lan/builds-win/latest"}]}}]}
    plan = runs.plan(spec, chat_session_id="CH-002819")
    assert plan["form"]["commands"][0].startswith(f"Copy {new} (0.0 GB) → C:/Users/me/ep-lan/builds-win/latest")
    job_id = runs.submit(plan["run_id"], spec_sha256=plan["spec_sha256"])["jobs"][0]
    url = f"/api/workers/jobs/{job_id}/inputs/0"
    assert client.get(url, headers={"X-Test-Worker": "lap"}).status_code == 404  # not claimed yet
    worker_db.claim_jobs(worker_id="lap", capabilities={"agent_commands": True})
    assert client.get(url).status_code == 401
    assert client.get(url, headers={"X-Test-Worker": "desk"}).status_code == 404
    resp = client.get(url, headers={"X-Test-Worker": "lap"})
    assert resp.status_code == 200 and resp.headers["X-Cuttle-Kind"] == "dir"
    out = tmp_path / "got"
    out.mkdir()
    staging._extract(io.BytesIO(resp.get_data()), out, lambda n: None, lambda: False)
    assert (out / "Game_Data" / "level0").read_bytes() == b"new" * 1000
    assert client.get(f"/api/workers/jobs/{job_id}/inputs/1", headers={"X-Test-Worker": "lap"}).status_code == 404
    # A tar that tries to climb out of the destination writes nothing outside it.
    evil = io.BytesIO()
    with tarfile.open(fileobj=evil, mode="w") as tar:
        info = tarfile.TarInfo("../escaped.txt")
        info.size = 1
        tar.addfile(info, io.BytesIO(b"x"))
    evil.seek(0)
    staging._extract(evil, out, lambda n: None, lambda: False)
    assert not (tmp_path / "escaped.txt").exists()
