"""Blender render farm: shard a frame range across workers, then watch and heal the batch.

``submit_blender_shards`` queues ``blender_render`` chunks sharing one
``batch_id`` (work-steal by default: small untargeted chunks that idle workers
claim next). ``batch_status`` summarises a batch, ``gap_fill_batch`` re-queues
only frames missing on disk, and ``write_batch_watch`` writes the job-watch
status (overall + per-worker bars, frame grid) and heals a finished batch that
still has holes.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from api.device_workers.platform import list_workers, submit_job
from api.device_workers.store import get_store
from mesh_packs.blender.render import _count_frames_in_range, _list_frames_in_range, _missing_frames


def shard_frame_ranges(
    frame_start: int, frame_end: int, *, worker_count: int
) -> List[Tuple[int, int]]:
    """Equal-count split across N workers (pinned affinity mode)."""
    fs = int(frame_start)
    fe = int(frame_end)
    n = max(1, int(worker_count))
    total = fe - fs + 1
    if total <= 0:
        return []
    n = min(n, total)
    base = total // n
    rem = total % n
    out: List[Tuple[int, int]] = []
    cur = fs
    for i in range(n):
        span = base + (1 if i < rem else 0)
        end = cur + span - 1
        out.append((cur, end))
        cur = end + 1
    return out


def auto_chunk_size(
    total_frames: int,
    worker_count: int,
    *,
    min_size: int = 1,
    max_size: int = 8,
) -> int:
    """Pick a steal-friendly chunk size (generic — not engine-specific).

    Targets ~8 chunks per worker so a slow peer cannot strand a large sticky
    range. Clamped to [min_size, max_size]; callers pass ``chunk_size`` when
    they know unit cost.
    """
    total = max(0, int(total_frames))
    if total <= 0:
        return 1
    wc = max(1, int(worker_count))
    target_chunks = max(wc * 8, wc + 1)
    size = max(int(min_size), (total + target_chunks - 1) // target_chunks)
    return min(int(max_size), size, total)


def chunk_frame_ranges(
    frame_start: int, frame_end: int, *, chunk_size: int
) -> List[Tuple[int, int]]:
    """Split a frame range into fixed-size chunks for work-stealing queues."""
    fs = int(frame_start)
    fe = int(frame_end)
    size = max(1, int(chunk_size))
    if fe < fs:
        return []
    out: List[Tuple[int, int]] = []
    cur = fs
    while cur <= fe:
        end = min(cur + size - 1, fe)
        out.append((cur, end))
        cur = end + 1
    return out


def pick_blender_workers(
    workers: List[Dict[str, Any]],
    *,
    prefer_remote: bool = True,
    self_worker_id: str = "",
) -> List[Dict[str, Any]]:
    """Online workers advertising blender; prefer remote / non-interactive."""
    candidates: List[Dict[str, Any]] = []
    for w in workers:
        if not w.get("online"):
            continue
        caps = w.get("capabilities") if isinstance(w.get("capabilities"), dict) else {}
        if not caps.get("blender"):
            continue
        candidates.append(w)

    def sort_key(w: Dict[str, Any]) -> Tuple[int, int, float]:
        is_self = 1 if str(w.get("worker_id") or "") == self_worker_id or w.get("is_self") else 0
        interactive = 1 if str(w.get("interactive_priority") or "") == "high" else 0
        load = w.get("load") if isinstance(w.get("load"), dict) else {}
        gpu = float(load.get("gpu_pct") or 0)
        # prefer remote (is_self=0), non-interactive, lower GPU load
        remote_penalty = is_self if prefer_remote else 0
        return (remote_penalty, interactive, gpu)

    candidates.sort(key=sort_key)
    return candidates


def submit_blender_shards(
    *,
    blend_file: str,
    output_dir: str,
    frame_start: int,
    frame_end: int,
    engine: str = "",
    blender_bin: str = "",
    submitted_by: str = "platform",
    prefer_remote: bool = True,
    max_shards: int = 8,
    dry_run: bool = False,
    distribution: str = "work_steal",
    chunk_size: int = 0,
    batch_id: str = "",
) -> Dict[str, Any]:
    """Enqueue blender_render work across online blender-capable workers.

    distribution:
      - work_steal (default): small untargeted chunks; idle workers claim next
      - pinned: equal frame counts pinned to specific workers (legacy)
    """
    import uuid

    if frame_end < frame_start:
        return {"success": False, "error": "frame_end must be >= frame_start"}
    listing = list_workers(online_only=True)
    workers = listing.get("workers") or []
    targets = pick_blender_workers(
        workers,
        prefer_remote=prefer_remote,
        self_worker_id=str(listing.get("self_worker_id") or ""),
    )
    if not targets:
        return {
            "success": False,
            "error": "no online workers with capabilities.blender",
            "workers_seen": len(workers),
            "hint": "Blender must be installed (Program Files or PATH); restart worker/daemon to refresh ads",
        }

    mode = (distribution or "work_steal").strip().lower().replace("-", "_")
    if mode in ("steal", "chunks", "chunk", "dynamic"):
        mode = "work_steal"
    if mode not in ("work_steal", "pinned"):
        return {
            "success": False,
            "error": f"unknown distribution={distribution!r} (use work_steal|pinned)",
        }

    total = int(frame_end) - int(frame_start) + 1
    bid = (batch_id or "").strip() or uuid.uuid4().hex[:12]
    reexpanded = False
    explicit_chunk = int(chunk_size or 0) > 0
    if mode == "work_steal":
        size = int(chunk_size) if int(chunk_size or 0) > 0 else auto_chunk_size(
            total, len(targets)
        )
        # Prefer many small units over silent sticky growth. Explicit chunk_size
        # never re-expands; auto may raise the cap so long ranges stay stealable.
        max_chunks = max(int(max_shards) * 32, len(targets) * 16, 64)
        ranges = chunk_frame_ranges(frame_start, frame_end, chunk_size=size)
        if len(ranges) > max_chunks and not explicit_chunk:
            # Re-chunk larger so we stay under max_chunks (last resort).
            size = max(1, (total + max_chunks - 1) // max_chunks)
            ranges = chunk_frame_ranges(frame_start, frame_end, chunk_size=size)
            reexpanded = True
        elif len(ranges) > max_chunks and explicit_chunk:
            # Keep explicit size; allow more jobs than the soft cap.
            pass
    else:
        size = 0
        ranges = shard_frame_ranges(
            frame_start,
            frame_end,
            worker_count=min(len(targets), max(1, int(max_shards))),
        )

    if not ranges:
        return {"success": False, "error": "empty frame range"}

    jobs = []
    for i, (fs, fe) in enumerate(ranges):
        params: Dict[str, Any] = {
            "blend_file": blend_file,
            "output_dir": output_dir,
            "frame_start": fs,
            "frame_end": fe,
            "batch_id": bid,
            "chunk_index": i,
            "chunk_count": len(ranges),
            "distribution": mode,
        }
        if engine:
            params["engine"] = engine
        if blender_bin:
            params["blender_bin"] = blender_bin
        if dry_run:
            params["dry_run"] = True
        # Earlier chunks slightly higher priority so the queue drains in order
        # while still allowing steal of later chunks once workers free up.
        priority = 60 + max(0, 20 - i)
        target_id = None
        if mode == "pinned":
            target_id = str(targets[i % len(targets)]["worker_id"])
        res = submit_job(
            job_type="blender_render",
            params=params,
            requirements={"blender": True},
            target_worker_id=target_id,
            submitted_by=submitted_by,
            priority=priority,
        )
        if not res.get("success"):
            return {
                "success": False,
                "error": res.get("error") or "submit failed",
                "jobs_submitted": jobs,
                "batch_id": bid,
            }
        jobs.append(res["job"])
    return {
        "success": True,
        "batch_id": bid,
        "distribution": mode,
        "chunk_size": size if mode == "work_steal" else None,
        "chunk_reexpanded": bool(reexpanded) if mode == "work_steal" else False,
        "shard_count": len(jobs),
        "targets": [t["worker_id"] for t in targets],
        "eligible_workers": [t["worker_id"] for t in targets],
        "jobs": jobs,
        "dry_run": dry_run,
    }


def batch_status(batch_id: str) -> Dict[str, Any]:
    """Summarize all mesh jobs sharing params.batch_id."""
    bid = (batch_id or "").strip()
    if not bid:
        return {"success": False, "error": "batch_id required"}
    store = get_store()
    store.reclaim_expired()
    jobs = store.list_batch_jobs(bid)
    matched = [
        j
        for j in jobs
        if isinstance(j.get("params"), dict)
        and str(j["params"].get("batch_id") or "") == bid
    ]
    matched.sort(key=lambda j: int((j.get("params") or {}).get("chunk_index") or 0))
    by_status: Dict[str, int] = {}
    by_worker: Dict[str, Dict[str, Any]] = {}
    frame_times: List[Dict[str, Any]] = []
    for j in matched:
        st = str(j.get("status") or "?")
        by_status[st] = by_status.get(st, 0) + 1
        wid = str(j.get("claimed_by") or j.get("target_worker_id") or "unclaimed")
        slot = by_worker.setdefault(
            wid, {"chunks": 0, "frames": 0, "elapsed_seconds": 0.0, "statuses": {}}
        )
        slot["chunks"] += 1
        slot["statuses"][st] = slot["statuses"].get(st, 0) + 1
        params = j.get("params") or {}
        result = j.get("result") if isinstance(j.get("result"), dict) else {}
        try:
            fs = int(params.get("frame_start") or 0)
            fe = int(params.get("frame_end") or fs)
            slot["frames"] += max(0, fe - fs + 1)
        except (TypeError, ValueError):
            pass
        if isinstance(result.get("elapsed_seconds"), (int, float)):
            slot["elapsed_seconds"] = round(
                float(slot["elapsed_seconds"]) + float(result["elapsed_seconds"]), 2
            )
        if isinstance(result.get("sec_per_frame"), (int, float)):
            slot.setdefault("sec_per_frame_samples", []).append(
                float(result["sec_per_frame"])
            )
        for ft in result.get("frame_times") or []:
            if isinstance(ft, dict):
                frame_times.append(ft)
    terminal = {"succeeded", "failed", "cancelled"}
    pending = sum(1 for j in matched if str(j.get("status") or "") not in terminal)
    return {
        "success": True,
        "batch_id": bid,
        "job_count": len(matched),
        "pending": pending,
        "done": pending == 0 and bool(matched),
        "by_status": by_status,
        "by_worker": by_worker,
        "frame_times_sample": frame_times[-40:],
        "jobs": matched,
        "workers": store.list_workers(),
    }


def gap_fill_batch(
    batch_id: str,
    *,
    chunk_size: int = 1,
    submitted_by: str = "gap-fill",
    dry_run: bool = False,
) -> Dict[str, Any]:
    """Enqueue stealable jobs for durable units still missing from a batch.

    Scans ``output_dir`` (from any job in the batch) for ``frame_*`` files across
    the union of all chunk spans, then submits work_steal chunks for gaps.
    Generic idea: durable unit inventory → only missing units re-queued.
    """

    status = batch_status(batch_id)
    if not status.get("success"):
        return status
    jobs = status.get("jobs") or []
    if not jobs:
        return {"success": False, "error": "no jobs for batch", "batch_id": batch_id}

    # Prefer a job that still has blend/output params.
    template = None
    overall_start = None
    overall_end = None
    for j in jobs:
        params = j.get("params") if isinstance(j.get("params"), dict) else {}
        if not params.get("blend_file") or not params.get("output_dir"):
            continue
        template = params
        fs, fe = _job_frame_span(j)
        if fe < fs:
            continue
        overall_start = fs if overall_start is None else min(overall_start, fs)
        overall_end = fe if overall_end is None else max(overall_end, fe)
    if template is None or overall_start is None or overall_end is None:
        return {
            "success": False,
            "error": "batch jobs missing blend_file/output_dir/frame range",
            "batch_id": batch_id,
        }

    out_dir = str(template.get("output_dir") or "").strip()
    from pathlib import Path

    out_path = Path(out_dir)
    present = _list_frames_in_range(out_path, int(overall_start), int(overall_end))
    missing = _missing_frames(int(overall_start), int(overall_end), present)
    if not missing:
        return {
            "success": True,
            "batch_id": batch_id,
            "missing_count": 0,
            "jobs_submitted": [],
            "message": "no missing frames",
        }

    # Skip ranges already queued/running/claimed to avoid duplicate work.
    active_spans = []
    for j in jobs:
        st = str(j.get("status") or "")
        if st not in ("queued", "claimed", "running"):
            continue
        fs, fe = _job_frame_span(j)
        if fe >= fs:
            active_spans.append((fs, fe))

    def _covered(frame: int) -> bool:
        for a, b in active_spans:
            if a <= frame <= b:
                return True
        return False

    still_missing = [f for f in missing if not _covered(f)]
    if not still_missing:
        return {
            "success": True,
            "batch_id": batch_id,
            "missing_count": len(missing),
            "jobs_submitted": [],
            "message": "missing frames already covered by active jobs",
        }

    size = max(1, int(chunk_size or 1))
    # Build contiguous ranges from still_missing, then chunk.
    ranges: List[tuple] = []
    run_start = still_missing[0]
    prev = still_missing[0]
    for f in still_missing[1:]:
        if int(f) == prev + 1:
            prev = int(f)
            continue
        ranges.extend(chunk_frame_ranges(run_start, prev, chunk_size=size))
        run_start = int(f)
        prev = int(f)
    ranges.extend(chunk_frame_ranges(run_start, prev, chunk_size=size))

    if dry_run:
        return {
            "success": True,
            "batch_id": batch_id,
            "dry_run": True,
            "missing_count": len(still_missing),
            "ranges": [{"frame_start": a, "frame_end": b} for a, b in ranges],
        }

    submitted = []
    for i, (fs, fe) in enumerate(ranges):
        params = {
            "blend_file": template.get("blend_file"),
            "output_dir": template.get("output_dir"),
            "frame_start": fs,
            "frame_end": fe,
            "batch_id": batch_id,
            "chunk_index": 10000 + i,
            "chunk_count": len(ranges),
            "distribution": "work_steal",
            "gap_fill": True,
        }
        if template.get("engine"):
            params["engine"] = template.get("engine")
        if template.get("blender_bin"):
            params["blender_bin"] = template.get("blender_bin")
        res = submit_job(
            job_type="blender_render",
            params=params,
            requirements={"blender": True},
            submitted_by=submitted_by,
            priority=80,
        )
        if not res.get("success"):
            return {
                "success": False,
                "error": res.get("error") or "gap-fill submit failed",
                "batch_id": batch_id,
                "jobs_submitted": submitted,
                "missing_count": len(still_missing),
            }
        submitted.append(res.get("job"))

    return {
        "success": True,
        "batch_id": batch_id,
        "missing_count": len(still_missing),
        "shard_count": len(submitted),
        "chunk_size": size,
        "jobs_submitted": submitted,
    }


def _job_frame_span(job: Dict[str, Any]) -> tuple[int, int]:
    params = job.get("params") if isinstance(job.get("params"), dict) else {}
    try:
        fs = int(params.get("frame_start") or 0)
        fe = int(params.get("frame_end") or fs)
    except (TypeError, ValueError):
        return 0, -1
    if fe < fs:
        return 0, -1
    return fs, fe


def build_batch_watch_bars(
    summary: Dict[str, Any],
    *,
    label_prefix: str = "Mesh bake",
) -> Dict[str, Any]:
    """Build job_watch fields (percent/label/bars/state) from a batch_status summary.

    Always returns overall ``kind:primary`` plus one ``kind:worker`` bar per claimed
    worker (skips ``unclaimed``). Frame counts prefer on-disk ``frame_*`` files when
    ``output_dir`` is readable; otherwise uses succeeded chunk spans.
    """
    from pathlib import Path


    jobs = [j for j in (summary.get("jobs") or []) if isinstance(j, dict)]
    if not jobs:
        return {
            "success": False,
            "error": "no jobs in batch",
            "state": "running",
            "percent": None,  # no shards yet: nothing measured (indeterminate bar)
            "label": f"{label_prefix} — waiting for shards",
            "bars": [
                {
                    "id": "overall",
                    "label": "Overall",
                    "percent": None,
                    "kind": "primary",
                    "detail": "0/0",
                }
            ],
        }

    out_dir = ""
    frame_lo: Optional[int] = None
    frame_hi: Optional[int] = None
    for j in jobs:
        params = j.get("params") if isinstance(j.get("params"), dict) else {}
        if not out_dir:
            out_dir = str(params.get("output_dir") or "").strip()
        fs, fe = _job_frame_span(j)
        if fe < fs:
            continue
        frame_lo = fs if frame_lo is None else min(frame_lo, fs)
        frame_hi = fe if frame_hi is None else max(frame_hi, fe)

    total = 0
    if frame_lo is not None and frame_hi is not None and frame_hi >= frame_lo:
        total = frame_hi - frame_lo + 1

    out_path = Path(out_dir) if out_dir else None
    disk_ok = bool(out_path and out_path.is_dir())

    def frames_in_span(fs: int, fe: int) -> int:
        if fe < fs:
            return 0
        if disk_ok and out_path is not None:
            return int(_count_frames_in_range(out_path, fs, fe))
        return 0

    done_overall = (
        frames_in_span(frame_lo, frame_hi)
        if frame_lo is not None and frame_hi is not None
        else 0
    )
    if not disk_ok:
        # Union spans: a retry/gap-fill must never count the same frame twice.
        spans = sorted(_job_frame_span(j) for j in jobs if j.get("status") == "succeeded")
        done_overall = 0
        end = None
        for fs, fe in spans:
            if fe < fs:
                continue
            start = fs if end is None else max(fs, end + 1)
            done_overall += max(0, fe - start + 1)
            end = fe if end is None else max(end, fe)

    pct = min(100, round(100 * done_overall / total)) if total else 0
    n_ok = sum(1 for j in jobs if j.get("status") == "succeeded")
    n_fail = sum(1 for j in jobs if j.get("status") == "failed")
    n_run = sum(1 for j in jobs if j.get("status") in ("claimed", "running"))
    # attempts increments on each claim; first claim is not a reallocation.
    reallocations = 0
    chunks_reallocated = 0
    for j in jobs:
        try:
            attempts = max(0, int(j.get("attempts") or 0))
        except (TypeError, ValueError):
            attempts = 0
        extra = max(0, attempts - 1)
        if extra:
            reallocations += extra
            chunks_reallocated += 1
    realloc_note = ""
    if reallocations:
        realloc_note = (
            f", {reallocations} chunk realloc"
            f"{'s' if reallocations != 1 else ''}"
            f" ({chunks_reallocated} chunk"
            f"{'s' if chunks_reallocated != 1 else ''})"
        )
    label = (
        f"{label_prefix} — {done_overall}/{total or '?'} frames "
        f"({n_ok}/{len(jobs)} shards done, {n_run} active, {n_fail} failed"
        f"{realloc_note})"
    )

    overall_detail = f"{done_overall}/{total}" if total else f"{done_overall}"
    if reallocations:
        overall_detail = (
            f"{overall_detail} · {reallocations} realloc"
            f"{'s' if reallocations != 1 else ''}"
        )

    bars: List[Dict[str, Any]] = [
        {
            "id": "overall",
            "label": "Overall",
            "percent": pct,
            "kind": "primary",
            "detail": overall_detail,
        }
    ]

    # Group jobs by claimed worker (skip queue).
    by_wid: Dict[str, List[Dict[str, Any]]] = {}
    for j in jobs:
        wid = str(j.get("claimed_by") or j.get("target_worker_id") or "").strip()
        if not wid or wid == "unclaimed":
            continue
        by_wid.setdefault(wid, []).append(j)

    worker_gpus = {str(w.get("worker_id")): str((w.get("capabilities") or {}).get("blender_gpu") or "")
                   for w in summary.get("workers", [])}
    for wid in sorted(by_wid.keys()):
        wjobs = by_wid[wid]
        assigned = 0
        written = 0
        ok_chunks = 0
        for j in wjobs:
            fs, fe = _job_frame_span(j)
            if fe < fs:
                continue
            span = fe - fs + 1
            assigned += span
            st = str(j.get("status") or "")
            if st == "succeeded":
                ok_chunks += 1
                written += span if not disk_ok else frames_in_span(fs, fe)
            elif st in ("claimed", "running", "failed"):
                written += frames_in_span(fs, fe) if disk_ok else 0
            else:
                written += frames_in_span(fs, fe) if disk_ok else 0
        written = min(written, assigned) if assigned else written
        wpct = min(100, round(100 * written / assigned)) if assigned else 0
        bars.append(
            {
                "id": wid[:64],
                "label": (wid + (" · " + worker_gpus[wid] if worker_gpus.get(wid) else ""))[:120],
                "percent": wpct,
                "kind": "worker",
                "detail": f"{written}/{assigned} · {ok_chunks}/{len(wjobs)} chunks",
            }
        )

    state = "running"
    if n_fail and (n_ok + n_fail) >= len(jobs):
        state = "failed"
        label = label + " — shard failures"
    elif len(jobs) > 0 and n_ok >= len(jobs) and n_fail == 0:
        state = "done"
        pct = 100 if total and done_overall >= total else pct
        bars[0]["percent"] = pct
        label = f"{label_prefix} done — {done_overall}/{total or '?'} frames"
        if reallocations:
            label += (
                f" ({reallocations} chunk realloc"
                f"{'s' if reallocations != 1 else ''})"
            )

    if state == "done" and total and done_overall < total:
        state = "failed"
        label = f"{label_prefix} incomplete — {done_overall}/{total} frames"
    if all(j.get("status") in ("succeeded", "failed", "cancelled") for j in jobs) and state == "running":
        state = "failed"
        label += " — cancelled shards"

    return {
        "success": True,
        "batch_id": str(summary.get("batch_id") or ""),
        "state": state,
        "percent": pct,
        "label": label,
        "bars": bars,
        "frames_done": done_overall,
        "frames_total": total,
        "output_dir": out_dir,
        "chunk_reallocations": reallocations,
        "chunks_reallocated": chunks_reallocated,
    }


def write_batch_watch(
    batch_id: str,
    *,
    watch_id: str = "",
    label_prefix: str = "Mesh bake",
    auto_gap_fill: bool = True,
) -> Dict[str, Any]:
    """Write ``/output/<watch_id>-status.json`` with overall + per-worker bars.

    When ``auto_gap_fill`` and the batch looks failed/incomplete with durable
    missing frames, enqueue stealable gap-fill jobs so the farm self-heals.
    """
    from api.job_watch import write_status

    summary = batch_status(batch_id)
    if not summary.get("success"):
        return summary
    built = build_batch_watch_bars(summary, label_prefix=label_prefix)
    if not built.get("success") and not built.get("bars"):
        return built

    gap = None
    state = str(built.get("state") or "running")
    pending = int(summary.get("pending") or 0)
    # Heal when no active work remains but frames are still missing.
    if auto_gap_fill and pending == 0 and state in ("failed", "done"):
        try:
            pct = int(built.get("percent") or 0)
        except (TypeError, ValueError):
            pct = 0
        if pct < 100 or state == "failed":
            gap = gap_fill_batch(batch_id, chunk_size=1, submitted_by="batch-watch")
            if gap.get("success") and int(gap.get("shard_count") or 0) > 0:
                summary = batch_status(batch_id)
                built = build_batch_watch_bars(summary, label_prefix=label_prefix)
                state = str(built.get("state") or "running")

    wid = (watch_id or batch_id or "mesh-batch").strip()
    from mesh_packs.blender.render_results import reconcile
    try:
        render_result = reconcile(batch_id)
    except Exception as exc:
        render_result = {"success": False, "state": "output_unavailable", "error": str(exc)}
    path = write_status(
        wid,
        state=state,
        percent=built.get("percent"),  # None while no shard has reported
        label=str(built.get("label") or ""),
        bars=built.get("bars"),
        extra={
            "batch_id": str(summary.get("batch_id") or batch_id),
            "gap_fill": gap,
            "render_result": render_result,
        },
        grid=build_batch_frame_grid(summary) if _frame_grid_enabled() else None,
    )
    return {
        **built,
        "watch_id": wid,
        "status_path": str(path),
        "job_count": summary.get("job_count"),
        "pending": summary.get("pending"),
        "by_worker": summary.get("by_worker"),
        "gap_fill": gap,
        "render_result": render_result,
    }


def _frame_grid_enabled() -> bool:
    from api.job_watch import grid_enabled
    return grid_enabled()


def build_batch_frame_grid(summary: Dict[str, Any]) -> Dict[str, Any]:
    """Frame-range producer for the generic watch ``grid`` (see action-forms.md).

    Bounded presentation snapshot; durable inventory wins over shard status.

    Missing remote files cannot be verified: succeeded spans are explicitly
    labelled reported rather than pretending the coordinator inspected them.
    Completion ownership requires a single first-attempt claim or frame timing
    evidence. Reclaimed chunks can contain output from an earlier worker.
    """
    from api.job_watch import GRID_MAX_CELLS

    jobs = [j for j in summary.get("jobs", []) if isinstance(j, dict)]
    spans = [(j, *_job_frame_span(j)) for j in jobs]
    spans = [(j, a, b) for j, a, b in spans if b >= a]
    if not spans:
        return {"unit": "frame", "cells": [], "total": 0, "groups": []}
    lo, hi = min(a for _, a, _ in spans), max(b for _, _, b in spans)
    out = next((str((j.get("params") or {}).get("output_dir") or "") for j, _, _ in spans
                if (j.get("params") or {}).get("output_dir")), "")
    disk_ok = bool(out and Path(out).is_dir())
    present = set(_list_frames_in_range(Path(out), lo, hi)) if disk_ok else set()
    cells = []
    for frame in range(lo, min(hi + 1, lo + GRID_MAX_CELLS)):
        covering = [j for j, a, b in spans if a <= frame <= b]
        active = [j for j in covering if j.get("status") in ("claimed", "running")]
        queued = [j for j in covering if j.get("status") == "queued"]
        succeeded = [j for j in covering if j.get("status") == "succeeded"]
        complete = frame in present if disk_ok else bool(succeeded)
        owners = set()
        if complete:
            for j in covering:
                wid = str(j.get("claimed_by") or "")
                timings = (j.get("result") or {}).get("frame_times") or []
                evidence = any(isinstance(t, dict) and t.get("frame") == frame for t in timings)
                if wid and (evidence or (len(covering) == 1 and int(j.get("attempts") or 0) <= 1)):
                    owners.add(wid)
            state = "completed"
            wid = next(iter(owners)) if len(owners) == 1 else ""
        else:
            state = ("running" if active else "pending" if queued else
                     "failed" if any(j.get("status") == "failed" for j in covering) else
                     "cancelled" if any(j.get("status") == "cancelled" for j in covering) else "missing")
            wid = str(active[0].get("claimed_by") or "") if len(active) == 1 else ""
        cells.append({"key": frame, "state": state, "group": wid,
                      "marked": any((j.get("params") or {}).get("gap_fill") for j in covering)})
    workers = sorted({str(j.get("claimed_by")) for j in jobs if j.get("claimed_by")})
    return {"unit": "frame", "title": "Frame map", "marked_label": "gap-fill",
            "cells": cells, "total": hi - lo + 1, "omitted": max(0, hi - lo + 1 - len(cells)),
            "inventory": "verified" if disk_ok else "reported", "groups": workers}
