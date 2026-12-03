"""Device worker poll loop — local (in-process store) or remote coordinator HTTP."""

from __future__ import annotations

import functools
import logging
import threading
import time
import uuid
from typing import Any, Callable, Optional

from api.device_workers.capabilities import (
    collect_capabilities,
    process_stale,
    reload_device_workers_modules,
)
from api.device_workers.config import (
    coordinator_base_url,
    device_workers_enabled,
    interactive_priority,
    lease_seconds,
    poll_seconds,
    worker_id,
)

log = logging.getLogger("cuttle.device_workers")


def _ads() -> dict:
    return collect_capabilities(interactive_priority=interactive_priority())


# One id per worker process (a hot reload keeps it, a restart does not). The host
# requeues what a previous process had claimed as soon as it sees a new one.
_WORKER_RUN = uuid.uuid4().hex


def _meta_from_ads(ads: dict) -> dict:
    meta = {"worker_run": _WORKER_RUN}
    ver = str(ads.get("cuttle_version") or "").strip()
    rev = str(ads.get("cuttle_git_rev") or "").strip()
    boot = str(ads.get("boot_git_rev") or "").strip()
    if ver:
        meta["cuttle_version"] = ver
    if rev:
        meta["cuttle_git_rev"] = rev
    if boot:
        meta["boot_git_rev"] = boot
    caps = ads.get("capabilities") if isinstance(ads.get("capabilities"), dict) else {}
    if caps.get("install") == "packaged":
        # The host merges meta: clear a rev left by an earlier checkout run of
        # this worker id, or the host keeps comparing it (needs_update forever).
        meta["cuttle_git_rev"] = ""
        meta["boot_git_rev"] = ""
    if ads.get("boot_at"):
        try:
            meta["boot_at"] = float(ads["boot_at"])
        except (TypeError, ValueError):
            pass
    if ads.get("stale_process"):
        meta["stale_process"] = True
    return meta


def _maybe_reload_stale_code() -> None:
    """If disk checkout moved under this process, hot-reload execution modules."""
    try:
        if not process_stale():
            return
    except Exception:
        return
    log.warning(
        "device worker code on disk is newer than boot — reloading modules"
    )
    try:
        result = reload_device_workers_modules()
        if result.get("ok"):
            log.info(
                "device worker modules reloaded boot=%s reloaded=%s",
                result.get("boot_git_rev"),
                result.get("reloaded"),
            )
        else:
            log.warning("device worker reload incomplete: %s", result)
    except Exception:
        log.exception("device worker reload failed")


def _local_register(store: Any, ads: dict) -> None:
    store.upsert_worker(
        worker_id=worker_id(),
        hostname=ads.get("hostname") or "",
        os_name=ads.get("os") or "",
        capabilities=ads.get("capabilities") or {},
        storage=ads.get("storage") or {},
        load=ads.get("load") or {},
        interactive_priority=ads.get("interactive_priority") or "low",
        ac_power=ads.get("ac_power"),
        meta=_meta_from_ads(ads),
    )


def _run_one(
    job: dict,
    *,
    complete,
    fail,
    heartbeat,
    lease_seconds: int = 600,
    auth_token: Optional[str] = None,
    telemetry: Optional[Callable[[], Any]] = None,
) -> None:
    """Execute one job while refreshing the claim lease in the background.

    ``telemetry`` re-registers the worker's load (RAM, VRAM, processes) on the
    same pulse, so admission, plans and the run card see this machine as it is
    while the job runs, not as it was when the job was claimed.

    Long jobs (renders, builds) exceed the default lease (10m).
    Heartbeats carry optional progress so soft idle timeouts and Jobs UI can
    see durable unit advancement.
    """
    # Bind late so hot-reload after git pull picks up new executor code.
    from api.device_workers import executor as executor_mod

    jid = job.get("id")
    stop = threading.Event()
    # Set when the host refuses a heartbeat: the job was cancelled (Jobs page, a
    # watch card's Stop) or reclaimed. Executors poll ``_cancelled`` and stop.
    cancelled = threading.Event()
    progress_lock = threading.Lock()
    latest_progress: dict = {}

    def _beat(progress: Optional[dict] = None) -> None:
        if heartbeat(jid, progress=progress) is False:
            if not cancelled.is_set():
                log.warning("job %s no longer claimed by this worker — stopping it", jid)
            cancelled.set()

    def _on_progress(snap: Any) -> None:
        try:
            payload = snap.as_dict() if hasattr(snap, "as_dict") else dict(snap or {})
        except Exception:
            return
        with progress_lock:
            latest_progress.clear()
            latest_progress.update(payload)
        try:
            _beat(payload)
        except Exception:
            log.debug("job %s progress heartbeat failed", jid, exc_info=True)

    def _pulse() -> None:
        # Often enough that a cancel lands within ~15 s; well inside the lease.
        interval = max(5.0, min(15.0, float(lease_seconds) * 0.4))
        while not stop.wait(interval):
            try:
                with progress_lock:
                    prog = dict(latest_progress) if latest_progress else None
                _beat(prog)
            except Exception:
                log.debug("job %s heartbeat failed", jid, exc_info=True)
            if telemetry is not None:
                try:
                    telemetry()
                except Exception:
                    log.debug("job %s telemetry refresh failed", jid, exc_info=True)

    # Inject progress callback for executors that support it (not serialized).
    params = dict(job.get("params") or {})
    params["_on_progress"] = _on_progress
    params["_cancelled"] = cancelled.is_set
    params["_job_id"] = str(jid or "")
    job_exec = dict(job)
    job_exec["params"] = params

    try:
        _beat()
        pulse = threading.Thread(
            target=_pulse, name=f"job-lease-{jid}", daemon=True
        )
        pulse.start()
        try:
            result = executor_mod.execute_job(job_exec, auth_token=auth_token)
        finally:
            stop.set()
            pulse.join(timeout=5)
        complete(jid, result)
        log.info("job %s succeeded type=%s", jid, job.get("type"))
    except executor_mod.WorkloadStillRunning as e:
        stop.set()
        fail(jid, error=str(e), retry=e.retry, keep_hold=True)
        log.warning("job %s ended but its workload may still run; keeping its reservation: %s", jid, e)
    except executor_mod.PartialRetryError as e:
        stop.set()
        fail(
            jid,
            error=str(e),
            retry=True,
            params_update=e.params_update,
            partial_result=e.partial_result,
        )
        log.warning("job %s partial retry: %s", jid, e)
    except executor_mod.JobExecError as e:
        stop.set()
        fail(jid, error=str(e), retry=False)
        log.warning("job %s permanent fail: %s", jid, e)
    except Exception as e:
        stop.set()
        fail(jid, error=str(e), retry=True)
        log.warning("job %s retryable fail: %s", jid, e)


def _release_ended(jobs: list, release: Callable[[str], Any]) -> None:
    """Stop the workloads of ended jobs this worker still holds, then release each hold."""
    from api.device_workers import executor as executor_mod

    for job in jobs:
        jid = str(job.get("id") or "")
        try:
            stopped = executor_mod.stop_workload(job)
        except Exception:
            log.warning("stopping ended job %s failed; keeping its reservation", jid, exc_info=True)
            continue
        if not stopped:
            log.warning("ended job %s is still running here; keeping its reservation", jid)
            continue
        try:
            release(jid)
            log.info("released reservation of ended job %s", jid)
        except Exception:
            log.warning("release of job %s failed; retrying next tick", jid, exc_info=True)


def _claim_caps(ads: dict) -> dict:
    """Capabilities for a claim: agent turns only while a slot is free."""
    caps = dict(ads.get("capabilities") or {})
    storage = ads.get("storage") or {}
    if isinstance(storage, dict):
        caps = {**caps, "storage": storage}
    if caps.get("agent_exec"):
        try:
            from api.exec_nodes import node as exec_node

            caps["agent_exec"] = exec_node.slots_free()
        except Exception:
            caps["agent_exec"] = False
    return caps


def _run_claimed(job: dict, run: Callable[[], None]) -> None:
    """Agent turns run beside the loop (they can take an hour); the rest inline."""
    if str(job.get("type") or "") == "agent_turn":
        from api.exec_nodes import node as exec_node

        exec_node.start(str(job.get("id") or ""), run)
    else:
        run()


def _touched(job_id: str, ok: bool) -> bool:
    """Host-side store write landed: refresh its run's watch card (api.device_workers.run_watch)."""
    if ok:
        from api.device_workers import run_watch

        run_watch.touch(job_id)
    return ok


def run_local_worker_loop(*, should_continue: Callable[[], bool]) -> None:
    """Host-side worker: registers into the local SQLite store and claims jobs."""
    for _ in range(10):
        if not should_continue():
            return
        time.sleep(0.5)

    if not device_workers_enabled():
        print("[DAEMON] Device workers disabled")
        log.info("device workers disabled")
        return

    from api.device_workers.store import get_store

    store = get_store()
    wid = worker_id()
    local_token = store.ensure_local_worker_token(wid)
    poll = poll_seconds()
    lease = lease_seconds()
    print(f"[DAEMON] Device worker local loop worker_id={wid} poll={poll}s")
    log.info("local device worker started id=%s", wid)

    while should_continue():
        try:
            _maybe_reload_stale_code()
            ads = _ads()
            _local_register(store, ads)
            _release_ended(store.held_after_end(wid), lambda jid: _touched(jid, store.release_hold(jid, wid)))
            caps = _claim_caps(ads)
            jobs = store.claim_jobs(
                worker_id=wid,
                capabilities=caps,
                limit=1,
                lease_seconds=lease,
            )
            for job in jobs:
                _run_claimed(job, functools.partial(
                    _run_one,
                    job,
                    complete=lambda jid, result: _touched(jid, store.complete_job(jid, wid, result=result)),
                    fail=lambda jid, error, retry, params_update=None, partial_result=None, keep_hold=False: _touched(
                        jid, store.fail_job(
                            jid,
                            wid,
                            error=error,
                            retry=retry,
                            params_update=params_update,
                            partial_result=partial_result,
                            keep_hold=keep_hold,
                        )),
                    heartbeat=lambda jid, progress=None: _touched(jid, store.heartbeat_job(
                        jid, wid, lease_seconds=lease, progress=progress
                    )),
                    lease_seconds=lease,
                    auth_token=local_token,
                    telemetry=lambda: _local_register(store, _ads()),
                ))
        except Exception as e:
            log.warning("local worker tick error: %s", e)
            print(f"[DAEMON] Device worker error: {e}")

        for _ in range(poll):
            if not should_continue():
                return
            time.sleep(1)


def _register_payload(wid: str, ads: dict) -> dict:
    return {
        "worker_id": wid,
        "hostname": ads.get("hostname"),
        "os": ads.get("os"),
        "capabilities": ads.get("capabilities"),
        "storage": ads.get("storage"),
        "load": ads.get("load"),
        "interactive_priority": ads.get("interactive_priority"),
        "ac_power": ads.get("ac_power"),
        "meta": _meta_from_ads(ads),
    }


def run_remote_worker_loop(
    *,
    should_continue: Callable[[], bool],
    base_url: Optional[str] = None,
) -> None:
    """Sidecar worker: HTTP register/claim against a coordinator Flask."""
    from api.device_workers import packs
    from api.device_workers.client import DeviceWorkerClient

    url = (base_url or coordinator_base_url()).rstrip("/")
    if not url:
        raise RuntimeError("CUTTLE_DEVICE_WORKERS_COORDINATOR_URL / coordinator_url required")

    for _ in range(5):
        if not should_continue():
            return
        time.sleep(0.5)

    client = DeviceWorkerClient(base_url=url)
    remote_token = client.token
    poll = poll_seconds()
    print(f"[WORKER] Device worker → {url} id={client.worker_id} poll={poll}s")
    log.info("remote device worker started url=%s id=%s", url, client.worker_id)

    while should_continue():
        try:
            _maybe_reload_stale_code()
            ads = _ads()
            registered = client.register(_register_payload(client.worker_id, ads))
            if isinstance(registered, dict) and "mesh_packs" in registered:
                # The Host's enabled mesh packs (api.device_workers.packs); next ads include them.
                packs.set_announced(registered.get("mesh_packs"))
            caps = _claim_caps(ads)
            jobs = client.claim(limit=1, capabilities=caps)
            _release_ended(client.release, client.release_job)
            lease = lease_seconds()
            for job in jobs:
                _run_claimed(job, functools.partial(
                    _run_one,
                    job,
                    complete=lambda jid, result: client.complete(jid, result),
                    fail=lambda jid, error, retry, params_update=None, partial_result=None, keep_hold=False: client.fail(
                        jid,
                        error=error,
                        retry=retry,
                        params_update=params_update,
                        partial_result=partial_result,
                        keep_hold=keep_hold,
                    ),
                    heartbeat=lambda jid, progress=None: client.job_heartbeat(
                        jid, progress=progress
                    ),
                    lease_seconds=lease,
                    auth_token=remote_token,
                    telemetry=lambda: client.register(_register_payload(client.worker_id, _ads())),
                ))
        except Exception as e:
            log.warning("remote worker tick error: %s", e)
            print(f"[WORKER] tick error: {e}")

        for _ in range(poll):
            if not should_continue():
                return
            time.sleep(1)
