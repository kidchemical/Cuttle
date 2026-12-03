"""Agent-agnostic device-workers platform verbs (host-side).

Used by CLI / action YAML (project `.cuttle/actions`, global `.cuttle_global/actions`) —
not Cursor-specific. Any harness invokes the same contract via Context Compiler
→ cuttle-workers.md → these verbs.
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from api.device_workers.config import device_workers_enabled, heartbeat_stale_seconds, worker_id
from api.device_workers.executor import RUN_ONLY_TYPES, validate_job_submission
from api.device_workers.store import get_store


def list_workers(*, online_only: bool = False) -> Dict[str, Any]:
    if not device_workers_enabled():
        return {
            "success": True,
            "enabled": False,
            "workers": [],
            "self_worker_id": "",
            "online_remote": 0,
        }
    from api.device_workers.capabilities import (
        cuttle_git_rev as local_cuttle_git_rev,
        cuttle_version as local_cuttle_version,
        git_branch as local_git_branch,
        git_revs_differ,
    )

    store = get_store()
    self_id = worker_id()
    workers = store.list_workers(stale_after=float(heartbeat_stale_seconds()))
    online_remote = 0
    out: List[Dict[str, Any]] = []
    local_ver = local_cuttle_version()
    local_rev = local_cuttle_git_rev()
    local_branch = local_git_branch()
    for w in workers:
        is_self = str(w.get("worker_id") or "") == self_id
        w = dict(w)
        w["is_self"] = is_self
        meta = w.get("meta") if isinstance(w.get("meta"), dict) else {}
        peer_rev = str(meta.get("cuttle_git_rev") or w.get("cuttle_git_rev") or "").strip()
        if is_self:
            if not w.get("cuttle_version") and local_ver:
                w["cuttle_version"] = local_ver
            if not peer_rev and local_rev:
                peer_rev = local_rev
                meta = {**meta, "cuttle_git_rev": local_rev}
                w["meta"] = meta
        w["cuttle_git_rev"] = peer_rev
        peer_ver = str(w.get("cuttle_version") or "").strip()
        ver_mismatch = bool(
            (not is_self)
            and local_ver
            and peer_ver
            and peer_ver != local_ver
        )
        caps = w.get("capabilities") if isinstance(w.get("capabilities"), dict) else {}
        # Missing git rev on an updatable Client = pre-rev sidecar / not yet
        # pulled — treat as behind so Update shows after a Host push even when
        # electron/package.json was not bumped.
        rev_mismatch = bool(
            (not is_self)
            and local_rev
            and (
                (peer_rev and git_revs_differ(local_rev, peer_rev))
                or (
                    (not peer_rev)
                    and bool(caps.get("cuttle_self_update"))
                    and bool(w.get("online"))
                )
            )
        )
        w["version_mismatch"] = ver_mismatch
        w["git_mismatch"] = rev_mismatch
        boot_rev = str(meta.get("boot_git_rev") or w.get("boot_git_rev") or "").strip()
        w["boot_git_rev"] = boot_rev
        # Tracking branch/upstream (advertised by the worker heartbeat). A Client
        # on a different branch than the Host can never fast-forward to the
        # Host's rev — Update would no-op forever. Surface it so Devices shows
        # *why* instead of a silent success.
        peer_branch = str(meta.get("git_branch") or w.get("git_branch") or "").strip()
        peer_upstream = str(meta.get("git_upstream") or w.get("git_upstream") or "").strip()
        w["git_branch"] = peer_branch
        w["git_upstream"] = peer_upstream
        w["wrong_branch"] = bool(
            (not is_self) and local_branch and peer_branch and peer_branch != local_branch
        )
        w["update_source"] = str(
            meta.get("update_source") or w.get("update_source") or "official"
        ).strip().lower() or "official"
        # Disk rev is what the worker advertises as cuttle_git_rev; boot is the
        # rev loaded into the live claim loop. Differ ⇒ stale process (CH-000478).
        stale_process = bool(
            boot_rev and peer_rev and git_revs_differ(boot_rev, peer_rev)
        )
        w["stale_process"] = stale_process
        w["needs_update"] = bool(
            (ver_mismatch or rev_mismatch or stale_process) and w.get("online")
        )
        if w.get("online") and not is_self:
            online_remote += 1
        if online_only and not w.get("online"):
            continue
        out.append(w)

    # Stable display order: host (self) always #1, then by first-seen registration
    # time (then worker_id). Do NOT sort by last_seen — that reshuffles the table
    # on every heartbeat poll.
    def _slot_key(w: Dict[str, Any]) -> tuple:
        is_self = 0 if w.get("is_self") else 1
        try:
            reg = float(w.get("registered_at") or 0)
        except (TypeError, ValueError):
            reg = 0.0
        return (is_self, reg, str(w.get("worker_id") or "").lower())

    out.sort(key=_slot_key)
    for i, w in enumerate(out, start=1):
        w["slot"] = i

    return {
        "success": True,
        "enabled": True,
        "workers": out,
        "self_worker_id": self_id,
        "host_cuttle_version": local_ver,
        "host_git_rev": local_rev,
        "host_git_branch": local_branch,
        "online_remote": online_remote,
        "online_total": sum(1 for w in out if w.get("online")),
        "outdated_workers": [
            str(w.get("worker_id") or "")
            for w in out
            if w.get("needs_update")
        ],
    }


def remove_worker(
    worker_id_arg: str,
    *,
    revoke_enroll: bool = True,
) -> Dict[str, Any]:
    """Remove a registered device from the mesh registry (UI / agents).

    Refuses the live host worker id (it would just reappear on the next
    heartbeat). Offline smoke-test junk and Clients are fair game.
    """
    if not device_workers_enabled():
        return {"success": False, "error": "device workers disabled"}
    wid = (worker_id_arg or "").strip()
    if not wid:
        return {"success": False, "error": "worker_id required"}
    self_id = (worker_id() or "").strip()
    if self_id and wid.lower() == self_id.lower():
        return {
            "success": False,
            "error": "cannot remove the host worker",
            "worker_id": wid,
        }
    try:
        result = get_store().remove_worker(wid, revoke_enroll=revoke_enroll)
    except ValueError as e:
        return {"success": False, "error": str(e)}
    if not result.get("found"):
        return {
            "success": False,
            "error": "worker not found",
            "worker_id": wid,
        }
    return {
        "success": True,
        "worker_id": wid,
        "removed": bool(result.get("removed")),
        "enroll_revoked": bool(result.get("enroll_revoked")),
    }


def submit_job(
    *,
    job_type: str,
    params: Optional[Dict[str, Any]] = None,
    requirements: Optional[Dict[str, Any]] = None,
    target_worker_id: Optional[str] = None,
    submitted_by: Optional[str] = None,
    priority: int = 50,
    ttl_seconds: Optional[float] = None,
    expires_at: Optional[float] = None,
    max_attempts: Optional[int] = None,
) -> Dict[str, Any]:
    if not device_workers_enabled():
        return {"success": False, "error": "device workers disabled"}
    params = params if isinstance(params, dict) else {}
    from api.device_workers.executor import _normalize_job_type

    job_type = _normalize_job_type(job_type)
    if job_type in RUN_ONLY_TYPES:
        return {"success": False, "error": f"{job_type} jobs run only from an approved run card: use run-plan"}
    ok, err = validate_job_submission(job_type, params)
    if not ok:
        return {"success": False, "error": err}
    job = get_store().submit_job(
        job_type=job_type,
        params=params,
        requirements=requirements if isinstance(requirements, dict) else {},
        target_worker_id=target_worker_id,
        submitted_by=submitted_by or "platform",
        priority=priority,
        ttl_seconds=ttl_seconds,
        expires_at=expires_at,
        max_attempts=max_attempts,
    )
    return {"success": True, "job": job}


def get_job(job_id: str) -> Dict[str, Any]:
    job = get_store().get_job(job_id)
    if not job:
        return {"success": False, "error": "not found"}
    return {"success": True, "job": job}


def list_jobs(*, status: Optional[str] = None, limit: int = 40) -> Dict[str, Any]:
    get_store().reclaim_expired()
    jobs = get_store().list_jobs(status=status, limit=limit)
    return {"success": True, "jobs": jobs}


def cancel_job(job_id: str, *, reason: str = "cancelled") -> Dict[str, Any]:
    job = get_store().cancel_job(job_id, reason=reason)
    if not job:
        return {"success": False, "error": "not found or not cancellable"}
    return {"success": True, "job": job}


def wait_jobs(
    job_ids: List[str],
    *,
    timeout_seconds: float = 600,
    poll_seconds: float = 2,
) -> Dict[str, Any]:
    ids = [str(j).strip() for j in job_ids if str(j).strip()]
    if not ids:
        return {"success": False, "error": "job_ids required"}
    deadline = time.time() + max(1.0, float(timeout_seconds))
    poll = max(0.5, float(poll_seconds))
    store = get_store()
    terminal = {"succeeded", "failed", "cancelled"}
    results: Dict[str, Any] = {}
    while time.time() < deadline:
        store.reclaim_expired()
        pending = []
        for jid in ids:
            job = store.get_job(jid)
            if not job:
                results[jid] = {"id": jid, "status": "missing"}
                continue
            results[jid] = job
            if str(job.get("status") or "") not in terminal:
                pending.append(jid)
        if not pending:
            all_ok = all(
                str((results.get(j) or {}).get("status") or "") == "succeeded" for j in ids
            )
            return {
                "success": all_ok,
                "done": True,
                "jobs": [results[j] for j in ids],
            }
        time.sleep(poll)
    return {
        "success": False,
        "done": False,
        "error": "timeout",
        "jobs": [results.get(j) for j in ids],
    }


def dumps(obj: Any) -> str:
    return json.dumps(obj, indent=2, default=str, ensure_ascii=False)


def submit_self_update(
    *,
    target_worker_id: str,
    repo: str = "",
    restart_electron: bool = True,
    restart_daemon: bool = True,
    submitted_by: str = "platform",
    host: str = "",
    update_source: str = "official",
) -> Dict[str, Any]:
    """Enqueue cuttle_self_update on a Client worker (preservation checks + fast-forward, then relaunch).

    Embeds the Host's current updater scripts so Clients still on an old
    checkout run the latest updater even before git pull succeeds.
    ``update_source`` selects the channel: ``official`` (configured upstream /
    git remote) or ``host`` (this Host's served git bundle — Scenario B).
    """
    target = get_store().get_worker(target_worker_id) or {}
    caps = target.get("capabilities") if isinstance(target.get("capabilities"), dict) else {}
    if caps.get("install") == "packaged":
        # No worker can claim it (no cuttle_self_update): say what works instead.
        return {
            "success": False,
            "error": f"{target_worker_id} runs the installed Cuttle app, which has no git "
                     "checkout to update: run the release installer (Cuttle-X.Y.Z-x64.exe) there.",
        }
    source = str(update_source or "official").strip().lower()
    if source not in ("official", "host"):
        source = "official"
    params: Dict[str, Any] = {
        "restart_electron": bool(restart_electron),
        "restart_daemon": bool(restart_daemon),
        "update_source": source,
    }
    if repo:
        params["repo"] = repo
    if (host or "").strip():
        params["host"] = host.strip()
    # Deliver all three files as one contract. Missing/empty Host files refuse
    # submission rather than falling back to an old Client lifecycle script.
    scripts_dir = Path(__file__).resolve().parents[3] / ".cuttle_global" / "scripts"
    # This Host's pinned TLS SPKI, embedded into the delivered helper so the
    # Client can reach us over HTTPS even when its own config has no pin. The
    # pin is public (a cert fingerprint), not a secret.
    host_pin = ""
    try:
        from api.tls_cert import current_fingerprint

        host_pin = str((current_fingerprint() or {}).get("spki_sha256") or "")
    except Exception:
        host_pin = ""
    if host_pin:
        params["host_spki"] = host_pin
    for name, key in (
        ("client-self-update.ps1", "script_text"),
        ("client-self-update.sh", "script_text_posix"),
        ("client-update-checkout.py", "checkout_helper_text"),
    ):
        text = (scripts_dir / name).read_text(encoding="utf-8")
        if not text.strip():
            raise RuntimeError(f"self-update delivery file is empty: {name}")
        if name == "client-update-checkout.py" and host_pin:
            text = text.replace('EMBEDDED_HOST_SPKI = ""', f'EMBEDDED_HOST_SPKI = {host_pin!r}')
        if name == "client-update-checkout.py" and source == "host":
            # Heads this Host already delivered here: a Client still on one may
            # follow a rewound/rewritten Host branch (old head kept in a backup ref).
            delivered = tuple(get_store().host_delivered_heads(target_worker_id))
            text = text.replace(
                "EMBEDDED_HOST_DELIVERED_HEADS: tuple = ()",
                f"EMBEDDED_HOST_DELIVERED_HEADS: tuple = {delivered!r}",
            )
        params[key] = text
    params["script_name"] = "client-self-update.ps1"
    params["script_name_posix"] = "client-self-update.sh"
    return submit_job(
        job_type="cuttle_self_update",
        params=params,
        requirements={"cuttle_self_update": True},
        target_worker_id=target_worker_id,
        submitted_by=submitted_by,
        priority=80,
    )


def probe_worker(worker_id: str, *, timeout_seconds: float = 20) -> Dict[str, Any]:
    """Submit a targeted ping and measure time until success (mesh latency proxy)."""
    wid = (worker_id or "").strip()
    if not wid:
        return {"success": False, "error": "worker_id required"}
    if not device_workers_enabled():
        return {"success": False, "error": "device workers disabled"}
    t0 = time.time()
    submitted = submit_job(
        job_type="ping",
        params={"echo": "probe", "t0": t0},
        target_worker_id=wid,
        submitted_by="probe",
        priority=100,
    )
    if not submitted.get("success"):
        return submitted
    job = submitted["job"]
    jid = str(job.get("id") or "")
    deadline = t0 + max(3.0, float(timeout_seconds))
    store = get_store()
    while time.time() < deadline:
        store.reclaim_expired()
        cur = store.get_job(jid)
        if not cur:
            break
        st = str(cur.get("status") or "")
        if st == "succeeded":
            rtt_ms = round((time.time() - t0) * 1000.0, 1)
            store.patch_worker_meta(
                wid,
                {
                    "last_rtt_ms": rtt_ms,
                    "last_rtt_at": time.time(),
                    "last_rtt_job_id": jid,
                },
            )
            return {
                "success": True,
                "worker_id": wid,
                "rtt_ms": rtt_ms,
                "job_id": jid,
                "job": cur,
            }
        if st in ("failed", "cancelled"):
            return {
                "success": False,
                "error": cur.get("error") or st,
                "worker_id": wid,
                "job_id": jid,
                "job": cur,
            }
        time.sleep(0.35)
    return {
        "success": False,
        "error": "probe timeout (worker may be slow to claim — check poll interval)",
        "worker_id": wid,
        "job_id": jid,
    }
