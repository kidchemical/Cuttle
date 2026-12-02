"""Host-side mesh intent helpers (agent-agnostic).

Heuristics only — no per-harness prompts. Used by `workers.plan` and (later)
automatic enqueue when `device_workers.auto_mesh` is enabled. Enabled mesh packs
add their own job kinds (``classify_intent`` / ``plan``, ``api.device_workers.packs``).
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional


_COPY_RE = re.compile(
    r"\b(copy|file_copy|transfer|sync)\b.*\b(laptop|desktop|worker|tower|pc|machine|device)\b"
    r"|\b(from|to)\s+(the\s+)?(laptop|desktop|tower|another\s+(machine|device|pc))\b",
    re.I,
)
_EXPLICIT_MESH_RE = re.compile(
    r"\b(use\s+workers?|worker\s+mesh|across\s+(devices?|machines?|pcs?)|"
    r"farm\s+(this|the|frames?)|distribute\s+(this|the|frames?|render))\b",
    re.I,
)


def _pack_kind(raw: str) -> Optional[Dict[str, Any]]:
    from api.device_workers import packs

    for pack in packs.intent_hooks():
        hit = pack.classify_intent(raw)
        if hit:
            return hit
    return None


def classify_message(text: str) -> Dict[str, Any]:
    raw = (text or "").strip()
    reasons: List[str] = []
    kind = "none"
    if not raw:
        return {"mesh": False, "kind": "none", "reasons": ["empty"], "confidence": 0.0}

    if _EXPLICIT_MESH_RE.search(raw):
        reasons.append("explicit_use_workers")
    conf = 0.0
    hit = _pack_kind(raw)
    if hit:
        kind = str(hit["kind"])
        reasons.append(str(hit["reason"]))
        conf = float(hit["confidence"])
    elif _COPY_RE.search(raw):
        kind = "file_copy"
        reasons.append("cross_device_copy")
        conf = 0.65

    mesh = bool(reasons)
    if kind == "none" and mesh:
        kind = "generic"
    if "explicit_use_workers" in reasons:
        conf = 0.9
    return {
        "mesh": mesh and conf >= 0.6,
        "kind": kind if mesh else "none",
        "reasons": reasons,
        "confidence": conf,
        "message_preview": raw[:200],
    }


def plan_from_message(
    text: str,
    *,
    workers: Optional[List[Dict[str, Any]]] = None,
    self_worker_id: str = "",
) -> Dict[str, Any]:
    """Return a mesh plan (does not enqueue)."""
    from api.device_workers import packs

    classification = classify_message(text)
    online = [w for w in (workers or []) if w.get("online")]
    remote_online = [
        w
        for w in online
        if not w.get("is_self") and str(w.get("worker_id") or "") != self_worker_id
    ]
    advice: List[str] = []
    if classification.get("mesh") and not remote_online and classification.get("kind") != "none":
        advice.append("mesh-worthy intent but no remote workers online — will stay local/host")
    out: Dict[str, Any] = {
        "success": True,
        "classification": classification,
        "online_workers": len(online),
        "online_remote": len(remote_online),
        "advice": advice,
        "next": "workers.submit" if classification.get("mesh") else "none",
    }
    for pack in packs.intent_hooks():
        extra = pack.plan(classification, online, self_worker_id) if hasattr(pack, "plan") else None
        if extra:
            advice.extend(extra.pop("advice", []))
            out.update(extra)
    return out


def auto_mesh_enabled() -> bool:
    try:
        from managers.settings_manager import get_settings_manager

        block = get_settings_manager().get_setting("device_workers") or {}
        if isinstance(block, dict) and "auto_mesh" in block:
            return bool(block.get("auto_mesh"))
    except Exception:
        pass
    return False
