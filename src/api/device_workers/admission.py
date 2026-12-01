"""Resource admission for mesh jobs: does a job's declared need fit a worker now?

Pure: the store calls :func:`admit` inside its claim transaction with the
worker's latest heartbeat ``load`` (``capabilities.collect_capabilities``) and
the reservations its claimed/running jobs hold. A job declares
``requirements.resources``::

    {"ram_mb": 9000, "vram_mb": 7000, "gpu_slots": 1, "service": "comfyui"}

Headroom is the smaller of the reservation budget (total minus a host reserve,
minus what the worker's held jobs reserved) and the live free amount, so an app
the mesh does not own (a Unity Editor, a game, someone's headless Blender
render) still blocks admission. A person's open Unity Editor or Blender also
keeps :data:`INTERACTIVE_BURST` free on top, because what it uses now is not
what it uses when they hit Play or bake. Memory a named ``service`` already
holds (ComfyUI's cached models) counts as free for jobs that run inside that
service, because the service reuses or evicts it. A refusal names the
processes using the most memory (``load["heavy"]``).
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

HOST_RESERVE_MB = 4096  # RAM never reserved: the desktop, Flask, the daemon
RAM_MARGIN_MB = 1024
VRAM_MARGIN_MB = 512
TELEMETRY_STALE_SEC = 60.0
# Kept free for an open interactive app's next spike (RAM MB, VRAM MB).
INTERACTIVE_BURST = {"Unity Editor": (3072, 2048), "Blender": (2048, 2048)}


# Job types that run inside a long-lived service on the worker.
SERVICE_JOB_TYPES = {"comfyui_prompt": "comfyui"}


def with_service(job_type: str, params: Optional[Dict[str, Any]],
                 requirements: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """``requirements`` with the service a job type runs in, and whether the job can
    start it itself (``params.start_recipe``), so :func:`admit` can refuse a worker
    where the service is not running instead of placing a job that fails on arrival."""
    from api.device_workers import adapters

    service = SERVICE_JOB_TYPES.get(str(job_type or ""))
    out = dict(requirements or {})
    adapter = adapters.get(str(job_type or ""))
    if adapter is not None and hasattr(adapter, "requirements"):
        out = adapter.requirements(params or {}, out)
    if not service:
        return out
    resources = dict(out.get("resources") or {}) if isinstance(out.get("resources"), dict) else {}
    resources.setdefault("service", service)
    if str((params or {}).get("start_recipe") or "").strip():
        resources["service_autostart"] = True
    out["resources"] = resources
    return out


def requested(requirements: Optional[Dict[str, Any]], worker_id: Optional[str] = None) -> Dict[str, Any]:
    """The ``resources`` block of a job's requirements, normalised; ``{}`` when none.

    ``resources.by_worker[worker_id]`` (set by the run planner from that
    machine's history) overrides the amounts for that worker; any other worker
    gets the block's own amounts."""
    raw = (requirements or {}).get("resources")
    if not isinstance(raw, dict):
        return {}
    mine = (raw.get("by_worker") or {}).get(worker_id) if worker_id and isinstance(raw.get("by_worker"), dict) else None
    if isinstance(mine, dict):
        raw = {**raw, **mine}
    out: Dict[str, Any] = {}
    for key in ("ram_mb", "vram_mb", "gpu_slots"):
        try:
            value = int(raw.get(key) or 0)
        except (TypeError, ValueError):
            value = 0
        if value > 0:
            out[key] = value
    if out.get("vram_mb") and not out.get("gpu_slots"):
        out["gpu_slots"] = 1
    service = str(raw.get("service") or "").strip().lower()
    if service:
        out["service"] = service
        if raw.get("service_autostart"):
            out["service_autostart"] = True
    return out


def reserved_totals(reservations: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Sum the reservations of a worker's active jobs (RAM, and VRAM/slots per GPU)."""
    ram = 0
    vram: Dict[int, int] = {}
    slots: Dict[int, int] = {}
    for res in reservations:
        if not isinstance(res, dict):
            continue
        ram += int(res.get("ram_mb") or 0)
        if res.get("gpu_index") is not None:
            idx = int(res["gpu_index"])
            vram[idx] = vram.get(idx, 0) + int(res.get("vram_mb") or 0)
            slots[idx] = slots.get(idx, 0) + int(res.get("gpu_slots") or 0)
    return {"ram_mb": ram, "vram_mb": vram, "gpu_slots": slots}


def _gb_to_mb(value: Any) -> Optional[int]:
    try:
        return int(float(value) * 1024)
    except (TypeError, ValueError):
        return None


def _burst(load: Dict[str, Any]) -> Tuple[int, int, List[str]]:
    names = [str(a.get("name")) for a in load.get("interactive") or [] if isinstance(a, dict)]
    ram = sum(INTERACTIVE_BURST.get(n, (0, 0))[0] for n in names)
    vram = sum(INTERACTIVE_BURST.get(n, (0, 0))[1] for n in names)
    return ram, vram, [n for n in names if n in INTERACTIVE_BURST]


def _users(load: Dict[str, Any], key: str, service: str) -> str:
    heavy = [h for h in load.get("heavy") or [] if isinstance(h, dict) and int(h.get(key) or 0) > 0
             and h.get("kind") != f"service:{service}"]
    heavy.sort(key=lambda h: -int(h.get(key) or 0))
    return ", ".join(f"{h.get('name')} {int(h[key]) / 1024:.1f} GB"
                     + ("" if h.get("kind") in ("interactive", "cuttle-job") else f" ({h.get('kind')})")
                     for h in heavy[:3])


def _why(base: str, burst_apps: List[str], users: str) -> str:
    notes = []
    if burst_apps:
        notes.append(f"keeping room for {' and '.join(burst_apps)}")
    if users:
        notes.append(f"in use: {users}")
    return base + (f" ({'; '.join(notes)})" if notes else "")


def admit(
    need: Dict[str, Any],
    load: Dict[str, Any],
    reservations: List[Dict[str, Any]],
    *,
    telemetry_age: float,
    host_reserve_mb: int = HOST_RESERVE_MB,
) -> Tuple[Optional[Dict[str, Any]], str]:
    """``(reservation, "")`` when ``need`` fits, else ``(None, reason)``."""
    if not need:
        return {}, ""
    if telemetry_age > TELEMETRY_STALE_SEC:
        return None, f"telemetry {int(telemetry_age)}s old"
    held = reserved_totals(reservations)
    service_name = need.get("service") or ""
    if service_name and not need.get("service_autostart") and service_name not in (load.get("services") or {}):
        return None, f"{service_name} is not running here and the job has no start_recipe"
    service = (load.get("services") or {}).get(service_name) or {}
    burst_ram, burst_vram, burst_apps = _burst(load)
    reservation: Dict[str, Any] = {}

    ram_mb = int(need.get("ram_mb") or 0)
    if ram_mb:
        total = _gb_to_mb(load.get("ram_total_gb"))
        available = _gb_to_mb(load.get("ram_available_gb"))
        if total is None or available is None:
            return None, "worker reports no RAM telemetry (update Cuttle on it)"
        available += int(service.get("rss_mb") or 0)
        headroom = min(total - host_reserve_mb - held["ram_mb"], available - RAM_MARGIN_MB) - burst_ram
        if ram_mb > headroom:
            return None, _why(f"needs {ram_mb / 1024:.1f} GB RAM, {max(0, headroom) / 1024:.1f} GB free",
                              burst_apps if burst_ram else [], _users(load, "rss_mb", service_name))
        reservation["ram_mb"] = ram_mb

    vram_mb = int(need.get("vram_mb") or 0)
    gpu_slots = int(need.get("gpu_slots") or 0)
    if vram_mb or gpu_slots:
        # A GPU without both memory readings is unknown, never "0 MB used".
        gpus = [g for g in (load.get("gpus") or []) if isinstance(g, dict)
                and isinstance(g.get("vram_used_mb"), (int, float))
                and isinstance(g.get("vram_total_mb"), (int, float))]
        if not gpus:
            return None, "worker reports no GPU telemetry"
        best: Optional[Tuple[int, int]] = None
        widest = 0  # the most any free GPU slot offers, for the refusal
        for gpu in gpus:
            idx = int(gpu.get("index") or 0)
            if held["gpu_slots"].get(idx, 0) + gpu_slots > 1:
                continue
            total = int(gpu.get("vram_total_mb") or 0)
            used = int(gpu.get("vram_used_mb") or 0) - int((service.get("vram_mb") or {}).get(str(idx)) or 0)
            headroom = min(total - VRAM_MARGIN_MB - held["vram_mb"].get(idx, 0),
                           total - used - VRAM_MARGIN_MB) - burst_vram
            widest = max(widest, headroom)
            if headroom >= vram_mb and (best is None or headroom > best[1]):
                best = (idx, headroom)
        if best is None:
            busy = all(held["gpu_slots"].get(int(g.get("index") or 0), 0) for g in gpus)
            return None, "GPU busy with another job" if busy and gpu_slots else _why(
                f"needs {vram_mb / 1024:.1f} GB VRAM, {max(0, widest) / 1024:.1f} GB free",
                burst_apps if burst_vram else [], _users(load, "vram_mb", service_name))
        reservation.update({"gpu_index": best[0], "vram_mb": vram_mb, "gpu_slots": gpu_slots})
    if need.get("service"):
        reservation["service"] = need["service"]
    return reservation, ""
