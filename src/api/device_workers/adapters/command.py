"""``command`` jobs: a program and its arguments, written by the agent, run as given.

No recipe list to register first: the run card shows the exact command and the
user's pick on it is the approval (``api.device_workers.runs``). A worker only
takes these when its owner let agents run work there (``agent_exec.enabled``,
the same switch as execution nodes, which already run a whole agent CLI); the
worker checks that itself before running anything.

Params::

    {"program": "unity",              # a name (programs.find) or an absolute path
     "args": ["-batchmode", "-quit", "-projectPath", "D:/Game", "-executeMethod", "Build.All"],
     "cwd": "D:/Game",                # optional; default the user's home
     "unity_version": "6000.0.3f1",   # optional; default the project's own version
     "inputs": [{"from_host": "/home/me/Game/Builds/Win", "to": "C:/Users/me/ep-lan/builds-win/latest"}]}

``inputs`` (``api.device_workers.staging``) are copied from the Host first, each
replacing its ``to`` folder; a job may be only inputs (no ``program``) to stage a build.

Unity: the editor matching the project's ``ProjectVersion.txt`` is picked, and
``-logFile -`` is added when absent so the log streams into the job's output.
"""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any, Dict, List, Tuple

from api.device_workers.executor import JobExecError, WorkloadStillRunning

TYPE = "command"
MAX_ARGS = 200
MAX_ARG_CHARS = 4000


def _args(params: Dict[str, Any]) -> List[str]:
    raw = params.get("args")
    return [str(a) for a in raw] if isinstance(raw, list) else []


def validate(params: Dict[str, Any]) -> Tuple[bool, str]:
    from api.device_workers import staging

    err = staging.validate(params)
    if err:
        return False, err
    if not str(params.get("program") or "").strip() and not staging.inputs_of(params):
        return False, "command requires params.program (a name like unity/blender/ffmpeg, or an absolute path)"
    raw = params.get("args", [])
    if not isinstance(raw, list) or not all(isinstance(a, (str, int, float)) for a in raw):
        return False, "command params.args must be a list of strings"
    if len(raw) > MAX_ARGS or any(len(str(a)) > MAX_ARG_CHARS for a in raw):
        return False, f"command params.args: at most {MAX_ARGS} args of {MAX_ARG_CHARS} chars"
    if params.get("cwd") is not None and not isinstance(params.get("cwd"), str):
        return False, "command params.cwd must be a string"
    return True, ""


def requirements(params: Dict[str, Any], reqs: Dict[str, Any]) -> Dict[str, Any]:
    """Place only on machines that take agent commands and have the program."""
    from api.device_workers import programs

    out = {**reqs, "agent_commands": True}
    name = programs.known(str(params.get("program") or ""))
    if name:
        out[programs.capability_key(name)] = True
    return out


def display(params: Dict[str, Any]) -> List[str]:
    """What the run card shows for this job: each copy, then the command."""
    from api.device_workers import staging

    lines = staging.describe(params)
    if not str(params.get("program") or "").strip():
        return lines
    parts = [str(params.get("program") or "")] + _args(params)
    line = " ".join(f'"{p}"' if (not p or any(c.isspace() for c in p)) else p for p in parts)
    cwd = str(params.get("cwd") or "").strip()
    return lines + [f"{line}  (in {cwd})" if cwd else line]


def _project(args: List[str]) -> str:
    for i, a in enumerate(args[:-1]):
        if a.lower() in ("-projectpath", "--projectpath"):
            return args[i + 1]
    return ""


def resolve(params: Dict[str, Any]) -> Tuple[List[str], str]:
    """(argv, cwd) for this machine; ``JobExecError`` when the program or folder is missing."""
    from api.device_workers import programs

    args = _args(params)
    program = str(params.get("program") or "").strip()
    try:
        exe = programs.find(program, project=_project(args), version=str(params.get("unity_version") or ""))
    except LookupError as e:
        raise JobExecError(str(e)) from e
    if program.lower() == "unity" and not any(a.lower() == "-logfile" for a in args):
        args = args + ["-logFile", "-"]
    cwd = str(params.get("cwd") or "").strip() or str(Path.home())
    if not Path(cwd).is_dir():
        raise JobExecError(f"folder does not exist here: {cwd}")
    return [exe] + args, cwd


def run(params: Dict[str, Any]) -> Dict[str, Any]:
    from api.device_workers import isolation
    from api.device_workers.config import agent_exec_enabled
    from api.device_workers.job_policy import resolve_timeouts
    from api.device_workers.long_run import CancelledError, HardTimeoutError, IdleTimeoutError, run_long_process

    from api.device_workers import staging

    if not agent_exec_enabled():
        raise JobExecError("this machine does not take agent commands "
                           "(turn on device_workers.agent_exec.enabled in its settings)")
    try:
        placed = staging.fetch_inputs(params)
    except staging.StagingError as e:
        raise JobExecError(str(e)) from e
    if not str(params.get("program") or "").strip():
        return {"ok": True, "kind": TYPE, "inputs": placed}
    argv, cwd = resolve(params)
    label = str(params.get("label") or params.get("program") or TYPE)
    idle_s, hard_s, prog_mode = resolve_timeouts(job_type=TYPE, params=params)
    on_prog = params.get("_on_progress")
    ram_mb = int((params.get("_resources") or {}).get("ram_mb") or 0)
    scope_id = str(params.get("_job_id") or label)
    run_argv, scope = isolation.scoped_argv(argv, job_id=scope_id, ram_mb=ram_mb)
    if scope and not isolation.stop_scope(scope_id):
        raise WorkloadStillRunning(f"an earlier attempt of {label} is still running in {scope} and would not stop")
    meter = isolation.ScopeMeter(scope)
    try:
        with meter:
            completed = run_long_process(
                run_argv,
                hard_timeout_seconds=hard_s,
                idle_timeout_seconds=idle_s,
                progress_mode=prog_mode,
                on_progress=on_prog if callable(on_prog) else None,
                cwd=cwd,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                should_stop=params.get("_cancelled"),
            )
    except IdleTimeoutError as e:
        raise JobExecError(f"{label}: no output for {int(e.idle)}s") from e
    except HardTimeoutError as e:
        raise JobExecError(f"{label} timed out after {int(e.hard)}s") from e
    except CancelledError as e:
        if scope and not isolation.stop_scope(scope_id):
            raise WorkloadStillRunning(f"{label} {e}, but {scope} would not stop") from e
        raise JobExecError(f"{label} {e}") from e
    except OSError as e:
        raise JobExecError(f"could not start {argv[0]}: {e}") from e
    out = (completed.stdout or "").strip()
    err = (completed.stderr or "").strip()
    if completed.returncode != 0 and isolation.oom_killed(scope):
        raise JobExecError(f"oom: {label} went past its {isolation.memory_limit_mb(ram_mb)} MB memory scope "
                           f"(reserved {ram_mb} MB); raise requirements.resources.ram_mb")
    if completed.returncode != 0:
        raise JobExecError(f"{label} exit {completed.returncode}: {(err or out)[-800:]}")
    return {"ok": True, "kind": TYPE, "inputs": placed, "argv": argv, "cwd": cwd, "stdout": out[-4000:], "stderr": err[-1000:],
            "elapsed_seconds": float(completed.elapsed_seconds), **meter.as_result()}


def stop(params: Dict[str, Any]) -> bool:
    from api.device_workers import isolation

    return isolation.stop_scope(str(params.get("_job_id") or ""))
