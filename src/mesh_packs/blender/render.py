"""``blender_render``: render a frame range of a .blend headless, frames as durable units.

Params: ``blend_file``, ``output_dir`` (both allowlisted, ``device_workers.allowed_path_prefixes``),
``frame_start`` / ``frame_end``, optional ``engine`` (RNA id), ``python_expr``
(setup run after load, before rendering), ``blender_bin``, ``batch_id`` /
``chunk_index`` (farm batches, ``mesh_packs.blender.farm``), ``dry_run``.

Frames land as ``output_dir/frame_####``; progress counts them, an idle or hard
timeout keeps what landed and retries only the first missing span
(``PartialRetryError``), and the result carries per-frame seconds.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from api.device_workers.executor import (
    JobExecError,
    PartialRetryError,
    WorkloadStillRunning,
    _as_path,
    path_allowed,
)

TYPE = "blender_render"
# Approved batches may wait for a free machine; extra attempts for shrink-and-retry
# after partial durable progress; frames must keep advancing (stuck = idle kill +
# gap-fill); the hard cap is only a safety net for long renders.
POLICY = {"queue_ttl": 12 * 3600, "max_attempts": 5, "idle_timeout": 45 * 60,
          "hard_timeout": 24 * 3600, "progress_mode": "units"}


def find_blender_executable(bin_hint: str = "") -> Optional[str]:
    """Locate blender — hint, PATH, ``CUTTLE_BLENDER_BIN``/``BLENDER_BIN``, or Program Files\\Blender Foundation\\*."""
    hint = (bin_hint or "").strip()
    if hint and Path(hint).is_file():
        return hint
    which = shutil.which("blender")
    if which:
        return which
    env = (os.environ.get("CUTTLE_BLENDER_BIN") or os.environ.get("BLENDER_BIN") or "").strip()
    if env and Path(env).is_file():
        return env
    roots = [
        Path(r"C:\Program Files\Blender Foundation"),
        Path(r"C:\Program Files (x86)\Blender Foundation"),
    ]
    found: List[Path] = []
    for root in roots:
        if not root.is_dir():
            continue
        try:
            for child in root.iterdir():
                exe = child / "blender.exe"
                if exe.is_file():
                    found.append(exe)
        except OSError:
            continue
    if not found:
        return None
    # Prefer highest version directory name (Blender 4.4 > 4.2 > 3.6)
    found.sort(key=lambda p: p.parent.name, reverse=True)
    return str(found[0])


def validate(params: Dict[str, Any]) -> Tuple[bool, str]:
    if not str(params.get("blend_file") or "").strip():
        return False, "blender_render requires params.blend_file"
    if not str(params.get("output_dir") or "").strip():
        return False, "blender_render requires params.output_dir"
    try:
        fs = int(params.get("frame_start") or 1)
        fe = int(params.get("frame_end") or fs)
    except (TypeError, ValueError):
        return False, "frame_start/frame_end must be ints"
    if fe < fs:
        return False, "frame_end must be >= frame_start"
    return True, ""


def stop(params: Dict[str, Any]) -> bool:
    from api.device_workers import isolation

    return isolation.stop_scope(str(params.get("_job_id") or ""))


def _resolve_blender(bin_hint: str = "") -> str:
    found = find_blender_executable(bin_hint)
    if found:
        return found
    raise JobExecError(
        "blender executable not found (install Blender, add to PATH, "
        "set CUTTLE_BLENDER_BIN, or params.blender_bin)"
    )


_FRAME_NAME_RE = re.compile(r"^frame_(\d+)", re.I)


def _list_frames_in_range(out_path: Path, frame_start: int, frame_end: int) -> List[int]:
    """Return sorted frame numbers present as frame_* files in [start, end]."""
    found: List[int] = []
    try:
        for p in out_path.iterdir():
            if not p.is_file():
                continue
            m = _FRAME_NAME_RE.match(p.name)
            if not m:
                continue
            fr = int(m.group(1))
            if frame_start <= fr <= frame_end:
                found.append(fr)
    except OSError:
        return []
    return sorted(set(found))


def _missing_frames(frame_start: int, frame_end: int, present: Sequence[int]) -> List[int]:
    have = set(int(x) for x in present)
    return [f for f in range(int(frame_start), int(frame_end) + 1) if f not in have]


def _count_frames_in_range(out_path: Path, frame_start: int, frame_end: int) -> int:
    """Count frame_* files whose frame number falls in [start, end] only."""
    return len(_list_frames_in_range(out_path, frame_start, frame_end))


def _contiguous_missing_span(missing: Sequence[int]) -> Optional[Tuple[int, int]]:
    """First contiguous run of missing frames → (start, end), or None."""
    if not missing:
        return None
    start = int(missing[0])
    end = start
    for f in missing[1:]:
        if int(f) == end + 1:
            end = int(f)
        else:
            break
    return start, end


def _write_frame_timer_script(log_path: Path) -> Path:
    """Temp Blender --python hook that logs per-frame render seconds as JSONL."""
    log_literal = json.dumps(str(log_path))
    body = f"""# auto-generated by Cuttle device_workers — do not edit
import bpy
import json
import time
from pathlib import Path

_LOG = Path({log_literal})
_state = {{"t0": None, "frame": None}}

def _pre(scene, *_args):
    _state["t0"] = time.time()
    _state["frame"] = int(scene.frame_current)

def _write(scene, *_args):
    t0 = _state.get("t0")
    fr = _state.get("frame")
    if t0 is None or fr is None:
        return
    rec = {{
        "frame": int(fr),
        "seconds": round(time.time() - float(t0), 4),
        "t": time.time(),
    }}
    try:
        with _LOG.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec) + "\\n")
    except OSError:
        pass

bpy.app.handlers.render_pre.append(_pre)
bpy.app.handlers.render_write.append(_write)
"""
    fd, name = tempfile.mkstemp(prefix="cuttle_frame_timer_", suffix=".py")
    os.close(fd)
    path = Path(name)
    path.write_text(body, encoding="utf-8")
    return path


def _read_frame_times(log_path: Path) -> List[Dict[str, Any]]:
    if not log_path.is_file():
        return []
    out: List[Dict[str, Any]] = []
    try:
        for line in log_path.read_text(encoding="utf-8", errors="replace").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(rec, dict) and "frame" in rec and "seconds" in rec:
                out.append(rec)
    except OSError:
        return []
    return out


def _summarize_frame_times(
    frame_times: List[Dict[str, Any]], *, elapsed: float, frame_start: int, frame_end: int
) -> Dict[str, Any]:
    secs = [
        float(t["seconds"])
        for t in frame_times
        if isinstance(t.get("seconds"), (int, float))
    ]
    n = max(1, int(frame_end) - int(frame_start) + 1)
    if secs:
        secs_sorted = sorted(secs)
        mid = secs_sorted[len(secs_sorted) // 2]
        return {
            "sec_per_frame": round(sum(secs) / len(secs), 4),
            "sec_per_frame_p50": round(mid, 4),
            "sec_per_frame_max": round(max(secs), 4),
            "frames_timed": len(secs),
        }
    return {
        "sec_per_frame": round(float(elapsed) / n, 4) if elapsed > 0 else None,
        "sec_per_frame_p50": None,
        "sec_per_frame_max": None,
        "frames_timed": 0,
    }


def run(params: Dict[str, Any]) -> Dict[str, Any]:
    blend = str(params.get("blend_file") or "").strip()
    out_dir = str(params.get("output_dir") or "").strip()
    if not blend or not out_dir:
        raise JobExecError("blender_render requires params.blend_file and params.output_dir")
    if not path_allowed(blend):
        raise JobExecError(f"blend_file path not allowlisted: {blend}")
    if not path_allowed(out_dir):
        raise JobExecError(f"output_dir path not allowlisted: {out_dir}")

    try:
        frame_start = int(params.get("frame_start") or 1)
        frame_end = int(params.get("frame_end") or frame_start)
    except (TypeError, ValueError) as e:
        raise JobExecError("frame_start/frame_end must be ints") from e
    if frame_end < frame_start:
        raise JobExecError("frame_end must be >= frame_start")

    blend_path = _as_path(blend)
    dry_run = bool(params.get("dry_run"))
    if not dry_run and not blend_path.is_file():
        raise JobExecError(f"blend_file not found: {blend}")

    out_path = _as_path(out_dir)
    try:
        out_path.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        raise JobExecError(f"cannot create output_dir: {e}") from e

    # Blender -o path is a prefix; ensure trailing separator + frame stem
    out_prefix = str(out_path / "frame_")
    blender = _resolve_blender(str(params.get("blender_bin") or ""))
    engine = str(params.get("engine") or "").strip()
    # Optional one-liner / multi-line setup (runs after load, before -a), e.g. a
    # project's own render handlers when the blend's auto-run scripts are disabled.
    extra_expr = str(params.get("python_expr") or "").strip()
    setup_parts = []
    if engine:
        setup_parts.append(f"bpy.context.scene.render.engine = {engine!r}")
    if extra_expr:
        setup_parts.append(extra_expr)
    setup_expr = "import bpy\n" + "\n".join(setup_parts)

    def _cmd_prefix() -> list:
        c = [blender, "-b", str(blend_path), "--python-expr", setup_expr]
        return c

    cmd = _cmd_prefix()
    cmd.extend(
        [
            "-o",
            out_prefix,
            "-s",
            str(frame_start),
            "-e",
            str(frame_end),
            "-a",
        ]
    )

    if dry_run:
        return {
            "ok": True,
            "kind": "blender_render",
            "dry_run": True,
            "blend_file": str(blend_path),
            "output_dir": str(out_path),
            "frame_start": frame_start,
            "frame_end": frame_end,
            "engine": engine or None,
            "batch_id": str(params.get("batch_id") or "") or None,
            "chunk_index": params.get("chunk_index"),
            "blender": blender,
            "cmd": cmd,
            "elapsed_seconds": 0,
        }

    from api.device_workers.job_policy import resolve_timeouts
    from api.device_workers.long_run import (
        HardTimeoutError,
        IdleTimeoutError,
        ProgressSnapshot,
        run_long_process,
    )

    units = frame_end - frame_start + 1
    idle_s, hard_s, prog_mode = resolve_timeouts(
        job_type="blender_render", params=params, units=units
    )

    timer_script: Optional[Path] = None
    frame_log: Optional[Path] = None
    # Insert frame timer before -a so handlers register, then animate.
    try:
        fd, log_name = tempfile.mkstemp(prefix="cuttle_frames_", suffix=".jsonl")
        os.close(fd)
        frame_log = Path(log_name)
        timer_script = _write_frame_timer_script(frame_log)
        cmd = _cmd_prefix()
        cmd.extend(["--python", str(timer_script)])
        cmd.extend(
            [
                "-o",
                out_prefix,
                "-s",
                str(frame_start),
                "-e",
                str(frame_end),
                "-a",
            ]
        )
    except OSError:
        timer_script = None
        frame_log = None

    def _poll_progress() -> ProgressSnapshot:
        present = _list_frames_in_range(out_path, frame_start, frame_end)
        last = str(present[-1]) if present else None
        return ProgressSnapshot(
            units_done=len(present),
            units_total=units,
            last_unit_id=last,
            message=f"frames {len(present)}/{units}",
        )

    on_prog = params.get("_on_progress")
    progress_cb = on_prog if callable(on_prog) else None

    def _raise_partial(reason: str) -> None:
        present = _list_frames_in_range(out_path, frame_start, frame_end)
        missing = _missing_frames(frame_start, frame_end, present)
        partial = {
            "kind": "blender_render",
            "blend_file": str(blend_path),
            "output_dir": str(out_path),
            "frame_start": frame_start,
            "frame_end": frame_end,
            "frames_written": len(present),
            "frames_expected": units,
            "frames_present": present[:128],
            "frames_missing": missing[:128],
            "batch_id": str(params.get("batch_id") or "") or None,
            "chunk_index": params.get("chunk_index"),
        }
        if not missing:
            # All durable units landed — treat as success path via caller.
            return
        span = _contiguous_missing_span(missing)
        if span is None:
            raise JobExecError(f"{reason}; no missing span computed")
        fs, fe = span
        raise PartialRetryError(
            f"{reason}; shrinking to frames {fs}-{fe} "
            f"({len(present)}/{units} durable frames kept)",
            params_update={"frame_start": fs, "frame_end": fe},
            partial_result=partial,
        )

    from api.device_workers import isolation
    from api.device_workers.long_run import CancelledError

    ram_mb = int((params.get("_resources") or {}).get("ram_mb") or 0)
    scope_id = str(params.get("_job_id") or "blender")
    cmd, scope = isolation.scoped_argv(cmd, job_id=scope_id, ram_mb=ram_mb)
    if scope and not isolation.stop_scope(scope_id):
        raise WorkloadStillRunning(f"an earlier attempt is still running in {scope} and would not stop")
    meter = isolation.ScopeMeter(scope)
    started = time.time()
    try:
        try:
            with meter:
                completed = run_long_process(
                    cmd,
                    hard_timeout_seconds=hard_s,
                    idle_timeout_seconds=idle_s,
                    progress_mode=prog_mode,
                    progress_poll=_poll_progress,
                    on_progress=progress_cb,
                    poll_interval=5.0,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                    should_stop=params.get("_cancelled"),
                )
        except CancelledError as e:
            if scope and not isolation.stop_scope(scope_id):
                raise WorkloadStillRunning(f"blender {e}, but {scope} would not stop") from e
            raise JobExecError(f"blender {e}") from e
        except IdleTimeoutError as e:
            _raise_partial(f"blender idle timeout after {int(e.idle)}s")
            # If no missing frames, fall through as soft success.
            completed = None  # type: ignore
        except HardTimeoutError as e:
            _raise_partial(f"blender hard timeout after {int(e.hard)}s")
            completed = None  # type: ignore
    except PartialRetryError:
        raise
    except OSError as e:
        raise JobExecError(f"failed to launch blender: {e}") from e
    finally:
        if timer_script is not None:
            try:
                timer_script.unlink(missing_ok=True)
            except OSError:
                pass

    if completed is None:
        # Idle/hard timeout but every frame in range is on disk.
        present = _list_frames_in_range(out_path, frame_start, frame_end)
        missing = _missing_frames(frame_start, frame_end, present)
        if missing:
            span = _contiguous_missing_span(missing)
            fs, fe = span if span else (missing[0], missing[-1])
            raise PartialRetryError(
                f"blender timed out with missing frames; shrinking to {fs}-{fe}",
                params_update={"frame_start": int(fs), "frame_end": int(fe)},
                partial_result={
                    "frames_written": len(present),
                    "frames_expected": units,
                    "frames_missing": missing[:128],
                },
            )
        elapsed = round(time.time() - started, 2)
        frame_times = _read_frame_times(frame_log) if frame_log else []
        if frame_log is not None:
            try:
                frame_log.unlink(missing_ok=True)
            except OSError:
                pass
        stats = _summarize_frame_times(
            frame_times, elapsed=elapsed, frame_start=frame_start, frame_end=frame_end
        )
        return {
            "ok": True,
            "kind": "blender_render",
            "blend_file": str(blend_path),
            "output_dir": str(out_path),
            "frame_start": frame_start,
            "frame_end": frame_end,
            "engine": engine or None,
            "batch_id": str(params.get("batch_id") or "") or None,
            "chunk_index": params.get("chunk_index"),
            "blender": blender,
            "frames_written": len(present),
            "frames_expected": units,
            "elapsed_seconds": elapsed,
            "recovered_after_timeout": True,
            "frame_times": frame_times[:64],
            **stats,
        }

    if completed.returncode != 0 and isolation.oom_killed(scope):
        raise JobExecError(
            f"oom: blender went past its {isolation.memory_limit_mb(ram_mb)} MB memory scope "
            f"(reserved {ram_mb} MB); raise requirements.resources.ram_mb"
        )
    if completed.returncode != 0:
        present = _list_frames_in_range(out_path, frame_start, frame_end)
        missing = _missing_frames(frame_start, frame_end, present)
        if present and missing:
            span = _contiguous_missing_span(missing)
            if span:
                fs, fe = span
                tail = ((completed.stderr or completed.stdout or "")[-400:]).strip()
                raise PartialRetryError(
                    f"blender exit {completed.returncode} after partial progress; "
                    f"shrinking to {fs}-{fe}"
                    + (f": {tail}" if tail else ""),
                    params_update={"frame_start": fs, "frame_end": fe},
                    partial_result={
                        "frames_written": len(present),
                        "frames_expected": units,
                        "frames_missing": missing[:128],
                        "exit_code": completed.returncode,
                    },
                )
        tail = ((completed.stderr or completed.stdout or "")[-800:]).strip()
        raise JobExecError(
            f"blender exit {completed.returncode}: {tail or 'no output'}"
        )

    elapsed = float(completed.elapsed_seconds)
    present = _list_frames_in_range(out_path, frame_start, frame_end)
    missing = _missing_frames(frame_start, frame_end, present)
    frame_times = _read_frame_times(frame_log) if frame_log else []
    if frame_log is not None:
        try:
            frame_log.unlink(missing_ok=True)
        except OSError:
            pass

    if missing:
        span = _contiguous_missing_span(missing)
        if span:
            fs, fe = span
            raise PartialRetryError(
                f"blender exited 0 but missing {len(missing)} frame(s); "
                f"shrinking to {fs}-{fe}",
                params_update={"frame_start": fs, "frame_end": fe},
                partial_result={
                    "frames_written": len(present),
                    "frames_expected": units,
                    "frames_missing": missing[:128],
                },
            )

    stats = _summarize_frame_times(
        frame_times, elapsed=elapsed, frame_start=frame_start, frame_end=frame_end
    )
    sample = frame_times if len(frame_times) <= 64 else (
        frame_times[:8] + frame_times[-56:]
    )

    return {
        "ok": True,
        "kind": "blender_render",
        "blend_file": str(blend_path),
        "output_dir": str(out_path),
        "frame_start": frame_start,
        "frame_end": frame_end,
        "engine": engine or None,
        "batch_id": str(params.get("batch_id") or "") or None,
        "chunk_index": params.get("chunk_index"),
        "blender": blender,
        "frames_written": len(present),
        "frames_expected": units,
        "elapsed_seconds": elapsed,
        "frame_times": sample,
        **stats,
        **meter.as_result(),
    }
