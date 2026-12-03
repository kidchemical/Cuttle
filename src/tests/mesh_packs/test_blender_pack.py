"""Blender mesh pack: render jobs, the frame-sharding farm, batch watch and profiles."""

from __future__ import annotations

from pathlib import Path

import pytest

from mesh_packs.blender import farm


@pytest.fixture(autouse=True)
def blender_pack(monkeypatch):
    monkeypatch.setenv("CUTTLE_MESH_PACKS", "blender")


@pytest.fixture()
def worker_db(tmp_path, monkeypatch):
    db = tmp_path / "device_workers.db"
    monkeypatch.setenv("CUTTLE_DEVICE_WORKERS_DB", str(db))
    monkeypatch.setenv("CUTTLE_DEVICE_WORKERS_ENABLED", "1")
    monkeypatch.delenv("CUTTLE_DEVICE_WORKERS_TOKEN", raising=False)
    import api.device_workers.store as store_mod

    store_mod._store = None
    yield store_mod.get_store()
    store_mod._store = None


def test_cancel_and_plan_and_blender_validate(worker_db, monkeypatch):
    monkeypatch.setattr(
        "api.device_workers.routes.device_workers_enabled", lambda: True
    )
    monkeypatch.setattr("api.device_workers.routes.get_store", lambda: worker_db)
    monkeypatch.setattr(
        "api.device_workers.platform.get_store", lambda: worker_db
    )
    monkeypatch.setattr(
        "api.device_workers.platform.device_workers_enabled", lambda: True
    )
    monkeypatch.setattr(
        "api.device_workers.platform.worker_id", lambda: "kcstower"
    )
    monkeypatch.setattr(
        "api.device_workers.routes.require_ui_operator",
        lambda: ({"id": 1, "username": "test-owner", "auth_provider": "local"}, None),
    )

    from api.device_workers.routes import workers_bp
    from flask import Flask

    app = Flask(__name__)
    app.register_blueprint(workers_bp)
    client = app.test_client()

    job = worker_db.submit_job(job_type="ping", params={"echo": "x"}, submitted_by="t")
    r = client.post(f"/api/workers/jobs/{job['id']}/cancel", json={"reason": "test"})
    assert r.status_code == 200
    assert r.get_json()["job"]["status"] == "cancelled"

    worker_db.upsert_worker(
        worker_id="worker-a",
        hostname="WORKER-A",
        capabilities={"blender": True, "filesystem": True},
    )
    # Force online via fresh last_seen (upsert already now)
    r2 = client.post(
        "/api/workers/plan",
        json={"message": "use workers to render this blender scene"},
    )
    assert r2.status_code == 200
    plan = r2.get_json()
    assert plan["classification"]["mesh"] is True
    assert plan["classification"]["kind"] == "blender_render"

    from api.device_workers.executor import validate_job_submission

    ok, err = validate_job_submission(
        "blender_render",
        {
            "blend_file": r"C:\Users\x\Desktop\a.blend",
            "output_dir": r"C:\Users\x\Desktop\out",
            "frame_start": 1,
            "frame_end": 10,
        },
    )
    assert ok, err

    from mesh_packs.blender.farm import shard_frame_ranges

    assert shard_frame_ranges(1, 5, worker_count=2) == [(1, 3), (4, 5)]


def test_blender_dry_run_and_discovery(tmp_path, monkeypatch):
    from api.device_workers import executor as ex
    from mesh_packs.blender.render import find_blender_executable

    # Discovery should not crash when Program Files missing in CI
    found = find_blender_executable()
    assert found is None or Path(found).is_file()

    blend = tmp_path / "a.blend"
    blend.write_bytes(b"BLENDER")
    out = tmp_path / "out"
    monkeypatch.setattr(ex, "allowed_path_prefixes", lambda: [str(tmp_path)])
    from mesh_packs.blender import render

    monkeypatch.setattr(
        render,
        "_resolve_blender",
        lambda hint="": r"C:\fake\blender.exe",
    )
    result = ex.execute_job(
        {
            "type": "blender_render",
            "params": {
                "blend_file": str(blend),
                "output_dir": str(out),
                "frame_start": 1,
                "frame_end": 3,
                "dry_run": True,
            },
        }
    )
    assert result["ok"] is True
    assert result["dry_run"] is True
    assert result["frame_start"] == 1
    assert result["frame_end"] == 3
    assert "-a" in result["cmd"]


def test_shard_frame_ranges():
    from mesh_packs.blender.farm import (
        auto_chunk_size,
        chunk_frame_ranges,
        shard_frame_ranges,
    )

    assert shard_frame_ranges(1, 4, worker_count=2) == [(1, 2), (3, 4)]
    assert shard_frame_ranges(1, 5, worker_count=2) == [(1, 3), (4, 5)]
    assert shard_frame_ranges(10, 10, worker_count=3) == [(10, 10)]
    assert chunk_frame_ranges(1, 10, chunk_size=4) == [(1, 4), (5, 8), (9, 10)]
    assert chunk_frame_ranges(1, 3, chunk_size=10) == [(1, 3)]
    # Steal-friendly defaults: clamp ≤8, ~8 chunks/worker target.
    assert auto_chunk_size(206, 2) == 8
    assert auto_chunk_size(8, 2, min_size=4, max_size=24) == 4
    assert auto_chunk_size(263, 2) == 8
    assert auto_chunk_size(10, 2) == 1


def test_count_frames_in_range(tmp_path):
    from mesh_packs.blender.render import _count_frames_in_range

    out = tmp_path / "out"
    out.mkdir()
    (out / "frame_0001.png").write_bytes(b"a")
    (out / "frame_0104.png").write_bytes(b"b")
    (out / "frame_0206.png").write_bytes(b"c")
    (out / "readme.txt").write_text("x", encoding="utf-8")
    assert _count_frames_in_range(out, 1, 103) == 1
    assert _count_frames_in_range(out, 104, 206) == 2


def test_work_steal_blender_shards_untargeted(tmp_path, monkeypatch):
    from api.device_workers import platform as plat
    from api.device_workers.store import DeviceWorkerStore

    db = DeviceWorkerStore(tmp_path / "dw.db")
    now = __import__("time").time()
    for wid in ("kcslaptop", "kcstower"):
        db.upsert_worker(
            worker_id=wid,
            hostname=wid,
            capabilities={"blender": True, "filesystem": True},
            load={"gpu_pct": 0},
        )
        # Force online: patch last_seen via SQL is already now from upsert
    monkeypatch.setattr(plat, "device_workers_enabled", lambda: True)
    monkeypatch.setattr(plat, "get_store", lambda: db)
    monkeypatch.setattr(farm, "get_store", lambda: db)
    monkeypatch.setattr(
        farm,
        "list_workers",
        lambda online_only=False: {
            "success": True,
            "workers": [
                {
                    "worker_id": "kcslaptop",
                    "online": True,
                    "is_self": False,
                    "capabilities": {"blender": True},
                    "interactive_priority": "low",
                    "load": {},
                },
                {
                    "worker_id": "kcstower",
                    "online": True,
                    "is_self": True,
                    "capabilities": {"blender": True},
                    "interactive_priority": "low",
                    "load": {},
                },
            ],
            "self_worker_id": "kcstower",
        },
    )
    # Bypass path validation for submit
    monkeypatch.setattr(
        plat,
        "validate_job_submission",
        lambda job_type, params: (True, ""),
    )
    result = farm.submit_blender_shards(
        blend_file=r"G:\fake\a.blend",
        output_dir=r"G:\fake\out",
        frame_start=1,
        frame_end=50,
        chunk_size=10,
        distribution="work_steal",
        dry_run=True,
    )
    assert result["success"], result
    assert result["distribution"] == "work_steal"
    assert result["shard_count"] == 5
    assert result["batch_id"]
    jobs = result["jobs"]
    assert all(j.get("target_worker_id") in (None, "") for j in jobs)
    assert jobs[0]["params"]["frame_start"] == 1
    assert jobs[0]["params"]["frame_end"] == 10
    assert jobs[-1]["params"]["frame_end"] == 50
    # Either worker can claim first untargeted chunk
    claimed = db.claim_jobs(
        worker_id="kcslaptop", capabilities={"blender": True}, limit=1
    )
    assert len(claimed) == 1
    assert claimed[0]["params"]["frame_start"] == 1


def test_render_profile_ewma(tmp_path):
    from mesh_packs.blender.profiles import maybe_record_job_result
    from api.device_workers.store import DeviceWorkerStore

    db = DeviceWorkerStore(tmp_path / "dw.db")
    db.upsert_worker(worker_id="worker-a", hostname="worker-a", capabilities={"blender": True})
    job = {
        "type": "blender_render",
        "status": "succeeded",
        "params": {"engine": "BLENDER_EEVEE_NEXT", "frame_start": 1, "frame_end": 10},
        "result": {
            "ok": True,
            "sec_per_frame": 2.0,
            "frame_start": 1,
            "frame_end": 10,
            "elapsed_seconds": 20,
        },
    }
    maybe_record_job_result(db, "worker-a", job)
    w = db.get_worker("worker-a")
    assert w["meta"]["render_profile"]["eevee"]["ewma_spf"] == 2.0
    job["result"]["sec_per_frame"] = 1.0
    maybe_record_job_result(db, "worker-a", job)
    w = db.get_worker("worker-a")
    ewma = w["meta"]["render_profile"]["eevee"]["ewma_spf"]
    assert 1.0 < ewma < 2.0
    assert w["meta"]["render_profile"]["eevee"]["samples"] == 2


def test_build_batch_watch_bars_overall_and_workers(tmp_path):
    from mesh_packs.blender.farm import build_batch_watch_bars

    out = tmp_path / "frames"
    out.mkdir()
    for n in (1, 2, 3, 11, 12):
        (out / f"frame_{n:04d}.png").write_bytes(b"x")

    summary = {
        "success": True,
        "batch_id": "demo",
        "jobs": [
            {
                "status": "succeeded",
                "claimed_by": "kcstower",
                "params": {
                    "output_dir": str(out),
                    "frame_start": 1,
                    "frame_end": 10,
                    "batch_id": "demo",
                },
            },
            {
                "status": "running",
                "claimed_by": "kcslaptop",
                "params": {
                    "output_dir": str(out),
                    "frame_start": 11,
                    "frame_end": 20,
                    "batch_id": "demo",
                },
            },
            {
                "status": "queued",
                "params": {
                    "output_dir": str(out),
                    "frame_start": 21,
                    "frame_end": 30,
                    "batch_id": "demo",
                },
            },
        ],
    }
    built = build_batch_watch_bars(summary, label_prefix="Demo bake")
    assert built["success"]
    assert built["frames_total"] == 30
    assert built["frames_done"] == 5
    bars = built["bars"]
    assert bars[0]["kind"] == "primary"
    assert bars[0]["id"] == "overall"
    kinds = {b["id"]: b for b in bars[1:]}
    assert "kcstower" in kinds and kinds["kcstower"]["kind"] == "worker"
    assert "kcslaptop" in kinds and kinds["kcslaptop"]["kind"] == "worker"
    assert "unclaimed" not in kinds
    assert kinds["kcslaptop"]["detail"].startswith("2/")
    assert built.get("chunk_reallocations") == 0


def test_build_batch_watch_bars_counts_chunk_reallocations():
    from mesh_packs.blender.farm import build_batch_watch_bars

    summary = {
        "success": True,
        "batch_id": "demo",
        "jobs": [
            {
                "status": "succeeded",
                "claimed_by": "kcstower",
                "attempts": 1,
                "params": {
                    "output_dir": r"G:\missing",
                    "frame_start": 1,
                    "frame_end": 10,
                    "batch_id": "demo",
                },
            },
            {
                "status": "running",
                "claimed_by": "kcslaptop",
                "attempts": 3,
                "params": {
                    "output_dir": r"G:\missing",
                    "frame_start": 11,
                    "frame_end": 20,
                    "batch_id": "demo",
                },
            },
            {
                "status": "queued",
                "attempts": 2,
                "params": {
                    "output_dir": r"G:\missing",
                    "frame_start": 21,
                    "frame_end": 30,
                    "batch_id": "demo",
                },
            },
        ],
    }
    built = build_batch_watch_bars(summary)
    # attempts 3 → 2 reallocs; attempts 2 → 1 realloc; total 3
    assert built["chunk_reallocations"] == 3
    assert built["chunks_reallocated"] == 2
    assert "3 reallocs" in built["bars"][0]["detail"]
    assert "3 chunk reallocs" in built["label"]


def test_gap_fill_batch_missing_frames(tmp_path, worker_db, monkeypatch):
    import api.device_workers.platform as plat

    monkeypatch.setattr(plat, "get_store", lambda: worker_db)
    monkeypatch.setattr(farm, "get_store", lambda: worker_db)
    out = tmp_path / "frames"
    out.mkdir()
    # Pretend frames 1 and 2 landed; 3-5 missing
    (out / "frame_0001.png").write_bytes(b"x")
    (out / "frame_0002.png").write_bytes(b"x")

    worker_db.upsert_worker(
        worker_id="gpu",
        capabilities={"blender": True},
    )
    worker_db.submit_job(
        job_type="blender_render",
        params={
            "blend_file": str(tmp_path / "a.blend"),
            "output_dir": str(out),
            "frame_start": 1,
            "frame_end": 5,
            "batch_id": "gap-demo",
            "chunk_index": 0,
        },
        requirements={"blender": True},
        submitted_by="test",
    )
    jobs = worker_db.list_jobs(limit=10)
    jid = jobs[0]["id"]
    claimed = worker_db.claim_jobs(
        worker_id="gpu",
        capabilities={"blender": True},
        limit=1,
        lease_seconds=60,
    )
    assert claimed
    worker_db.fail_job(jid, "gpu", error="timeout", retry=False)

    monkeypatch.setattr(
        "api.device_workers.executor.path_allowed", lambda *a, **k: True
    )

    dry = farm.gap_fill_batch("gap-demo", chunk_size=1, dry_run=True)
    assert dry["success"]
    assert dry["missing_count"] == 3
    assert len(dry["ranges"]) == 3

    live = farm.gap_fill_batch("gap-demo", chunk_size=1, submitted_by="test")
    assert live["success"]
    assert live["shard_count"] == 3
    queued = [j for j in worker_db.list_jobs(limit=50) if j["status"] == "queued"]
    assert len(queued) >= 3


def test_frame_grid_inventory_retry_and_missing_output(tmp_path):
    from mesh_packs.blender.farm import build_batch_frame_grid, build_batch_watch_bars
    out = tmp_path / 'frames'
    out.mkdir()
    (out / 'frame_0001.png').write_bytes(b'x')
    original = {'status': 'succeeded', 'claimed_by': 'tower', 'attempts': 1,
                'params': {'output_dir': str(out), 'frame_start': 1, 'frame_end': 3}}
    gap = {'status': 'running', 'claimed_by': 'laptop', 'attempts': 1,
           'params': {'output_dir': str(out), 'frame_start': 2, 'frame_end': 2, 'gap_fill': True}}
    summary = {'jobs': [original, gap]}
    grid = build_batch_frame_grid(summary)
    assert [(c['state'], c['group']) for c in grid['cells']] == [
        ('completed', 'tower'), ('running', 'laptop'), ('missing', '')]
    assert grid['cells'][1]['marked']
    assert (grid['unit'], grid['marked_label']) == ('frame', 'gap-fill')
    assert grid['inventory'] == 'verified'
    incomplete = build_batch_watch_bars({'jobs': [original]})
    assert incomplete['state'] == 'failed'
    assert incomplete['percent'] == 33
    original['attempts'] = 2
    assert build_batch_frame_grid({'jobs': [original]})['cells'][0]['group'] == ''
    original['result'] = {'frame_times': [{'frame': 1, 'seconds': 2}]}
    assert build_batch_frame_grid({'jobs': [original]})['cells'][0]['group'] == 'tower'


def test_frame_grid_remote_and_bound(tmp_path):
    from mesh_packs.blender.farm import build_batch_frame_grid, build_batch_watch_bars
    job = {'status': 'succeeded', 'claimed_by': 'tower',
           'params': {'output_dir': str(tmp_path / 'absent'), 'frame_start': 1, 'frame_end': 3000}}
    grid = build_batch_frame_grid({'jobs': [job, dict(job)]})
    assert len(grid['cells']) == 2048
    assert grid['omitted'] == 952
    assert grid['total'] == 3000
    assert grid['inventory'] == 'reported'
    assert grid['cells'][0]['state'] == 'completed'
    assert grid['cells'][0]['group'] == ''  # overlapping claims are ambiguous
    built = build_batch_watch_bars({'jobs': [job, dict(job)]})
    assert built['frames_done'] == 3000
    assert built['frames_total'] == 3000


def test_batch_inventory_exceeds_recent_job_limit(worker_db):
    from mesh_packs.blender.farm import batch_status
    for n in range(205):
        worker_db.submit_job(job_type='blender_render', params={
            'batch_id': 'large', 'frame_start': n + 1, 'frame_end': n + 1})
    worker_db.submit_job(job_type='blender_render', params={'batch_id': 'other'})
    assert len(worker_db.list_jobs(limit=200)) == 200
    summary = batch_status('large')
    assert summary['job_count'] == 205
    assert summary['pending'] == 205


def test_batch_watch_grid_flag_and_payload(tmp_path, monkeypatch):
    from api import job_watch
    import json
    summary = {'success': True, 'batch_id': 'grid', 'pending': 1, 'jobs': [
        {'status': 'queued', 'params': {'frame_start': 1, 'frame_end': 2}}]}
    monkeypatch.setattr(farm, 'batch_status', lambda _: summary)
    monkeypatch.setattr(job_watch, 'output_dir', lambda: tmp_path)
    monkeypatch.setattr(farm, '_frame_grid_enabled', lambda: False)
    farm.write_batch_watch('grid')
    assert 'grid' not in json.loads((tmp_path / 'grid-status.json').read_text(encoding="utf-8"))
    monkeypatch.setattr(farm, '_frame_grid_enabled', lambda: True)
    monkeypatch.setattr(job_watch, 'grid_enabled', lambda: True)
    farm.write_batch_watch('grid')
    payload = json.loads((tmp_path / 'grid-status.json').read_text(encoding="utf-8"))
    assert payload['bars'][0]['id'] == 'overall'
    assert len(payload['grid']['cells']) == 2


def test_render_jobs_bring_their_own_timeouts():
    from api.device_workers.job_policy import default_max_attempts, resolve_timeouts

    assert resolve_timeouts(job_type="blender_render", units=4) == (45 * 60, 24 * 3600, "units")
    assert default_max_attempts("blender_render") == 5


def test_farm_routes_answer_only_while_the_pack_is_on(monkeypatch):
    from flask import Flask

    from api.device_workers.routes import workers_bp
    from mesh_packs.blender import routes

    monkeypatch.setattr(routes, "require_ui_operator", lambda: ({"id": 1}, None))
    monkeypatch.setattr(farm, "batch_status", lambda batch_id: {"success": True, "batch_id": batch_id})
    app = Flask(__name__)
    app.register_blueprint(workers_bp)
    client = app.test_client()
    assert client.get("/api/workers/jobs/batch/b1").get_json() == {"success": True, "batch_id": "b1"}
    monkeypatch.setenv("CUTTLE_MESH_PACKS", "")
    assert client.get("/api/workers/jobs/batch/b1").status_code == 404
