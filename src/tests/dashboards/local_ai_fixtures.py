"""Fictional install-local build rows for the local-AI builds dashboard."""


def _build(n):
    return {
        "id": f"example-build-{n}", "name": f"Example Build {n}", "vendor": "Example Vendor",
        "approach": "workstation", "availability": "In stock", "verified_at": "2026-01-01T00:00:00+00:00",
        "price_usd": 1000 * n, "price_basis": "example listing", "memory_gb": 32 * n,
        "single_device_memory_gb": 32, "typical_draw_w": 300, "measured_tps": None,
        "cost_score": 50 + n, "efficiency_score": 50, "capacity_score": 50, "speed_score": 50,
        "compatibility_score": 50,
        "listing": {"label": "Example store", "url": f"https://example.com/build-{n}"},
        "parts": [{"role": role, "name": f"Example {role}", "url": "https://example.com/spec", "note": ""}
                  for role in ("System", "CPU", "GPU", "Memory", "Storage")],
    }


BUILDS = [_build(n) for n in range(1, 6)]


def write_personal_builds():
    """Install the fictional rows in the current Cuttle home's personal overlay."""
    import json

    from core.runtime_paths import personal_dir

    path = personal_dir() / "dashboards" / "local-ai-builds.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(BUILDS), encoding="utf-8")
    return path
