"""Blender pack verbs for ``python -m api.device_workers.cli`` (farm batches)."""

from __future__ import annotations

import json
from typing import Any, Callable, Dict, Optional

from mesh_packs.blender import farm


def add_cli(sub: Any) -> Dict[str, Callable[..., Optional[Dict[str, Any]]]]:
    p_blend = sub.add_parser("blender-shard", help="Shard blender_render across workers")
    p_blend.add_argument("--blend-file", default="")
    p_blend.add_argument("--output-dir", default="")
    p_blend.add_argument("--frame-start", type=int, default=0)
    p_blend.add_argument("--frame-end", type=int, default=0)
    p_blend.add_argument("--engine", default="")
    p_blend.add_argument("--blender-bin", default="")
    p_blend.add_argument("--submitted-by", default="platform")
    p_blend.add_argument("--max-shards", type=int, default=8)
    p_blend.add_argument("--dry-run", action="store_true")
    p_blend.add_argument("--prefer-local", action="store_true", help="Prefer host over remote for shards")
    p_blend.add_argument(
        "--distribution",
        default="work_steal",
        help="work_steal (default, chunk queue) or pinned (equal ranges)",
    )
    p_blend.add_argument(
        "--chunk-size",
        type=int,
        default=0,
        help="Frames per stealable chunk (0=auto)",
    )
    p_blend.add_argument("--batch-id", default="", help="Optional batch id for grouping")

    p_batch = sub.add_parser("batch-status", help="Summarize a blender shard batch")
    p_batch.add_argument("--batch-id", default="")

    p_gap = sub.add_parser(
        "gap-fill",
        help="Enqueue stealable jobs for missing durable frames in a batch",
    )
    p_gap.add_argument("--batch-id", default="")
    p_gap.add_argument("--chunk-size", type=int, default=1)
    p_gap.add_argument("--submitted-by", default="gap-fill")
    p_gap.add_argument("--dry-run", action="store_true")

    p_bwatch = sub.add_parser(
        "batch-watch",
        help="Write job_watch status with overall + per-worker bars for a batch",
    )
    p_bwatch.add_argument("--batch-id", default="")
    p_bwatch.add_argument(
        "--id",
        dest="watch_id",
        default="",
        help="job_watch id (default: batch-id)",
    )
    p_bwatch.add_argument("--label-prefix", default="Mesh bake")
    p_bwatch.add_argument(
        "--loop",
        action="store_true",
        help="Poll until batch done/failed (or --max-hours)",
    )
    p_bwatch.add_argument("--interval", type=float, default=60)
    p_bwatch.add_argument("--max-hours", type=float, default=12)
    return {
        "blender-shard": _blender_shard,
        "batch-status": _batch_status,
        "gap-fill": _gap_fill,
        "batch-watch": _batch_watch,
    }


def _blender_shard(args: Any, env: Callable[..., Any]) -> Optional[Dict[str, Any]]:
    try:
        fs = int(args.frame_start or env("frame_start") or 1)
        fe = int(args.frame_end or env("frame_end") or fs)
    except (TypeError, ValueError):
        print(json.dumps({"success": False, "error": "bad frame range"}), flush=True)
        return None
    result = farm.submit_blender_shards(
        blend_file=str(args.blend_file or env("blend_file") or "").strip(),
        output_dir=str(args.output_dir or env("output_dir") or "").strip(),
        frame_start=fs,
        frame_end=fe,
        engine=str(args.engine or env("engine") or "").strip(),
        blender_bin=str(args.blender_bin or env("blender_bin") or "").strip(),
        submitted_by=str(args.submitted_by or env("submitted_by") or "platform"),
        max_shards=int(args.max_shards or env("max_shards") or 8),
        dry_run=bool(args.dry_run or env("dry_run")),
        prefer_remote=not bool(args.prefer_local or env("prefer_local")),
        distribution=str(
            args.distribution or env("distribution") or "work_steal"
        ).strip()
        or "work_steal",
        chunk_size=int(args.chunk_size or env("chunk_size") or 0),
        batch_id=str(args.batch_id or env("batch_id") or "").strip(),
    )
    return result


def _batch_status(args: Any, env: Callable[..., Any]) -> Optional[Dict[str, Any]]:
    bid = str(args.batch_id or env("batch_id") or "").strip()
    if not bid:
        print(json.dumps({"success": False, "error": "batch_id required"}), flush=True)
        return None
    result = farm.batch_status(bid)
    return result


def _gap_fill(args: Any, env: Callable[..., Any]) -> Optional[Dict[str, Any]]:
    bid = str(args.batch_id or env("batch_id") or "").strip()
    if not bid:
        print(json.dumps({"success": False, "error": "batch_id required"}), flush=True)
        return None
    result = farm.gap_fill_batch(
        bid,
        chunk_size=int(args.chunk_size or env("chunk_size") or 1),
        submitted_by=str(args.submitted_by or env("submitted_by") or "gap-fill"),
        dry_run=bool(args.dry_run or env("dry_run")),
    )
    return result


def _batch_watch(args: Any, env: Callable[..., Any]) -> Optional[Dict[str, Any]]:
    bid = str(args.batch_id or env("batch_id") or "").strip()
    if not bid:
        print(json.dumps({"success": False, "error": "batch_id required"}), flush=True)
        return None
    watch_id = str(args.watch_id or env("watch_id") or env("id") or bid).strip()
    label_prefix = str(
        args.label_prefix or env("label_prefix") or "Mesh bake"
    ).strip() or "Mesh bake"
    do_loop = bool(args.loop or env("loop"))
    try:
        interval = float(args.interval or env("interval") or 60)
    except (TypeError, ValueError):
        interval = 60.0
    try:
        max_hours = float(args.max_hours or env("max_hours") or 12)
    except (TypeError, ValueError):
        max_hours = 12.0
    if not do_loop:
        result = farm.write_batch_watch(
            bid, watch_id=watch_id, label_prefix=label_prefix
        )
    else:
        import time

        deadline = time.time() + max(60.0, max_hours * 3600.0)
        result = farm.write_batch_watch(
            bid, watch_id=watch_id, label_prefix=label_prefix
        )
        while (
            result.get("success")
            and str(result.get("state") or "") == "running"
            and time.time() < deadline
        ):
            time.sleep(max(5.0, interval))
            result = farm.write_batch_watch(
                bid, watch_id=watch_id, label_prefix=label_prefix
            )
        if (
            result.get("success")
            and str(result.get("state") or "") == "running"
            and time.time() >= deadline
        ):
            from api.job_watch import write_status

            write_status(
                watch_id,
                state="failed",
                percent=result.get("percent"),
                label=(str(result.get("label") or "") + " — watch timed out")[:200],
                bars=result.get("bars"),
            )
            result = {**result, "state": "failed", "error": "watch_timeout"}
    return result
