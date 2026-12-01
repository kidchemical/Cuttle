"""Inputs a ``command`` job copies from the Host before it runs (a game build, a project).

``params.inputs`` lists ``{"from_host": "<absolute path on the Host>", "to": "<path on the worker>"}``.
The run card shows each copy next to the command, so the user's pick approves both.
Once claimed, the worker downloads each input from the Host
(``GET /api/workers/jobs/<id>/inputs/<n>``, served only to the worker holding the
job): a file as is, a folder as a tar stream. ``to`` is replaced whole, so the newest
build takes the place of the last one; nothing else in its folder is touched. A
relative ``to`` lands under ``~/Cuttle Jobs``.
"""

from __future__ import annotations

import os
import shutil
import tarfile
import threading
from pathlib import Path, PurePosixPath
from typing import Any, Callable, Dict, Iterator, List, Optional, Tuple

MAX_INPUTS = 8
CHUNK = 1 << 20


class StagingError(Exception):
    pass


def inputs_of(params: Dict[str, Any]) -> List[Dict[str, str]]:
    raw = params.get("inputs")
    if not isinstance(raw, list):
        return []
    return [{"from_host": str(i.get("from_host") or "").strip(), "to": str(i.get("to") or "").strip()}
            for i in raw if isinstance(i, dict)]


def _forbidden(path: Path) -> bool:
    from core.runtime_paths import secrets_dir

    try:
        path.relative_to(secrets_dir().resolve())
        return True
    except (ValueError, OSError):
        return False


def validate(params: Dict[str, Any]) -> str:
    """'' when ``params.inputs`` is fine on this (Host) machine, else why not."""
    raw = params.get("inputs")
    if raw is None:
        return ""
    items = inputs_of(params)
    if not isinstance(raw, list) or len(items) != len(raw) or len(items) > MAX_INPUTS:
        return f"inputs must be a list of at most {MAX_INPUTS} {{from_host, to}} objects"
    for i in items:
        src = Path(i["from_host"])
        if not i["from_host"] or not src.is_absolute():
            return f"inputs.from_host must be an absolute path on the Host: {i['from_host']!r}"
        if not src.exists():
            return f"inputs.from_host does not exist on the Host: {src}"
        if _forbidden(src.resolve()):
            return f"inputs.from_host is inside Cuttle's secrets folder: {src}"
        if not i["to"]:
            return "inputs.to is required (where it goes on the worker)"
    return ""


def size_of(path: Path) -> int:
    if path.is_file():
        return path.stat().st_size
    total = 0
    for root, _dirs, files in os.walk(path):
        for name in files:
            try:
                total += (Path(root) / name).stat().st_size
            except OSError:
                pass
    return total


def describe(params: Dict[str, Any]) -> List[str]:
    """One card line per input: 'Copy <host path> (1.2 GB) → <worker path>'."""
    out = []
    for i in inputs_of(params):
        src = Path(i["from_host"])
        try:
            size = f" ({size_of(src) / (1 << 30):.1f} GB)" if src.exists() else ""
        except OSError:
            size = ""
        out.append(f"Copy {src}{size} → {i['to']} (replaces it)")
    return out


# ── Host side ────────────────────────────────────────────────────────────────

class _Pipe:
    """File-like sink a tar writer thread fills while the response reads it."""

    def __init__(self) -> None:
        self.r, self.w = os.pipe()

    def write(self, data: bytes) -> int:
        view = memoryview(data)
        while view:
            n = os.write(self.w, view)
            view = view[n:]
        return len(data)


def stream(path: Path) -> Tuple[str, int, Iterator[bytes]]:
    """(kind, total bytes, chunks) for one input: a file as is, a folder as an uncompressed tar."""
    total = size_of(path)
    if path.is_file():
        def _file() -> Iterator[bytes]:
            with path.open("rb") as fh:
                while chunk := fh.read(CHUNK):
                    yield chunk
        return "file", total, _file()

    pipe = _Pipe()

    def _write() -> None:
        try:
            with tarfile.open(fileobj=pipe, mode="w|") as tar:  # type: ignore[arg-type]
                tar.add(str(path), arcname=".")
        except (OSError, tarfile.TarError):
            pass  # the reader sees a short stream; the worker reports it
        finally:
            os.close(pipe.w)

    threading.Thread(target=_write, name=f"stage-{path.name}", daemon=True).start()

    def _dir() -> Iterator[bytes]:
        try:
            while chunk := os.read(pipe.r, CHUNK):
                yield chunk
        finally:
            os.close(pipe.r)

    return "dir", total, _dir()


# ── Worker side ──────────────────────────────────────────────────────────────

def destination(to: str) -> Path:
    """Where an input lands; refuses folders whose replacement would wipe more than a build."""
    path = Path(os.path.expanduser(to))
    path = path if path.is_absolute() else Path.home() / "Cuttle Jobs" / path
    path = Path(os.path.abspath(path))
    from core.runtime_paths import cuttle_home

    guarded = {Path.home(), *Path.home().parents, Path(os.path.abspath(cuttle_home())),
               *Path(os.path.abspath(cuttle_home())).parents}
    if path in guarded or len(path.parts) < 3:
        raise StagingError(f"will not replace {path}: name a folder for the build itself")
    return path


def _safe_member(name: str) -> Optional[PurePosixPath]:
    rel = PurePosixPath(name)
    parts = [p for p in rel.parts if p not in ("", ".")]
    if not parts or rel.is_absolute() or ".." in parts or ":" in parts[0]:
        return None
    return PurePosixPath(*parts)


def _extract(stream_in, dest: Path, on_bytes: Callable[[int], None], cancelled: Callable[[], bool]) -> None:
    """Unpack a tar stream into ``dest``: regular files and folders only, nothing outside it."""
    with tarfile.open(fileobj=stream_in, mode="r|") as tar:
        for member in tar:
            if cancelled():
                raise StagingError("cancelled")
            rel = _safe_member(member.name)
            if rel is None:
                continue
            target = dest.joinpath(*rel.parts)
            if member.isdir():
                target.mkdir(parents=True, exist_ok=True)
            elif member.isfile():
                target.parent.mkdir(parents=True, exist_ok=True)
                src = tar.extractfile(member)
                with target.open("wb") as out:
                    while chunk := src.read(CHUNK):  # type: ignore[union-attr]
                        out.write(chunk)
                        on_bytes(len(chunk))
                try:
                    os.chmod(target, member.mode & 0o777 | 0o600)
                except OSError:
                    pass


def _copy(fetch: Callable[[int], Tuple[str, int, Any]], index: int, item: Dict[str, str],
          on_bytes: Callable[[int, int], None], cancelled: Callable[[], bool]) -> str:
    dest = destination(item["to"])
    part = dest.with_name(dest.name + ".cuttle-part")
    if part.is_dir():
        shutil.rmtree(part)
    elif part.exists():
        part.unlink()
    part.parent.mkdir(parents=True, exist_ok=True)
    kind, total, body = fetch(index)
    count = lambda n: on_bytes(n, total)  # noqa: E731
    try:
        if kind == "file":
            with part.open("wb") as out:
                while chunk := body.read(CHUNK):
                    if cancelled():
                        raise StagingError("cancelled")
                    out.write(chunk)
                    count(len(chunk))
        else:
            part.mkdir()
            _extract(body, part, count, cancelled)
    finally:
        body.close()
    if dest.is_dir():
        shutil.rmtree(dest)
    elif dest.exists():
        dest.unlink()
    part.rename(dest)
    return str(dest)


def _remote_fetch(job_id: str) -> Callable[[int], Tuple[str, int, Any]]:
    import urllib.request

    from api.device_workers.client import DeviceWorkerClient
    from api.tls_cert import urlopen

    client = DeviceWorkerClient()

    def fetch(index: int) -> Tuple[str, int, Any]:
        req = urllib.request.Request(f"{client.base_url}/api/workers/jobs/{job_id}/inputs/{index}",
                                     headers={"Authorization": f"Bearer {client.token}",
                                              "User-Agent": "cuttle-device-worker/0.2"})
        try:
            resp = urlopen(req, timeout=120)
        except Exception as e:
            raise StagingError(f"could not download input {index} from the Host: {e}") from e
        try:
            total = int(resp.headers.get("X-Cuttle-Bytes") or 0)
        except ValueError:
            total = 0
        return resp.headers.get("X-Cuttle-Kind") or "file", total, resp

    return fetch


def _local_fetch(items: List[Dict[str, str]]) -> Callable[[int], Tuple[str, int, Any]]:
    """The worker is the Host itself: read the same stream without HTTP."""

    class _Chunks:
        def __init__(self, it: Iterator[bytes]) -> None:
            self.it, self.buf = it, b""

        def read(self, n: int = -1) -> bytes:
            while n < 0 or len(self.buf) < n:
                try:
                    self.buf += next(self.it)
                except StopIteration:
                    break
            out, self.buf = (self.buf, b"") if n < 0 else (self.buf[:n], self.buf[n:])
            return out

        def close(self) -> None:
            close = getattr(self.it, "close", None)
            if close:
                close()

    def fetch(index: int) -> Tuple[str, int, Any]:
        kind, total, chunks = stream(Path(items[index]["from_host"]))
        return kind, total, _Chunks(chunks)

    return fetch


def is_local_host() -> bool:
    from api.device_workers.config import coordinator_base_url
    from api.tls_cert import is_loopback_url

    base = (coordinator_base_url() or "").strip()
    return not base or is_loopback_url(base)


def fetch_inputs(params: Dict[str, Any]) -> List[str]:
    """Copy every input into place on this worker; reports MB copied as progress."""
    items = inputs_of(params)
    if not items:
        return []
    on_prog = params.get("_on_progress") if callable(params.get("_on_progress")) else None
    cancelled = params.get("_cancelled") if callable(params.get("_cancelled")) else (lambda: False)
    fetch = _local_fetch(items) if is_local_host() else _remote_fetch(str(params.get("_job_id") or ""))
    done = {"bytes": 0, "reported": 0}

    def on_bytes(n: int, total: int) -> None:
        done["bytes"] += n
        if on_prog and done["bytes"] - done["reported"] >= 64 << 20:
            done["reported"] = done["bytes"]
            mb, total_mb = int(done["bytes"] / (1 << 20)), int(total / (1 << 20))
            on_prog({"stage": "Copying inputs", "units_done": mb, "units_total": max(total_mb, mb),
                     "message": f"copied {mb} of {total_mb} MB" if total_mb else f"copied {mb} MB"})

    placed = []
    for index, item in enumerate(items):
        try:
            placed.append(_copy(fetch, index, item, on_bytes, cancelled))
        except (OSError, tarfile.TarError) as e:
            raise StagingError(f"copying {item['from_host']} → {item['to']} failed: {e}") from e
    return placed
