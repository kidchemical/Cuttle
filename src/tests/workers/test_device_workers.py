"""Tests for host-first device workers mesh (W1 + file_copy)."""

from __future__ import annotations

import os
import time
from pathlib import Path

import pytest


@pytest.fixture()
def worker_db(tmp_path, monkeypatch):
    db = tmp_path / "device_workers.db"
    monkeypatch.setenv("CUTTLE_DEVICE_WORKERS_DB", str(db))
    monkeypatch.setenv("CUTTLE_DEVICE_WORKERS_ENABLED", "1")
    monkeypatch.delenv("CUTTLE_DEVICE_WORKERS_TOKEN", raising=False)
    # Reset singleton
    import api.device_workers.store as store_mod

    store_mod._store = None
    yield store_mod.get_store()
    store_mod._store = None


def test_register_and_list_workers(worker_db):
    w = worker_db.upsert_worker(
        worker_id="worker-a",
        hostname="WORKER-A",
        os_name="Windows",
        capabilities={"filesystem": True, "blender": True},
        load={"cpu_pct": 10},
        interactive_priority="low",
        ac_power=True,
        meta={"cuttle_version": "0.2.5"},
    )
    assert w["worker_id"] == "worker-a"
    assert w["cuttle_version"] == "0.2.5"
    listed = worker_db.list_workers(stale_after=60)
    assert len(listed) == 1
    assert listed[0]["online"] is True
    assert listed[0]["capabilities"]["blender"] is True
    assert listed[0]["cuttle_version"] == "0.2.5"

    # Heartbeat with empty meta must preserve version + RTT
    worker_db.patch_worker_meta("worker-a", {"last_rtt_ms": 42.5, "last_rtt_at": time.time()})
    worker_db.upsert_worker(
        worker_id="worker-a",
        hostname="WORKER-A",
        os_name="Windows",
        capabilities={"filesystem": True},
        meta={"cuttle_version": "0.2.5"},
    )
    again = worker_db.list_workers(stale_after=60)[0]
    assert again["cuttle_version"] == "0.2.5"
    assert again["last_rtt_ms"] == 42.5


def test_remove_worker_revokes_enroll(worker_db):
    worker_db.upsert_worker(
        worker_id="smoke-laptop",
        hostname="SMOKE",
        capabilities={"filesystem": True},
    )
    enrolled = worker_db.enroll_device(worker_id="smoke-laptop", hostname="SMOKE")
    assert enrolled["token"]
    assert worker_db.lookup_enrolled_token(enrolled["token"]) == "smoke-laptop"

    result = worker_db.remove_worker("smoke-laptop", revoke_enroll=True)
    assert result["removed"] is True
    assert result["enroll_revoked"] is True
    assert worker_db.get_worker("smoke-laptop") is None
    assert worker_db.lookup_enrolled_token(enrolled["token"]) is None
    assert worker_db.list_workers() == []


def test_platform_remove_worker_refuses_host(worker_db, monkeypatch):
    from api.device_workers import platform as plat

    monkeypatch.setattr(plat, "worker_id", lambda: "kcstower")
    monkeypatch.setattr(plat, "device_workers_enabled", lambda: True)
    worker_db.upsert_worker(worker_id="kcstower", hostname="tower")
    worker_db.upsert_worker(worker_id="kcslaptop", hostname="laptop")

    denied = plat.remove_worker("kcstower")
    assert denied["success"] is False
    assert "host" in denied["error"].lower()
    assert worker_db.get_worker("kcstower") is not None

    ok = plat.remove_worker("kcslaptop")
    assert ok["success"] is True
    assert worker_db.get_worker("kcslaptop") is None


def test_list_workers_marks_version_mismatch(worker_db, monkeypatch):
    from api.device_workers import platform as plat
    from api.device_workers import capabilities as caps

    monkeypatch.setattr(caps, "cuttle_version", lambda: "0.2.6")
    monkeypatch.setattr(caps, "cuttle_git_rev", lambda: "aaa1111")
    monkeypatch.setattr(plat, "worker_id", lambda: "kcstower")
    monkeypatch.setattr(plat, "device_workers_enabled", lambda: True)
    worker_db.upsert_worker(
        worker_id="kcstower",
        hostname="tower",
        capabilities={"filesystem": True},
        meta={"cuttle_version": "0.2.6", "cuttle_git_rev": "aaa1111"},
    )
    worker_db.upsert_worker(
        worker_id="kcslaptop",
        hostname="laptop",
        capabilities={"filesystem": True, "cuttle_self_update": True},
        meta={"cuttle_version": "0.2.5", "cuttle_git_rev": "aaa1111"},
    )
    result = plat.list_workers()
    assert result["host_cuttle_version"] == "0.2.6"
    assert result["host_git_rev"] == "aaa1111"
    by_id = {w["worker_id"]: w for w in result["workers"]}
    assert by_id["kcslaptop"]["version_mismatch"] is True
    assert by_id["kcslaptop"]["git_mismatch"] is False
    assert by_id["kcslaptop"]["needs_update"] is True
    assert "kcslaptop" in result["outdated_workers"]
    assert by_id["kcstower"]["version_mismatch"] is False
    # Host is always slot 1; order is stable (not last_seen).
    assert result["workers"][0]["worker_id"] == "kcstower"
    assert result["workers"][0]["slot"] == 1
    assert by_id["kcstower"]["slot"] == 1
    assert by_id["kcslaptop"]["slot"] == 2


def test_list_workers_stable_slots_ignore_last_seen(worker_db, monkeypatch):
    """Heartbeats must not reshuffle the Devices table."""
    import time

    from api.device_workers import platform as plat
    from api.device_workers import capabilities as caps

    monkeypatch.setattr(caps, "cuttle_version", lambda: "0.2.25")
    monkeypatch.setattr(caps, "cuttle_git_rev", lambda: "abc")
    monkeypatch.setattr(plat, "worker_id", lambda: "kcstower")
    monkeypatch.setattr(plat, "device_workers_enabled", lambda: True)

    worker_db.upsert_worker(
        worker_id="kcstower",
        hostname="tower",
        capabilities={"filesystem": True},
        meta={"cuttle_version": "0.2.25"},
    )
    time.sleep(0.02)
    worker_db.upsert_worker(
        worker_id="kcslaptop",
        hostname="laptop",
        capabilities={"filesystem": True},
        meta={"cuttle_version": "0.2.25"},
    )
    # Make laptop "fresher" than host — old ORDER BY last_seen DESC would put it first.
    worker_db.upsert_worker(
        worker_id="kcslaptop",
        hostname="laptop",
        capabilities={"filesystem": True},
        meta={"cuttle_version": "0.2.25"},
    )

    first = plat.list_workers()
    assert [w["worker_id"] for w in first["workers"]] == ["kcstower", "kcslaptop"]
    assert [w["slot"] for w in first["workers"]] == [1, 2]

    worker_db.upsert_worker(
        worker_id="kcslaptop",
        hostname="laptop",
        capabilities={"filesystem": True},
        meta={"cuttle_version": "0.2.25"},
    )
    second = plat.list_workers()
    assert [w["worker_id"] for w in second["workers"]] == ["kcstower", "kcslaptop"]
    assert [w["slot"] for w in second["workers"]] == [1, 2]


def test_stale_process_flags_needs_update(worker_db, monkeypatch):
    """Version match + boot behind disk ⇒ stale_process / needs_update."""
    from api.device_workers import platform as plat
    from api.device_workers import capabilities as caps

    monkeypatch.setattr(caps, "cuttle_version", lambda: "0.2.25")
    monkeypatch.setattr(caps, "cuttle_git_rev", lambda: "bbbbbbbbbbbb")
    monkeypatch.setattr(plat, "worker_id", lambda: "kcstower")
    monkeypatch.setattr(plat, "device_workers_enabled", lambda: True)

    worker_db.upsert_worker(
        worker_id="kcstower",
        hostname="tower",
        capabilities={"filesystem": True},
        meta={
            "cuttle_version": "0.2.25",
            "cuttle_git_rev": "bbbbbbbbbbbb",
            "boot_git_rev": "bbbbbbbbbbbb",
        },
    )
    worker_db.upsert_worker(
        worker_id="kcslaptop",
        hostname="laptop",
        capabilities={"filesystem": True, "cuttle_self_update": True},
        meta={
            "cuttle_version": "0.2.25",
            "cuttle_git_rev": "bbbbbbbbbbbb",  # disk matches host
            "boot_git_rev": "aaaaaaaaaaaa",  # process still on older boot
        },
    )
    result = plat.list_workers()
    by_id = {w["worker_id"]: w for w in result["workers"]}
    assert by_id["kcslaptop"]["git_mismatch"] is False
    assert by_id["kcslaptop"]["version_mismatch"] is False
    assert by_id["kcslaptop"]["stale_process"] is True
    assert by_id["kcslaptop"]["needs_update"] is True
    assert "kcslaptop" in result["outdated_workers"]
    assert by_id["kcstower"]["stale_process"] is False


def test_process_stale_and_refresh_boot(monkeypatch):
    from api.device_workers import capabilities as caps

    caps._BOOT_GIT_REV = "oldoldoldold"
    caps._BOOT_AT = 1.0
    caps._GIT_REV_CACHE = (0.0, "")
    monkeypatch.setattr(caps, "cuttle_git_rev", lambda force=False: "newnewnewnew")
    assert caps.process_stale() is True
    assert caps.refresh_boot_marker() == "newnewnewnew"
    assert caps.process_stale() is False


def test_list_workers_marks_git_mismatch_without_version_bump(worker_db, monkeypatch):
    """Git push without bumping electron/package.json still flags Clients."""
    from api.device_workers import platform as plat
    from api.device_workers import capabilities as caps

    monkeypatch.setattr(caps, "cuttle_version", lambda: "0.2.18")
    monkeypatch.setattr(caps, "cuttle_git_rev", lambda: "e00d8c5d1146")
    monkeypatch.setattr(plat, "worker_id", lambda: "kcstower")
    monkeypatch.setattr(plat, "device_workers_enabled", lambda: True)
    worker_db.upsert_worker(
        worker_id="kcstower",
        hostname="tower",
        capabilities={"filesystem": True},
        meta={"cuttle_version": "0.2.18", "cuttle_git_rev": "e00d8c5d1146"},
    )
    worker_db.upsert_worker(
        worker_id="kcslaptop",
        hostname="laptop",
        capabilities={"filesystem": True, "cuttle_self_update": True},
        meta={"cuttle_version": "0.2.18", "cuttle_git_rev": "oldc0ffee000"},
    )
    result = plat.list_workers()
    by_id = {w["worker_id"]: w for w in result["workers"]}
    assert by_id["kcslaptop"]["version_mismatch"] is False
    assert by_id["kcslaptop"]["git_mismatch"] is True
    assert by_id["kcslaptop"]["needs_update"] is True
    assert by_id["kcslaptop"]["cuttle_git_rev"] == "oldc0ffee000"
    assert "kcslaptop" in result["outdated_workers"]


def test_list_workers_flags_missing_git_rev_on_updatable_client(worker_db, monkeypatch):
    """Old Client sidecars (no git rev in meta) still get needs_update after Host push."""
    from api.device_workers import platform as plat
    from api.device_workers import capabilities as caps

    monkeypatch.setattr(caps, "cuttle_version", lambda: "0.2.18")
    monkeypatch.setattr(caps, "cuttle_git_rev", lambda: "e00d8c5d1146")
    monkeypatch.setattr(plat, "worker_id", lambda: "kcstower")
    monkeypatch.setattr(plat, "device_workers_enabled", lambda: True)
    worker_db.upsert_worker(
        worker_id="kcstower",
        hostname="tower",
        capabilities={"filesystem": True},
        meta={"cuttle_version": "0.2.18", "cuttle_git_rev": "e00d8c5d1146"},
    )
    worker_db.upsert_worker(
        worker_id="kcslaptop",
        hostname="laptop",
        capabilities={"filesystem": True, "cuttle_self_update": True},
        meta={"cuttle_version": "0.2.18"},
    )
    result = plat.list_workers()
    by_id = {w["worker_id"]: w for w in result["workers"]}
    assert by_id["kcslaptop"]["git_mismatch"] is True
    assert by_id["kcslaptop"]["needs_update"] is True


def test_git_revs_differ_prefix():
    from api.device_workers.capabilities import git_revs_differ

    assert git_revs_differ("e00d8c5", "e00d8c5d11464c8e") is False
    assert git_revs_differ("e00d8c5d1146", "oldc0ffee000") is True
    assert git_revs_differ("", "e00d8c5") is False


def test_claim_complete_ping(worker_db):
    job = worker_db.submit_job(job_type="ping", params={"echo": "hi"})
    assert job["status"] == "queued"
    claimed = worker_db.claim_jobs(worker_id="host", capabilities={"filesystem": True}, limit=1)
    assert len(claimed) == 1
    assert claimed[0]["status"] == "claimed"
    assert worker_db.heartbeat_job(claimed[0]["id"], "host")
    assert worker_db.complete_job(claimed[0]["id"], "host", result={"pong": True})
    done = worker_db.get_job(claimed[0]["id"])
    assert done["status"] == "succeeded"
    assert done["result"]["pong"] is True


def test_target_worker_id_filters_claim(worker_db):
    worker_db.submit_job(
        job_type="ping",
        params={},
        target_worker_id="worker-a",
    )
    assert worker_db.claim_jobs(worker_id="tower", capabilities={}) == []
    claimed = worker_db.claim_jobs(worker_id="worker-a", capabilities={})
    assert len(claimed) == 1


def test_requirements_blender(worker_db):
    worker_db.submit_job(
        job_type="ping",
        params={},
        requirements={"blender": True},
    )
    assert worker_db.claim_jobs(worker_id="a", capabilities={"filesystem": True}) == []
    claimed = worker_db.claim_jobs(
        worker_id="a", capabilities={"filesystem": True, "blender": True}
    )
    assert len(claimed) == 1


def test_lease_reclaim(worker_db):
    job = worker_db.submit_job(job_type="ping", params={})
    claimed = worker_db.claim_jobs(
        worker_id="w1", capabilities={}, lease_seconds=1
    )
    assert claimed
    # Force expiry
    import sqlite3
    from api.device_workers.store import database_path

    conn = sqlite3.connect(str(database_path()))
    conn.execute(
        "UPDATE jobs SET claim_expires = ? WHERE id = ?",
        (time.time() - 10, claimed[0]["id"]),
    )
    conn.commit()
    conn.close()
    n = worker_db.reclaim_expired()
    assert n == 1
    again = worker_db.claim_jobs(worker_id="w2", capabilities={})
    assert len(again) == 1
    assert again[0]["claimed_by"] == "w2"


def test_file_copy_executor(tmp_path, monkeypatch):
    from api.device_workers import executor as ex

    src = tmp_path / "src.txt"
    src.write_text("hello-mesh", encoding="utf-8")
    dest = tmp_path / "out" / "dest.txt"
    monkeypatch.setattr(
        ex,
        "allowed_path_prefixes",
        lambda: [str(tmp_path)],
    )
    result = ex.execute_job(
        {
            "type": "file_copy",
            "params": {"source": str(src), "dest": str(dest)},
        }
    )
    assert result["ok"] is True
    assert Path(result["dest"]).read_text(encoding="utf-8") == "hello-mesh"


def test_file_copy_rejects_outside_allowlist(tmp_path, monkeypatch):
    from api.device_workers import executor as ex
    from api.device_workers.executor import JobExecError

    src = tmp_path / "a.txt"
    src.write_text("x", encoding="utf-8")
    monkeypatch.setattr(ex, "allowed_path_prefixes", lambda: [str(tmp_path / "only")])
    with pytest.raises(JobExecError, match="allowlisted"):
        ex.execute_job(
            {
                "type": "file_copy",
                "params": {
                    "source": str(src),
                    "dest": str(tmp_path / "b.txt"),
                },
            }
        )


def test_auth_loopback_without_token(monkeypatch):
    # No loopback exemption: loopback without a bearer authorizes nothing.
    from api.device_workers import auth as auth_mod


    class Req:
        headers = {}
        remote_addr = "127.0.0.1"

    ok, err = auth_mod.authorize_worker_request(Req())
    assert not ok and err

    class Remote:
        headers = {}
        remote_addr = "192.0.2.50"

    ok2, err2 = auth_mod.authorize_worker_request(Remote())
    assert not ok2


def test_auth_enrolled_token(worker_db, monkeypatch):
    from api.device_workers import auth as auth_mod

    enrolled = worker_db.enroll_device(worker_id="worker-a", hostname="WORKER-A", remote_addr="192.0.2.40")
    monkeypatch.setattr("api.device_workers.store.get_store", lambda: worker_db)

    class Good:
        headers = {"Authorization": f"Bearer {enrolled['token']}"}
        remote_addr = "192.0.2.40"

    assert auth_mod.authorize_worker_request(Good())[0] is True


def test_enroll_from_lan(worker_db, monkeypatch):
    monkeypatch.setattr("api.device_workers.routes.device_workers_enabled", lambda: True)
    monkeypatch.setattr("api.device_workers.routes.get_store", lambda: worker_db)
    monkeypatch.setattr("api.device_workers.auth.lan_access_enabled", lambda: True)

    from api.device_workers.routes import workers_bp
    from flask import Flask

    app = Flask(__name__)
    app.register_blueprint(workers_bp)
    client = app.test_client()

    r = client.post(
        "/api/workers/enroll",
        json={
            "worker_id": "worker-a",
            "hostname": "WORKER-A",
            "pairing_secret": "ab" * 32,
        },
        environ_base={"REMOTE_ADDR": "192.0.2.40"},
    )
    assert r.status_code == 202
    pending = r.get_json()
    assert pending["status"] == "pending" and "token" not in pending

    # Host owner approves; worker polls once for its token.
    from api.device_workers import enroll_approval as enroll_mod

    enroll_mod.decide(pending["request_id"], "approve")
    data = client.post(
        f"/api/workers/enroll/{pending['request_id']}/poll",
        json={"pairing_secret": "ab" * 32},
        environ_base={"REMOTE_ADDR": "192.0.2.40"},
    ).get_json()
    assert data["status"] == "approved" and data["token"]

    # Remote register with enrolled token
    r2 = client.post(
        "/api/workers/register",
        json={"worker_id": "worker-a", "hostname": "WORKER-A", "capabilities": {"filesystem": True}},
        headers={"Authorization": f"Bearer {data['token']}"},
        environ_base={"REMOTE_ADDR": "192.0.2.40"},
    )
    assert r2.status_code == 200


def test_auth_bearer_token(worker_db, monkeypatch):
    from api.device_workers import auth as auth_mod


    token = worker_db.enroll_device(worker_id="fixture-worker")["token"]
    monkeypatch.setattr("api.device_workers.store.get_store", lambda: worker_db)

    class Bad:
        headers = {"Authorization": "Bearer nope"}
        remote_addr = "192.0.2.50"

    assert auth_mod.authorize_worker_request(Bad())[0] is False

    class Good:
        headers = {"Authorization": f"Bearer {token}"}
        remote_addr = "192.0.2.50"

    assert auth_mod.authorize_worker_request(Good())[0] is True


def test_flask_workers_routes(worker_db, monkeypatch):
    monkeypatch.setenv("CUTTLE_DEVICE_WORKERS_ENABLED", "1")
    monkeypatch.setattr(
        "api.device_workers.routes.device_workers_enabled", lambda: True
    )
    monkeypatch.setattr("api.device_workers.routes.get_store", lambda: worker_db)
    monkeypatch.setattr(
        "api.device_workers.routes.require_ui_operator",
        lambda: ({"id": 1, "username": "test-owner", "auth_provider": "local"}, None),
    )

    from api.device_workers.routes import workers_bp
    from flask import Flask

    app = Flask(__name__)
    app.register_blueprint(workers_bp)
    client = app.test_client()

    # Runtime routes need the worker's own bearer even on loopback.
    bearer = worker_db.enroll_device(worker_id="worker-a")["token"]
    auth_headers = {"Authorization": f"Bearer {bearer}"}

    r = client.post(
        "/api/workers/register",
        json={
            "worker_id": "worker-a",
            "hostname": "WORKER-A",
            "capabilities": {"filesystem": True},
        },
        headers=auth_headers,
        environ_base={"REMOTE_ADDR": "127.0.0.1"},
    )
    assert r.status_code == 200
    assert r.get_json()["success"] is True

    r2 = client.get("/api/workers")
    assert r2.status_code == 200
    body = r2.get_json()
    assert body["enabled"] is True
    assert any(w["worker_id"] == "worker-a" for w in body["workers"])
    assert "online_remote" in body
    assert "self_worker_id" in body

    r3 = client.post(
        "/api/workers/jobs",
        json={"type": "ping", "params": {"echo": 1}, "submitted_by": "jobs-ui-test"},
    )
    assert r3.status_code == 200
    job_body = r3.get_json()["job"]
    job_id = job_body["id"]
    assert job_body.get("submitted_by") == "jobs-ui-test"

    r4 = client.post(
        "/api/workers/jobs/claim",
        json={"worker_id": "worker-a", "capabilities": {"filesystem": True}},
        headers=auth_headers,
        environ_base={"REMOTE_ADDR": "127.0.0.1"},
    )
    assert r4.status_code == 200
    jobs = r4.get_json()["jobs"]
    assert len(jobs) == 1
    assert jobs[0]["id"] == job_id

    r5 = client.post(
        f"/api/workers/jobs/{job_id}/complete",
        json={"worker_id": "worker-a", "result": {"pong": True}},
        headers=auth_headers,
        environ_base={"REMOTE_ADDR": "127.0.0.1"},
    )
    assert r5.status_code == 200
    assert worker_db.get_job(job_id)["status"] == "succeeded"


def test_shell_recipe_allowlist_and_self_update_schedules(tmp_path, monkeypatch):
    from api.device_workers import executor as ex

    ok, err = ex.validate_job_submission("shell", {"recipe": "nope"})
    assert not ok
    ok, err = ex.validate_job_submission("shell", {"recipe": "git_status"})
    assert ok, err

    calls = []

    def fake_popen(*a, **k):
        calls.append((a, k))

        class P:
            pid = 1

        return P()

    monkeypatch.setattr(ex.subprocess, "Popen", fake_popen)
    monkeypatch.setenv("CUTTLE_REPO_ROOT", str(tmp_path))
    (tmp_path / ".git").mkdir()
    scripts = tmp_path / ".cuttle_global" / "scripts"
    scripts.mkdir(parents=True)
    (scripts / "client-self-update.ps1").write_text("# stub\n", encoding="utf-8")
    (scripts / "client-self-update.sh").write_text("#!/bin/bash\n", encoding="utf-8")

    monkeypatch.setattr(
        ex,
        "_git_update_checkout",
        lambda repo, log_path=None, helper_path=None, **kwargs: {"ok": True, "stashed": False, "head": "abc1234", "log": ""},
    )

    result = ex.execute_job({"type": "cuttle_self_update", "params": {"repo": str(tmp_path)}})
    assert result.get("scheduled") is True
    assert calls, "expected detached updater spawn"

    # Free-form shell job types are gone: remote commands use the user's own SSH.
    for retired in ("execute_shell_unsafe", "execute_shell_ssh"):
        with pytest.raises(ex.JobExecError, match="unsupported job type"):
            ex.execute_job({"type": retired, "params": {"command": "echo hi"}})
        assert not ex.validate_job_submission(retired, {"command": "echo hi"})[0]


def test_queue_ttl_expires_before_claim(worker_db):
    job = worker_db.submit_job(
        job_type="ping",
        params={},
        ttl_seconds=30,
    )
    assert job["expires_at"] is not None
    assert job["expires_at"] <= time.time() + 35
    # Force past expiry
    import sqlite3
    from api.device_workers.store import database_path

    conn = sqlite3.connect(str(database_path()))
    conn.execute(
        "UPDATE jobs SET expires_at = ? WHERE id = ?",
        (time.time() - 5, job["id"]),
    )
    conn.commit()
    conn.close()
    n = worker_db.expire_queued()
    assert n == 1
    assert worker_db.get_job(job["id"])["status"] == "cancelled"
    assert worker_db.claim_jobs(worker_id="w", capabilities={}) == []


def test_ping_lease_requeue_until_max_attempts(worker_db):
    job = worker_db.submit_job(job_type="ping", params={}, max_attempts=2)
    claimed = worker_db.claim_jobs(worker_id="w1", capabilities={}, lease_seconds=60)
    assert claimed and claimed[0]["attempts"] == 1
    import sqlite3
    from api.device_workers.store import database_path

    def force_expire(jid):
        conn = sqlite3.connect(str(database_path()))
        conn.execute(
            "UPDATE jobs SET claim_expires = ? WHERE id = ?",
            (time.time() - 10, jid),
        )
        conn.commit()
        conn.close()

    force_expire(claimed[0]["id"])
    worker_db.reclaim_expired()
    assert worker_db.get_job(job["id"])["status"] == "queued"
    claimed2 = worker_db.claim_jobs(worker_id="w2", capabilities={}, lease_seconds=60)
    assert claimed2 and claimed2[0]["attempts"] == 2
    force_expire(claimed2[0]["id"])
    worker_db.reclaim_expired()
    done = worker_db.get_job(job["id"])
    assert done["status"] == "cancelled"
    assert "max attempts" in (done.get("error") or "")

def test_fail_retry_respects_max_attempts(worker_db):
    from api.device_workers.job_policy import fail_disposition

    assert fail_disposition(
        job_type="blender_render", attempts=2, max_attempts=5, retry=True
    )[0] == "requeue"
    assert fail_disposition(
        job_type="blender_render", attempts=5, max_attempts=5, retry=True
    )[0] == "fail"
    assert fail_disposition(
        job_type="ping", attempts=1, max_attempts=1, retry=True
    )[0] == "fail"

    job = worker_db.submit_job(
        job_type="ping",
        params={"echo": "x"},
        max_attempts=2,
    )
    claimed = worker_db.claim_jobs(
        worker_id="w1",
        capabilities={},
        limit=1,
        lease_seconds=600,
    )
    assert claimed and claimed[0]["id"] == job["id"]
    # First retry → requeue
    assert worker_db.fail_job(
        job["id"], "w1", error="boom", retry=True
    )
    row = worker_db.get_job(job["id"])
    assert row["status"] == "queued"
    # Claim again (attempts=2) then retry at cap → failed
    claimed2 = worker_db.claim_jobs(
        worker_id="w1", capabilities={}, limit=1, lease_seconds=600
    )
    assert claimed2
    assert int(claimed2[0]["attempts"]) >= 2
    assert worker_db.fail_job(
        claimed2[0]["id"], "w1", error="boom2", retry=True
    )
    row2 = worker_db.get_job(job["id"])
    assert row2["status"] == "failed"


def test_heartbeat_stores_progress(worker_db):
    job = worker_db.submit_job(job_type="ping", params={"echo": "p"})
    claimed = worker_db.claim_jobs(
        worker_id="w1", capabilities={}, limit=1, lease_seconds=60
    )
    assert claimed
    ok = worker_db.heartbeat_job(
        job["id"],
        "w1",
        lease_seconds=60,
        progress={"units_done": 3, "units_total": 10, "last_unit_id": "3"},
    )
    assert ok
    row = worker_db.get_job(job["id"])
    assert row["status"] == "running"
    assert row["progress"]["units_done"] == 3
    assert row["progress"]["last_unit_id"] == "3"


def test_fail_job_params_update_on_requeue(worker_db):
    job = worker_db.submit_job(
        job_type="blender_render",
        params={
            "blend_file": r"G:\a.blend",
            "output_dir": r"G:\out",
            "frame_start": 1,
            "frame_end": 10,
        },
        requirements={"blender": True},
        max_attempts=5,
    )
    worker_db.upsert_worker(
        worker_id="gpu",
        capabilities={"blender": True},
    )
    claimed = worker_db.claim_jobs(
        worker_id="gpu",
        capabilities={"blender": True},
        limit=1,
        lease_seconds=600,
    )
    assert claimed
    assert worker_db.fail_job(
        job["id"],
        "gpu",
        error="idle timeout",
        retry=True,
        params_update={"frame_start": 7, "frame_end": 10},
        partial_result={"frames_written": 6},
    )
    row = worker_db.get_job(job["id"])
    assert row["status"] == "queued"
    assert row["params"]["frame_start"] == 7
    assert row["params"]["frame_end"] == 10
    assert row["result"]["partial"] is True
    assert row["result"]["frames_written"] == 6


def test_resolve_timeouts_generic():
    from api.device_workers.job_policy import resolve_timeouts

    idle2, hard2, mode2 = resolve_timeouts(job_type="shell")
    assert idle2 == 0
    assert hard2 == 4 * 3600
    assert mode2 == "alive"

    # Legacy timeout_seconds raises hard floor
    _, hard3, _ = resolve_timeouts(
        job_type="shell", params={"timeout_seconds": 7200}
    )
    assert hard3 >= 7200

    # Generic secs_per_unit_hint (no engine name)
    _, hard4, _ = resolve_timeouts(
        job_type="shell",
        params={"secs_per_unit_hint": 600},
        units=100,
    )
    assert hard4 >= 100 * 600


def test_long_run_idle_and_hard(tmp_path):
    import sys

    from api.device_workers.long_run import (
        HardTimeoutError,
        IdleTimeoutError,
        ProgressSnapshot,
        run_long_process,
    )

    # Idle: units never advance
    with pytest.raises(IdleTimeoutError):
        run_long_process(
            [sys.executable, "-c", "import time; time.sleep(30)"],
            hard_timeout_seconds=60,
            idle_timeout_seconds=1,
            progress_mode="units",
            progress_poll=lambda: ProgressSnapshot(units_done=0, units_total=5),
            poll_interval=0.2,
        )

    # Hard: alive mode with tiny hard cap
    with pytest.raises(HardTimeoutError):
        run_long_process(
            [sys.executable, "-c", "import time; time.sleep(30)"],
            hard_timeout_seconds=1,
            idle_timeout_seconds=0,
            progress_mode="alive",
            poll_interval=0.2,
        )

    # Success
    res = run_long_process(
        [sys.executable, "-c", "print('ok')"],
        hard_timeout_seconds=30,
        idle_timeout_seconds=0,
        progress_mode="alive",
        poll_interval=0.2,
    )
    assert res.returncode == 0
    assert "ok" in res.stdout


def test_partial_retry_error_fields():
    from api.device_workers.executor import PartialRetryError

    err = PartialRetryError(
        "shrink",
        params_update={"frame_start": 5, "frame_end": 8},
        partial_result={"frames_written": 4},
    )
    assert err.params_update["frame_start"] == 5
    assert err.partial_result["frames_written"] == 4


def test_watch_grid_persisted_snapshot_sanitization():
    from api.action_forms import merge_watch_snapshot_into_spec
    raw = {'cells': [{'frame': 1, 'state': 'completed', 'worker': 'tower'},
                     {'frame': 1, 'state': 'failed'}, {'frame': True, 'state': 'missing'},
                     {'frame': '', 'state': 'missing'},
                     {'frame': 2, 'state': []}], 'total': 2, 'workers': ['tower'], 'inventory': 'verified'}
    spec = merge_watch_snapshot_into_spec({'watch': {'id': 'b', 'url': '/output/b.json'}},
                                         snapshot={'state': 'done', 'grid': raw}, terminal=True)
    grid = spec['watch']['snapshot']['grid']
    assert len(grid['cells']) == 2
    assert grid['cells'][0]['group'] == 'tower'  # legacy worker key
    assert grid['cells'][1]['state'] == 'pending'
    assert grid['groups'] == ['tower'] and grid['inventory'] == 'verified'
    assert spec['watch']['terminal']


def test_self_update_route_defers_restart(tmp_path, monkeypatch):
    """A titlebar click (defer_restart) must not auto-restart; programmatic keeps it."""
    from api import web_chat_api as wca
    from api.device_workers import platform as plat
    from tests.auth.test_http_authz import _auth_client, LAN

    captured = {}
    monkeypatch.setattr(
        plat, "submit_self_update",
        lambda **kw: (captured.clear() or captured.update(kw) or {"success": True}),
    )
    ctx = _auth_client(tmp_path, monkeypatch)
    ctx["client"].set_cookie("session_token", ctx["token"])

    res = ctx["client"].post(
        "/api/workers/self-update",
        json={"target": "laptop", "defer_restart": True},
        environ_base=LAN,
    )
    assert res.status_code == 200, res.get_json()
    assert captured["restart_electron"] is False
    assert captured["restart_daemon"] is False

    res = ctx["client"].post(
        "/api/workers/self-update", json={"target": "laptop"}, environ_base=LAN
    )
    assert res.status_code == 200, res.get_json()
    assert captured["restart_electron"] is True
    assert captured["restart_daemon"] is True
