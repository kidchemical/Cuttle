"""Blender pack routes, mounted under ``/api/workers`` (answer 404 while the pack is off)."""

from __future__ import annotations

from flask import Blueprint, jsonify, request

from api.http_authz import require_ui_operator

BLUEPRINT = Blueprint("mesh_pack_blender", __name__)


def _denied():
    from api.device_workers import packs

    if not packs.is_enabled("blender"):
        return jsonify({"success": False, "error": "the blender mesh pack is not enabled"}), 404
    _user, err = require_ui_operator()
    return err


@BLUEPRINT.route("/jobs/blender-shard", methods=["POST"])
def blender_shard():
    """Enqueue blender_render shards across online blender workers."""
    denied = _denied()
    if denied:
        return denied
    from mesh_packs.blender.farm import submit_blender_shards

    data = request.get_json(silent=True) or {}
    try:
        fs = int(data.get("frame_start") or 1)
        fe = int(data.get("frame_end") or fs)
    except (TypeError, ValueError):
        return jsonify({"success": False, "error": "frame_start/frame_end must be ints"}), 400
    result = submit_blender_shards(
        blend_file=str(data.get("blend_file") or "").strip(),
        output_dir=str(data.get("output_dir") or "").strip(),
        frame_start=fs,
        frame_end=fe,
        engine=str(data.get("engine") or "").strip(),
        blender_bin=str(data.get("blender_bin") or "").strip(),
        submitted_by=str(data.get("submitted_by") or "api").strip() or "api",
        prefer_remote=bool(data.get("prefer_remote", True)),
        max_shards=int(data.get("max_shards") or 8),
        dry_run=bool(data.get("dry_run")),
        distribution=str(data.get("distribution") or "work_steal").strip() or "work_steal",
        chunk_size=int(data.get("chunk_size") or 0),
        batch_id=str(data.get("batch_id") or "").strip(),
    )
    code = 200 if result.get("success") else 400
    return jsonify(result), code


@BLUEPRINT.route("/jobs/batch/<batch_id>", methods=["GET"])
def blender_batch_status(batch_id: str):
    """Summarize a blender work-steal / shard batch by batch_id."""
    denied = _denied()
    if denied:
        return denied
    from mesh_packs.blender.farm import batch_status

    result = batch_status(batch_id)
    code = 200 if result.get("success") else 400
    return jsonify(result), code


@BLUEPRINT.route('/jobs/batch/<batch_id>/attachment', methods=['POST'])
def register_render_attachment(batch_id):
    """Operator-authored host output binding, never accepted from a worker token."""
    denied = _denied()
    if denied:
        return denied
    from api.http_authz import require_chat_session_access
    from mesh_packs.blender.render_results import register, reconcile
    data = request.get_json(silent=True) or {}
    _user, session_id, denied = require_chat_session_access(data.get('session_id'))
    if denied:
        return denied
    try:
        if data.get('reconcile'):
            result = reconcile(batch_id, session_id=session_id)
        else:
            result = register(batch_id, session_id, data.get('output_dir'),
                              video_path=data.get('video_path') or '',
                              encode_job_id=data.get('encode_job_id') or '')
        return jsonify(result), 200 if result.get('success') else 400
    except (ValueError, TypeError, OSError) as exc:
        return jsonify(success=False, error=str(exc)), 400
