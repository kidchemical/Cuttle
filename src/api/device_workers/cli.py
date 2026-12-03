"""CLI entry: python -m api.device_workers.cli <verb> …

Reads CUTTLE_ACTION_PARAMS_JSON / CUTTLE_PARAM_* when invoked from action YAML.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from typing import Any, Dict, List, Optional


def _params_from_env() -> Dict[str, Any]:
    raw = (os.environ.get("CUTTLE_ACTION_PARAMS_JSON") or "").strip()
    if raw:
        try:
            data = json.loads(raw)
            if isinstance(data, dict):
                return data
        except json.JSONDecodeError:
            pass
    out: Dict[str, Any] = {}
    prefix = "CUTTLE_PARAM_"
    for key, val in os.environ.items():
        if key.startswith(prefix) and val is not None:
            out[key[len(prefix) :].lower()] = val
    return out


def _parse_json_maybe(text: str) -> Any:
    text = (text or "").strip()
    if not text:
        return None
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return text


def main(argv: Optional[List[str]] = None) -> int:
    # Ensure `api` imports when launched from repo root via actions.
    here = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
    if here not in sys.path:
        sys.path.insert(0, here)

    from api.device_workers import platform as plat
    from api.device_workers.intent import plan_from_message

    env_params = _params_from_env()
    parser = argparse.ArgumentParser(prog="api.device_workers.cli", description="Cuttle workers platform verbs")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_list = sub.add_parser("list", help="List device workers")
    p_list.add_argument("--online-only", action="store_true")

    p_submit = sub.add_parser("submit", help="Submit a mesh job")
    p_submit.add_argument("--type", dest="job_type", default="")
    p_submit.add_argument("--params-json", default="")
    p_submit.add_argument("--target", default="")
    p_submit.add_argument("--submitted-by", default="")
    p_submit.add_argument("--priority", type=int, default=50)
    p_submit.add_argument("--requirements-json", default="")
    p_submit.add_argument("--ttl-seconds", type=float, default=0)
    p_submit.add_argument("--expires-at", type=float, default=0)
    p_submit.add_argument("--max-attempts", type=int, default=0)

    p_status = sub.add_parser("status", help="Job status or recent jobs")
    p_status.add_argument("--job-id", default="")
    p_status.add_argument("--limit", type=int, default=40)

    p_cancel = sub.add_parser("cancel", help="Cancel a job")
    p_cancel.add_argument("--job-id", default="")
    p_cancel.add_argument("--reason", default="cancelled")

    p_wait = sub.add_parser("wait", help="Wait for job id(s)")
    p_wait.add_argument("--job-ids", default="")
    p_wait.add_argument("--timeout", type=float, default=600)
    p_wait.add_argument("--poll", type=float, default=2)

    p_plan = sub.add_parser("plan", help="Classify a message for mesh intent (no enqueue)")
    p_plan.add_argument("--message", default="")

    # Enabled mesh packs add their own verbs (api.device_workers.packs).
    from api.device_workers import packs

    pack_verbs: Dict[str, Any] = {}
    for pack in packs.enabled():
        if hasattr(pack, "add_cli"):
            pack_verbs.update(pack.add_cli(sub))

    p_su = sub.add_parser(
        "self-update",
        help="Ask a Client worker to git pull + restart Electron/client-daemon",
    )
    p_su.add_argument("--target", default="")
    p_su.add_argument("--repo", default="")
    p_su.add_argument("--no-electron", action="store_true")
    p_su.add_argument("--no-daemon", action="store_true")
    p_su.add_argument("--submitted-by", default="platform")
    p_su.add_argument("--update-source", default="official", choices=["official", "host"],
                      help="official = git remote; host = this Host's served bundle")

    p_rplan = sub.add_parser("run-plan", help="Validate + estimate a run spec and print its approval form")
    p_rplan.add_argument("--spec", required=True, help="Run spec JSON file (api.device_workers.runs)")
    p_rplan.add_argument("--chat", default="", help="CH-… to resume when the run ends (default: this chat)")

    p_rsub = sub.add_parser("run-submit", help="Queue an approved run (the workers.run action)")
    p_rsub.add_argument("--run-id", default="")
    p_rsub.add_argument("--spec-sha256", default="")
    p_rsub.add_argument("--target", default="")

    p_rdec = sub.add_parser("run-decide", help="Apply a pick from a blocked run's form (the workers.run-decide action)")
    p_rdec.add_argument("--run-id", default="")
    p_rdec.add_argument("--choice", default="", help="move:<worker_id> | wait | cancel")

    p_rstat = sub.add_parser("run-status", help="Current watch status of a run")
    p_rstat.add_argument("--run-id", default="")

    sub.add_parser("drain-check", help="Jobs still queued, running or holding a reservation (fails unless submissions are paused and none)")
    sub.add_parser("pause-submissions", help="Refuse new mesh jobs while queued ones drain (before a host upgrade)")
    sub.add_parser("resume-submissions", help="Accept new mesh jobs again")

    p_probe = sub.add_parser("probe", help="Ping a worker and measure mesh RTT")
    p_probe.add_argument("--target", default="")
    p_probe.add_argument("--timeout", type=float, default=20)

    args = parser.parse_args(argv)

    # Env params fill missing CLI flags (action forms).
    def env(key: str, fallback: Any = "") -> Any:
        if key in env_params and env_params[key] not in (None, ""):
            return env_params[key]
        return fallback

    if args.cmd == "list":
        result = plat.list_workers(online_only=bool(args.online_only or env("online_only")))
    elif args.cmd == "submit":
        job_type = str(args.job_type or env("type") or env("job_type") or "").strip()
        params_raw = args.params_json or env("params_json") or env("params") or "{}"
        params = _parse_json_maybe(str(params_raw))
        if not isinstance(params, dict):
            params = {}
        # Flatten common file_copy / shell fields (and enabled packs' own) from env
        pack_fields = tuple(f for pack in packs.enabled() for f in getattr(pack, "SUBMIT_FIELDS", ()))
        for k in (
            "source",
            "dest",
            "output_dir",
            *pack_fields,
            "echo",
            "recipe",
            "repo",
            "restart_electron",
            "restart_daemon",
        ):
            if k in env_params and k not in params:
                params[k] = env_params[k]
        if not job_type and params.get("recipe"):
            job_type = "shell"
        if not job_type and (
            "restart_electron" in params or env("target") and env("recipe") == ""
        ):
            pass
        req_raw = args.requirements_json or env("requirements_json") or env("requirements") or "{}"
        reqs = _parse_json_maybe(str(req_raw))
        if not isinstance(reqs, dict):
            reqs = {}
        for pack in packs.enabled():
            for cap in (getattr(pack, "SUBMIT_REQUIREMENTS", {}) or {}).get(job_type, ()):
                reqs.setdefault(cap, True)
        if job_type == "cuttle_self_update" and "cuttle_self_update" not in reqs:
            reqs["cuttle_self_update"] = True
        target = str(args.target or env("target") or env("target_worker_id") or "") or None
        ttl_raw = args.ttl_seconds or env("ttl_seconds") or 0
        exp_raw = args.expires_at or env("expires_at") or 0
        max_raw = args.max_attempts or env("max_attempts") or 0
        try:
            ttl_v = float(ttl_raw) if float(ttl_raw or 0) > 0 else None
        except (TypeError, ValueError):
            ttl_v = None
        try:
            exp_v = float(exp_raw) if float(exp_raw or 0) > 0 else None
        except (TypeError, ValueError):
            exp_v = None
        try:
            max_v = int(max_raw) if int(max_raw or 0) > 0 else None
        except (TypeError, ValueError):
            max_v = None
        result = plat.submit_job(
            job_type=job_type,
            params=params,
            requirements=reqs,
            target_worker_id=target,
            submitted_by=str(args.submitted_by or env("submitted_by") or "platform"),
            priority=int(args.priority or env("priority") or 50),
            ttl_seconds=ttl_v,
            expires_at=exp_v,
            max_attempts=max_v,
        )
    elif args.cmd == "status":
        jid = str(args.job_id or env("job_id") or "").strip()
        if jid:
            result = plat.get_job(jid)
        else:
            result = plat.list_jobs(limit=int(args.limit or env("limit") or 40))
    elif args.cmd == "cancel":
        jid = str(args.job_id or env("job_id") or "").strip()
        result = plat.cancel_job(jid, reason=str(args.reason or env("reason") or "cancelled"))
    elif args.cmd == "wait":
        raw_ids = str(args.job_ids or env("job_ids") or env("job_id") or "")
        ids = [p.strip() for p in raw_ids.replace(";", ",").split(",") if p.strip()]
        result = plat.wait_jobs(
            ids,
            timeout_seconds=float(args.timeout or env("timeout") or 600),
            poll_seconds=float(args.poll or env("poll") or 2),
        )
    elif args.cmd == "plan":
        msg = str(args.message or env("message") or env("text") or env("content") or "")
        listing = plat.list_workers()
        result = plan_from_message(
            msg,
            workers=listing.get("workers") or [],
            self_worker_id=str(listing.get("self_worker_id") or ""),
        )
    elif args.cmd in pack_verbs:
        result = pack_verbs[args.cmd](args, env)
        if result is None:
            return 1
    elif args.cmd == "self-update":
        target = str(args.target or env("target") or env("target_worker_id") or "").strip()
        if not target:
            print(json.dumps({"success": False, "error": "target worker_id required"}), flush=True)
            return 1
        result = plat.submit_self_update(
            target_worker_id=target,
            repo=str(args.repo or env("repo") or "").strip(),
            restart_electron=not bool(args.no_electron or env("no_electron")),
            restart_daemon=not bool(args.no_daemon or env("no_daemon")),
            submitted_by=str(args.submitted_by or env("submitted_by") or "platform"),
            update_source=str(args.update_source or env("update_source") or "official"),
        )
    elif args.cmd == "run-plan":
        from api.device_workers import runs

        with open(args.spec, encoding="utf-8") as fh:
            spec = json.load(fh)
        result = runs.plan(spec, chat_session_id=args.chat or None)
    elif args.cmd == "run-submit":
        from api.device_workers import runs

        result = runs.submit(
            str(args.run_id or env("run_id") or "").strip(),
            spec_sha256=str(args.spec_sha256 or env("spec_sha256") or ""),
            target=str(args.target or env("target") or ""),
            from_card=os.environ.get("CUTTLE_ACTION") == "workers.run",
        )
    elif args.cmd == "run-decide":
        from api.device_workers import runs

        result = runs.decide(str(args.run_id or env("run_id") or "").strip(),
                             choice=str(args.choice or env("choice") or "").strip())
    elif args.cmd == "run-status":
        from api.job_watch import read_status

        run_id = str(args.run_id or env("run_id") or "").strip()
        status = read_status(run_id) if run_id else None
        result = {"success": status is not None, "status": status, **({} if status else {"error": "no such run"})}
        if status is not None:
            from api.device_workers.runs import watch_card

            result["card"] = watch_card(run_id)
    elif args.cmd == "drain-check":
        from api.device_workers.store import get_store

        store = get_store()
        store.reclaim_expired()
        busy = [{k: j.get(k) for k in ("id", "type", "status", "claimed_by", "held_by", "reserved")}
                for j in store.busy_jobs()]
        paused = store.submissions_paused()
        error = (f"{len(busy)} job(s) still queued, running or holding a reservation" if busy
                 else "" if paused else "submissions are open: run pause-submissions first")
        result = {"success": not error, "paused": paused, "busy": busy, **({"error": error} if error else {})}
    elif args.cmd in ("pause-submissions", "resume-submissions"):
        from api.device_workers.store import get_store

        get_store().pause_submissions(args.cmd == "pause-submissions")
        result = {"success": True, "paused": get_store().submissions_paused()}
    elif args.cmd == "probe":
        target = str(args.target or env("target") or env("target_worker_id") or env("worker_id") or "").strip()
        if not target:
            print(json.dumps({"success": False, "error": "target worker_id required"}), flush=True)
            return 1
        result = plat.probe_worker(
            target,
            timeout_seconds=float(args.timeout or env("timeout") or env("timeout_seconds") or 20),
        )
    else:
        parser.error(f"unknown command {args.cmd}")
        return 2

    print(plat.dumps(result), flush=True)
    return 0 if result.get("success") else 1


if __name__ == "__main__":
    raise SystemExit(main())
