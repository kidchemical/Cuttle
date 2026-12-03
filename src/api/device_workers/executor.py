"""Execute allowlisted device-worker job types on the local machine."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from api.device_workers.config import allowed_path_prefixes


ALLOWED_TYPES = frozenset(
    {
        "ping",
        "file_copy",
        "shell",  # named recipes only (safe default)
        "cuttle_self_update",
    }
)


def _normalize_job_type(jtype: str) -> str:
    return (jtype or "").strip()

# Named shell recipes only — never arbitrary argv from the coordinator.
_BUILTIN_SHELL_RECIPES = {
    "git_status": ["git", "-C", "{repo}", "status", "-sb"],
    "git_pull": ["git", "-C", "{repo}", "pull", "--ff-only"],
    "git_fetch": ["git", "-C", "{repo}", "fetch", "--all", "--prune"],
    "git_rev_parse": ["git", "-C", "{repo}", "rev-parse", "HEAD"],
    # Diagnose Client version stickiness / updater failures (stdout only).
    "cuttle_version": [
        "{python}",
        "-c",
        (
            "import json,os,sys; from pathlib import Path; "
            "root=Path(r'{repo}'); sys.path.insert(0,str(root/'src')); "
            "pkg=json.loads((root/'electron'/'package.json').read_text(encoding='utf-8')); "
            "env=os.environ.get('CUTTLE_PACKAGE_VERSION',''); "
            "from api.device_workers.capabilities import cuttle_version as cv; "
            "print('package.json='+str(pkg.get('version'))); "
            "print('env='+env); print('cuttle_version()='+cv()); "
            "base=os.environ.get('LOCALAPPDATA') or os.environ.get('XDG_STATE_HOME') or str(Path.home()/'.local'/'state'); "
            "log=Path(base)/'cuttle-desktop'/'client-self-update.log'; "
            "print('--- log tail ---'); "
            "print('\\n'.join(log.read_text(encoding='utf-8',errors='replace').splitlines()[-40:]) if log.is_file() else 'no log')"
        ),
    ],
}


def _relaunch_electron_client_recipe() -> List[str]:
    host = (os.environ.get("CUTTLE_ELECTRON_HOST") or "127.0.0.1").strip()
    if not re.fullmatch(r"[0-9A-Za-z.:-]+", host):
        host = "127.0.0.1"
    if os.name == "nt":
        return [
            "powershell.exe",
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-Command",
            "Start-Process -FilePath npm.cmd -WorkingDirectory '{repo}\\electron' "
            f"-ArgumentList @('start','--','--host={host}')",
        ]
    return [
        "bash",
        "-lc",
        f"cd '{{repo}}/electron' && nohup npm start -- --host={host} >/dev/null 2>&1 &",
    ]


class JobExecError(RuntimeError):
    """Permanent failure (do not retry unless caller overrides)."""


class WorkloadStillRunning(JobExecError):
    """The job ended but its workload could not be confirmed stopped (a cancel the
    service did not acknowledge, a scope that would not stop): the worker reports
    the failure and keeps the job's reservation until ``stop_workload`` succeeds."""

    def __init__(self, message: str, *, retry: bool = False):
        super().__init__(message)
        self.retry = retry


class PartialRetryError(JobExecError):
    """Durable partial progress — shrink params and requeue when attempts remain."""

    def __init__(
        self,
        message: str,
        *,
        params_update: Dict[str, Any],
        partial_result: Optional[Dict[str, Any]] = None,
    ):
        super().__init__(message)
        self.params_update = dict(params_update or {})
        self.partial_result = dict(partial_result or {})


def _is_unc(path: str) -> bool:
    s = (path or "").replace("/", "\\")
    return s.startswith("\\\\")


def _expand(path: str) -> str:
    return os.path.expandvars(os.path.expanduser((path or "").strip()))


def path_allowed(path: str, prefixes: List[str] | None = None) -> bool:
    prefixes = prefixes if prefixes is not None else allowed_path_prefixes()
    expanded = _expand(path)
    if not expanded:
        return False
    if os.name != "nt":
        try:
            target = Path(expanded).resolve()
        except OSError:
            return False
        for pref in prefixes:
            p = _expand(pref)
            if not p:
                continue
            try:
                base = Path(p).resolve()
                target.relative_to(base)
                return True
            except (OSError, ValueError):
                continue
        return False
    norm = expanded.replace("/", "\\")
    if "\\\\*" in prefixes or any(p.strip() == "\\\\*" for p in prefixes):
        if _is_unc(norm):
            return True
    for pref in prefixes:
        p = _expand(pref).replace("/", "\\").rstrip("\\")
        if not p:
            continue
        if _is_unc(norm):
            if p.startswith("\\\\") and norm.lower().startswith(p.lower()):
                return True
            continue
        if _is_unc(p):
            continue
        try:
            target = Path(expanded).resolve()
            base = Path(p).resolve()
            target.relative_to(base)
            return True
        except (OSError, ValueError):
            continue
    return False


def stop_workload(job: Dict[str, Any]) -> bool:
    """Stop whatever is left of an ended job's workload; True once nothing of it runs.

    Called for jobs the host lists as ended but still held by this worker (a
    cancel that landed while the worker was away, a worker that restarted)."""
    from api.device_workers import adapters, isolation

    jid = str(job.get("id") or "")
    adapter = adapters.get(_normalize_job_type(str(job.get("type") or "")))
    if adapter is not None:
        return adapter.stop({**(job.get("params") or {}), "_job_id": jid})
    return isolation.stop_scope(jid)


def execute_job(job: Dict[str, Any], auth_token: Optional[str] = None) -> Dict[str, Any]:
    from api.device_workers import adapters
    from api.device_workers.admission import requested

    raw_type = str(job.get("type") or "").strip()
    jtype = _normalize_job_type(raw_type)
    if jtype not in {
        "ping",
        "file_copy",
        "shell",
        "cuttle_self_update",
        "agent_turn",
    } and adapters.get(jtype) is None:
        raise JobExecError(f"unsupported job type: {raw_type or jtype}")
    params = job.get("params") if isinstance(job.get("params"), dict) else {}
    # Thread the job id into params for job-scoped logs
    if job.get("id") and "_job_id" not in params:
        params = {**params, "_job_id": str(job.get("id"))}
    # Declared resources size the job's memory scope (api.device_workers.isolation).
    params = {**params, "_resources": requested(job.get("requirements"), job.get("claimed_by"))}
    adapter = adapters.get(jtype)
    if adapter is not None:
        return adapter.run(params)
    if jtype == "ping":
        return {
            "ok": True,
            "pong": True,
            "echo": params.get("echo"),
            "worker_time": time.time(),
        }
    if jtype == "file_copy":
        return _file_copy(params)
    if jtype == "shell":
        return _shell_recipe(params)
    if jtype == "cuttle_self_update":
        return _cuttle_self_update(params)
    if jtype == "agent_turn":
        # Execution node: the paired host's chat turn (opt-in here; api.exec_nodes).
        from api.exec_nodes.node import run_agent_turn

        return run_agent_turn(job, auth_token)
    raise JobExecError(f"unsupported job type: {raw_type or jtype}")


def _repo_root(params: Dict[str, Any] | None = None) -> Path:
    params = params or {}
    explicit = str(params.get("repo") or params.get("repo_path") or "").strip()
    if explicit:
        return Path(_expand(explicit)).resolve()
    env = (os.environ.get("CUTTLE_REPO_ROOT") or "").strip()
    if env:
        return Path(env).resolve()
    # src/api/device_workers/executor.py → repo root
    return Path(__file__).resolve().parents[3]


def _shell_recipes() -> Dict[str, List[str]]:
    recipes = dict(_BUILTIN_SHELL_RECIPES)
    recipes["relaunch_electron_client"] = _relaunch_electron_client_recipe()
    try:
        from managers.settings_manager import get_settings_manager

        block = get_settings_manager().get_setting("device_workers") or {}
        extra = block.get("shell_recipes") if isinstance(block, dict) else None
        if isinstance(extra, dict):
            for name, argv in extra.items():
                key = str(name).strip()
                if not key or not isinstance(argv, list) or not argv:
                    continue
                recipes[key] = [str(x) for x in argv]
    except Exception:
        pass
    return recipes


def _shell_recipe(params: Dict[str, Any]) -> Dict[str, Any]:
    recipe = str(params.get("recipe") or "").strip()
    if not recipe:
        raise JobExecError("shell requires params.recipe (named allowlist only)")
    recipes = _shell_recipes()
    if recipe not in recipes:
        raise JobExecError(
            f"shell recipe not allowlisted: {recipe} (allowed: {', '.join(sorted(recipes))})"
        )
    repo = _repo_root(params)
    if not path_allowed(str(repo)) and not (repo / ".git").is_dir():
        # Allow Cuttle repo itself even if outside Desktop allowlist when it is a git checkout
        if not (repo / ".git").is_dir():
            raise JobExecError(f"repo not allowlisted and not a git checkout: {repo}")
    fmt = {"repo": str(repo), "python": sys.executable}
    try:
        argv = [part.format(**fmt) for part in recipes[recipe]]
    except KeyError as e:
        raise JobExecError(f"recipe format error: missing {e}") from e

    from api.device_workers.job_policy import resolve_timeouts
    from api.device_workers.long_run import HardTimeoutError, IdleTimeoutError, run_long_process

    from api.device_workers import isolation
    from api.device_workers.long_run import CancelledError

    idle_s, hard_s, prog_mode = resolve_timeouts(job_type="shell", params=params)
    on_prog = params.get("_on_progress")
    ram_mb = int((params.get("_resources") or {}).get("ram_mb") or 0)
    scope_id = str(params.get("_job_id") or recipe)
    run_argv, scope = isolation.scoped_argv(argv, job_id=scope_id, ram_mb=ram_mb)
    if scope and not isolation.stop_scope(scope_id):
        raise WorkloadStillRunning(f"an earlier attempt of {recipe} is still running in {scope} and would not stop")
    meter = isolation.ScopeMeter(scope)
    try:
        with meter:
            completed = run_long_process(
                run_argv,
                hard_timeout_seconds=hard_s,
                idle_timeout_seconds=idle_s,
                progress_mode=prog_mode,
                on_progress=on_prog if callable(on_prog) else None,
                cwd=str(repo),
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                should_stop=params.get("_cancelled"),
            )
    except IdleTimeoutError as e:
        raise JobExecError(f"shell recipe idle timeout: {recipe} ({int(e.idle)}s)") from e
    except HardTimeoutError as e:
        raise JobExecError(f"shell recipe timed out: {recipe} ({int(e.hard)}s)") from e
    except CancelledError as e:
        if scope and not isolation.stop_scope(scope_id):
            raise WorkloadStillRunning(f"shell recipe {recipe} {e}, but {scope} would not stop") from e
        raise JobExecError(f"shell recipe {recipe} {e}") from e
    except OSError as e:
        raise JobExecError(f"shell launch failed: {e}") from e
    out = (completed.stdout or "").strip()
    err = (completed.stderr or "").strip()
    if completed.returncode != 0 and isolation.oom_killed(scope):
        raise JobExecError(
            f"oom: recipe {recipe} went past its {isolation.memory_limit_mb(ram_mb)} MB memory scope "
            f"(reserved {ram_mb} MB); raise requirements.resources.ram_mb"
        )
    if completed.returncode != 0:
        raise JobExecError(
            f"recipe {recipe} exit {completed.returncode}: {(err or out)[-800:]}"
        )
    return {
        "ok": True,
        "kind": "shell",
        "recipe": recipe,
        "argv": argv,
        "stdout": out[-4000:],
        "stderr": err[-1000:],
        "elapsed_seconds": float(completed.elapsed_seconds),
        **meter.as_result(),
    }


def _cuttle_self_update(params: Dict[str, Any]) -> Dict[str, Any]:
    """Preserve and fast-forward synchronously, then schedule lifecycle."""
    repo = _repo_root(params)
    if not (repo / ".git").is_dir():
        raise JobExecError(f"not a git repo: {repo}")

    host = str(
        params.get("host")
        or os.environ.get("CUTTLE_FLASK_HOST")
        or ""
    ).strip()
    if not host:
        coord = (os.environ.get("CUTTLE_DEVICE_WORKERS_COORDINATOR_URL") or "").strip()
        if "://" in coord:
            try:
                host = coord.split("://", 1)[1].split("/")[0].split(":")[0]
            except Exception:
                host = ""
    if not host:
        try:
            cfg_candidates = []
            local = os.environ.get("LOCALAPPDATA") or os.environ.get("APPDATA") or ""
            if local:
                cfg_candidates.append(Path(local) / "cuttle-desktop" / "desktop-config.json")
            xdg = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
            cfg_candidates.append(Path(xdg) / "cuttle-desktop" / "desktop-config.json")
            for cfg_path in cfg_candidates:
                if not cfg_path.is_file():
                    continue
                data = json.loads(cfg_path.read_text(encoding="utf-8"))
                if isinstance(data, dict) and str(data.get("host") or "").strip():
                    host = str(data.get("host") or "").strip()
                    break
        except Exception:
            host = host or ""

    restart_electron = params.get("restart_electron")
    if restart_electron is None:
        restart_electron = True
    restart_daemon = bool(params.get("restart_daemon", True))

    try:
        from core.runtime_paths import desktop_state_dir

        log_path = desktop_state_dir() / "client-self-update.log"
    except Exception:
        log_path = Path.home() / ".local" / "state" / "cuttle-desktop" / "client-self-update.log"

    # Prefer Host-embedded script_text so dirty/old Clients get the latest updater.
    script_path = _materialize_updater_script(params, repo, log_path)

    # 'official' follows the configured upstream (git remote); 'host' follows the
    # paired Host's working tree via its served git bundle (Scenario B).
    update_source = str(params.get("update_source") or "official").strip().lower()
    if update_source not in ("official", "host"):
        update_source = "official"
    pull = _git_update_checkout(
        repo,
        log_path,
        script_path.parent / "client-update-checkout.py",
        source=update_source,
    )
    if not pull.get("ok"):
        raise JobExecError(str(pull.get("error") or "checkout update refused"))

    spawn_kind = "posix-detached"
    try:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        with log_path.open("a", encoding="utf-8") as lf:
            lf.write(
                f"\n---- self-update scheduled {time.strftime('%Y-%m-%d %H:%M:%S')} "
                f"host={host!r} electron={bool(restart_electron)} "
                f"daemon={bool(restart_daemon)} skip_pull=1 "
                f"stash={pull.get('stashed')} rev={pull.get('head')} "
                f"spawn={spawn_kind} ----\n"
            )
    except OSError:
        pass

    try:
        if os.name == "nt":
            spawn_kind = "start-process"
            ps_args = [
                "-NoProfile",
                "-ExecutionPolicy",
                "Bypass",
                "-File",
                str(script_path),
                "-Repo",
                str(repo),
                "-LogPath",
                str(log_path),
                "-SkipPull",
            ]
            if host:
                ps_args.extend(["-HostName", host])
            if restart_electron:
                ps_args.append("-RestartElectron")
            else:
                ps_args.append("-NoElectron")
            if restart_daemon:
                ps_args.append("-RestartDaemon")
            else:
                ps_args.append("-NoDaemon")
            arg_list = subprocess.list2cmdline(ps_args).replace("'", "''")
            cmd = (
                "Start-Process -FilePath powershell.exe -WindowStyle Hidden "
                f"-ArgumentList '{arg_list}'"
            )
            subprocess.Popen(
                ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", cmd],
                cwd=str(repo),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                close_fds=True,
            )
        else:
            argv = [
                "bash",
                str(script_path),
                "--repo",
                str(repo),
                "--log",
                str(log_path),
                "--skip-pull",
            ]
            if host:
                argv.extend(["--host", host])
            if not restart_electron:
                argv.append("--no-electron")
            if not restart_daemon:
                argv.append("--no-daemon")
            subprocess.Popen(
                argv,
                cwd=str(repo),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
                close_fds=True,
            )
    except OSError as e:
        raise JobExecError(f"failed to spawn updater: {e}") from e

    advanced = bool(pull.get("advanced"))
    branch = str(pull.get("branch") or "")
    upstream = str(pull.get("upstream") or "")
    if advanced:
        note = "Preservation checks and fast-forward succeeded; detached updater rechecks before relaunch."
    else:
        where = f"{branch}@{pull.get('head')}" if branch else str(pull.get("head") or "HEAD")
        note = (
            f"no-op: checkout already at {where}"
            f" ({upstream or 'no upstream configured'}); nothing to fast-forward. "
            "Restarting anyway — if this device should track another branch, switch it first."
        )
    return {
        "ok": True,
        "kind": "cuttle_self_update",
        "scheduled": True,
        "repo": str(repo),
        "host": host,
        "restart_electron": bool(restart_electron),
        "restart_daemon": restart_daemon,
        "log": str(log_path),
        "spawn": spawn_kind,
        "skip_pull": True,
        "stashed": bool(pull.get("stashed")),
        "head": pull.get("head"),
        "before": pull.get("before"),
        "advanced": advanced,
        "branch": branch,
        "upstream": upstream,
        "pull_log": (pull.get("log") or "")[-1500:],
        "note": note,
    }


def _materialize_updater_script(
    params: Dict[str, Any], repo: Path, log_path: Path
) -> Path:
    """Write Host-provided script_text to temp, else use repo script."""
    posix = os.name != "nt"
    if posix:
        text = str(params.get("script_text_posix") or "")
        if not text.strip():
            fallback = str(params.get("script_text") or params.get("updater_script") or "")
            if fallback.lstrip().startswith("#!") or "BASH_SOURCE" in fallback:
                text = fallback
    else:
        text = str(params.get("script_text") or params.get("updater_script") or "")
    name = "client-self-update.sh" if posix else "client-self-update.ps1"
    if text.strip():
        dest_dir = log_path.parent
        try:
            dest_dir.mkdir(parents=True, exist_ok=True)
            dest_dir = Path(tempfile.mkdtemp(prefix="client-update-", dir=str(dest_dir)))
            dest = dest_dir / name
            dest.write_text(text, encoding="utf-8")
            helper_text = str(params.get("checkout_helper_text") or "")
            if not helper_text.strip():
                helper_text = (repo / ".cuttle_global" / "scripts" / "client-update-checkout.py").read_text(encoding="utf-8")
            (dest_dir / "client-update-checkout.py").write_text(helper_text, encoding="utf-8")
            return dest
        except OSError as e:
            raise JobExecError(f"failed to write embedded updater: {e}") from e
    script = repo / ".cuttle_global" / "scripts" / name
    if not script.is_file():
        raise JobExecError(f"updater script missing: {script}")
    return script


def _git_update_checkout(
    repo: Path,
    log_path: Path | None = None,
    helper_path: Path | None = None,
    *,
    source: str = "official",
) -> Dict[str, Any]:
    """Run the shared preservation contract; never stash, reset, or clean.

    Reports the before/after HEAD so a no-op fast-forward (already at upstream,
    or tracking the wrong branch) is surfaced honestly instead of as success.
    ``source='host'`` fast-forwards from the Host-served git bundle (Scenario B)
    instead of the configured upstream.
    """
    helper = helper_path or repo / ".cuttle_global" / "scripts" / "client-update-checkout.py"

    def _git(*args: str) -> str:
        try:
            return subprocess.run(
                ["git", "-C", str(repo), *args],
                capture_output=True,
                text=True,
                timeout=30,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                encoding="utf-8", errors="replace",
            ).stdout.strip()
        except (OSError, subprocess.SubprocessError):
            return ""

    before = _git("rev-parse", "--short", "HEAD")
    branch = _git("rev-parse", "--abbrev-ref", "HEAD")
    argv = [sys.executable, str(helper), "--repo", str(repo)]
    if source and source != "official":
        argv += ["--source", str(source)]
    try:
        result = subprocess.run(
            argv,
            capture_output=True, text=True, timeout=300, cwd=str(repo),
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            encoding="utf-8", errors="replace",
        )
        output = (result.stdout or "") + (result.stderr or "")
        if log_path:
            log_path.parent.mkdir(parents=True, exist_ok=True)
            with log_path.open("a", encoding="utf-8") as log:
                log.write("\n---- preservation update ----\n" + output)
        if result.returncode:
            return {
                "ok": False,
                "error": output or "checkout update refused",
                "log": output,
                "branch": branch,
                "before": before,
            }
        head = _git("rev-parse", "--short", "HEAD")
        return {
            "ok": True,
            "stashed": False,
            "head": head,
            "before": before,
            "advanced": bool(before and head and before != head),
            "branch": branch,
            "upstream": _git("rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}"),
            "log": output,
        }
    except (OSError, subprocess.SubprocessError) as exc:
        return {"ok": False, "error": f"checkout update refused: {exc}", "branch": branch, "before": before}

def _as_path(path: str) -> Path:
    expanded = _expand(path)
    if _is_unc(expanded):
        return Path(expanded)
    return Path(expanded).resolve()


def _file_copy(params: Dict[str, Any]) -> Dict[str, Any]:
    source = str(params.get("source") or "").strip()
    dest = str(params.get("dest") or "").strip()
    if not source or not dest:
        raise JobExecError("file_copy requires params.source and params.dest")

    if not path_allowed(source):
        raise JobExecError(f"source path not allowlisted: {source}")
    if not path_allowed(dest):
        raise JobExecError(f"dest path not allowlisted: {dest}")

    src_path = _as_path(source)
    dst_path = _as_path(dest)

    if not src_path.exists():
        raise JobExecError(f"source does not exist: {source}")

    if not _is_unc(str(dst_path)):
        dst_path.parent.mkdir(parents=True, exist_ok=True)
    else:
        try:
            dst_path.parent.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass

    if src_path.is_dir():
        if dst_path.exists() and dst_path.is_dir():
            final = dst_path / src_path.name
            if final.exists():
                shutil.rmtree(final)
            shutil.copytree(src_path, final)
            written = str(final)
        else:
            if dst_path.exists() and dst_path.is_file():
                raise JobExecError("cannot copy directory onto a file")
            shutil.copytree(src_path, dst_path)
            written = str(dst_path)
        kind = "directory"
    else:
        if dst_path.exists() and dst_path.is_dir():
            final = dst_path / src_path.name
            shutil.copy2(src_path, final)
            written = str(final)
        else:
            shutil.copy2(src_path, dst_path)
            written = str(dst_path)
        kind = "file"

    size = None
    try:
        if kind == "file":
            size = Path(written).stat().st_size
    except OSError:
        pass

    return {
        "ok": True,
        "kind": kind,
        "source": str(src_path),
        "dest": written,
        "bytes": size,
    }


# Job types queued only by an approved run card (runs.submit), never by a direct submit.
RUN_ONLY_TYPES = frozenset({"command"})


def validate_direct_submission(job_type: str, params: Dict[str, Any]) -> Tuple[bool, str]:
    """``validate_job_submission`` for the direct submit verbs (CLI/platform, POST /jobs)."""
    if _normalize_job_type(job_type or "") in RUN_ONLY_TYPES:
        return False, f"{job_type} jobs run only from an approved run card: use run-plan"
    return validate_job_submission(job_type, params)


def validate_job_submission(job_type: str, params: Dict[str, Any]) -> Tuple[bool, str]:
    from api.device_workers import adapters

    jtype = _normalize_job_type(job_type or "")
    canonical = {
        "ping",
        "file_copy",
        "shell",
        "cuttle_self_update",
    }
    adapter = adapters.get(jtype)
    if adapter is not None:
        return adapter.validate(params)
    if jtype not in canonical:
        allowed = sorted(canonical | set(adapters.names()))
        return False, f"unsupported type (allowed: {', '.join(allowed)})"
    if jtype == "file_copy":
        if not str(params.get("source") or "").strip():
            return False, "file_copy requires params.source"
        if not str(params.get("dest") or "").strip():
            return False, "file_copy requires params.dest"
    if jtype == "shell":
        recipe = str(params.get("recipe") or "").strip()
        if not recipe:
            return False, "shell requires params.recipe"
        if recipe not in _shell_recipes():
            return False, f"shell recipe not allowlisted: {recipe}"
    if jtype == "cuttle_self_update":
        pass
    return True, ""
