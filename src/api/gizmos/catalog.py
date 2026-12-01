"""Gizmo type vocabulary.

A gizmo type owns three things: config validation, a default title, and how
to resolve live data for one instance. The store never interprets ``config``;
the shell renders by ``type``. Adding a type is one ``register_type`` call
here plus its renderer in ``src/web/js/gizmos/gizmos_model.js``.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional

from api.gizmos import usage


@dataclass(frozen=True)
class GizmoType:
    id: str
    label: str
    description: str
    icon: str
    normalize_config: Callable[[Dict[str, Any], Optional[Dict[str, Any]]], Dict[str, Any]]
    default_title: Callable[[Dict[str, Any]], str]
    resolve_data: Callable[[Dict[str, Any], bool], Dict[str, Any]]
    options: Callable[[], Dict[str, Any]] = field(default=lambda: {})

    def to_dict(self) -> Dict[str, Any]:
        return {"id": self.id, "label": self.label, "description": self.description,
                "icon": self.icon, "options": self.options()}


_TYPES: Dict[str, GizmoType] = {}


def register_type(spec: GizmoType) -> None:
    _TYPES[spec.id] = spec


def get(type_id: Any) -> Optional[GizmoType]:
    return _TYPES.get(str(type_id or "").strip().lower())


def all_types() -> List[GizmoType]:
    return list(_TYPES.values())


def types_payload() -> List[Dict[str, Any]]:
    return [t.to_dict() for t in _TYPES.values()]


# ── usage_meter ──────────────────────────────────────────────────────────────

USAGE_SHOW = ("remaining", "used")
# How a meter reads out: a dollar amount, a percent, or the provider default
# (``auto`` = amount for readout providers like OpenRouter, else percent).
USAGE_METRICS = ("auto", "amount", "percent")
# Display footprint on the blade bar and float/pop-out docks: the ring/card,
# a slim label + horizontal bar (``micro``), or the bar alone (``pico``).
USAGE_SIZES = ("regular", "micro", "pico")


def _truthy(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    return str(value or "").strip().lower() in ("1", "true", "yes", "on")


def _usage_config(raw: Dict[str, Any], existing: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    base = dict(existing or {})
    raw = raw if isinstance(raw, dict) else {}
    agent = str(raw.get("agent", base.get("agent", "")) or "").strip().lower()
    if not agent:
        known = [p["agent"] for p in usage.providers()]
        agent = known[0] if known else ""
    if usage.get_provider(agent) is None:
        known = ", ".join(p["agent"] for p in usage.providers())
        raise ValueError(f"unknown usage agent {agent!r} (known: {known})")
    window = str(raw.get("window", base.get("window", "tightest")) or "tightest").strip().lower()
    if window != "tightest" and not re.fullmatch(r"[a-z0-9_]{1,40}", window):
        raise ValueError("window must be 'tightest' or a window id like 'five_hour'")
    show = str(raw.get("show", base.get("show", "remaining")) or "remaining").strip().lower()
    if show not in USAGE_SHOW:
        raise ValueError("show must be 'remaining' or 'used'")
    metric = str(raw.get("metric", base.get("metric", "auto")) or "auto").strip().lower()
    if metric not in USAGE_METRICS:
        raise ValueError("metric must be 'auto', 'amount', or 'percent'")
    size = str(raw.get("size", base.get("size", "regular")) or "regular").strip().lower()
    if size not in USAGE_SIZES:
        raise ValueError("size must be one of: " + ", ".join(USAGE_SIZES))
    if "notify_on_unblock" in raw:
        notify = _truthy(raw.get("notify_on_unblock"))
    else:
        notify = _truthy(base.get("notify_on_unblock", False))
    out = {"agent": agent, "window": window, "show": show,
           "metric": metric, "notify_on_unblock": notify}
    if size != "regular":
        out["size"] = size
    if usage.has_billing(agent):
        # Agents with an API side: subscription, API, both, or the active side.
        billing = str(raw.get("billing") or "").strip().lower()
        if not billing and "api_credit" in raw:  # legacy Claude checkbox
            billing = "both" if _truthy(raw.get("api_credit")) else "subscription"
        billing = billing or (_billing(base) if base.get("agent") == agent else "subscription")
        if billing not in BILLING_VIEWS:
            raise ValueError("billing must be one of: " + ", ".join(BILLING_VIEWS))
        if billing != "subscription":
            out["billing"] = billing
    return out


BILLING_VIEWS = usage.BILLING_VIEWS


def _billing(config: Dict[str, Any]) -> str:
    """A meter's billing view; stored Claude configs may carry the old ``api_credit`` flag."""
    billing = str(config.get("billing") or "").strip().lower()
    if billing in BILLING_VIEWS:
        return billing
    return "both" if _truthy(config.get("api_credit")) else "subscription"


def _usage_title(config: Dict[str, Any]) -> str:
    provider = usage.get_provider(config.get("agent"))
    label = provider.label if provider else "Agent"
    if usage.has_billing(config.get("agent")) and _billing(config) == "api":
        return "Claude API credit" if config.get("agent") == "claude" else f"{label} API"
    return f"{label} usage"


def _usage_data(config: Dict[str, Any], refresh: bool) -> Dict[str, Any]:
    snap = usage.snapshot(config.get("agent"), force=refresh)
    if config.get("agent") == "claude":
        from api.agent_harness.agents.claude.api_fallback import claude_usage_view

        snap = claude_usage_view(snap, _billing(config))
    elif usage.has_billing(config.get("agent")):
        snap = usage.billing_view(snap, _billing(config))
    return snap


def _usage_options() -> Dict[str, Any]:
    return {"agents": usage.providers(), "show": list(USAGE_SHOW),
            "metrics": list(USAGE_METRICS), "sizes": list(USAGE_SIZES), "billing": list(BILLING_VIEWS)}


register_type(GizmoType(
    id="usage_meter",
    label="Usage meter",
    description="Plan budget left and when the next limit resets or unblocks — the /usage insight as a pinnable meter.",
    icon="⏱",
    normalize_config=_usage_config,
    default_title=_usage_title,
    resolve_data=_usage_data,
    options=_usage_options,
))


# Scoped composer gizmo. The Tasks transport carries chat identity and uses
# auth-owned durable rows; it must not enter the install-wide placement store.
def _tasks_config(raw, existing=None):
    from api.gizmos.tasks_model import normalize_tasks_payload
    return {**(existing or {}), **raw, **normalize_tasks_payload(raw if "items" in raw else existing)}


register_type(GizmoType(
    id="tasks", label="Tasks", icon="☑",
    description="Chat/project plans updated through the Gizmos API throughout an agent turn.",
    normalize_config=_tasks_config, default_title=lambda config: "Tasks",
    resolve_data=lambda config, refresh: config,
    options=lambda: {"docks": ["composer"], "scoped": True, "experimental": False},
))
