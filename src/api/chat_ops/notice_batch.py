"""One wake turn for every notice a chat has waiting.

A ``notice`` operation is Cuttle telling a chat that background work ended (a
detached job, a Claude background task, a sub-agent batch). Each used to be its
own turn, so six helper processes of one browser launch exiting together woke
the agent six times in a row, each turn re-reading the whole context to say
"nothing new" (CH-002970).

* ``store.claim_notices`` folds every other pending notice for the chat into
  the one being dispatched (``payload.parts``), atomically, so racing pump
  threads cannot send them separately.
* ``text`` builds the turn at delivery time: the parts, how long each waited
  (a notice that sat behind a long turn may already be handled), and the next
  open Tasks item read now rather than when the notice was queued.

Job-end notices are queued ``SETTLE_SEC`` in the future, so ends that land a
poll apart while the chat is idle still share a turn.

Pure except ``tasks_line``.
"""

from __future__ import annotations

from typing import Any, Dict, List

# Job-end notices wait this long for company (unit watches poll every 15 s).
SETTLE_SEC = 20.0
# A notice delivered this long after it was queued says so.
STALE_SEC = 120.0
# /api/chat takes 20000 characters; leave room for the agent prefix.
MAX_CHARS = 19000
_FRAME_CHARS = 400


def part(op: Dict[str, Any]) -> Dict[str, Any]:
    """The foldable piece of one notice operation."""
    payload = op.get('payload') or {}
    return {'id': op.get('id'), 'label': str(payload.get('label') or 'Cuttle notice'),
            'text': str(payload.get('text') or ''), 'queued_at': payload.get('queued_at'),
            'continue_tasks': bool(payload.get('continue_tasks'))}


def parts(op: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Every notice an operation carries: its own, or the ones folded into it."""
    return list((op.get('payload') or {}).get('parts') or [part(op)])


def fits(current: List[Dict[str, Any]], more: List[Dict[str, Any]]) -> bool:
    """Whether ``more`` can join ``current`` without the turn outgrowing one message."""
    return sum(len(p.get('text') or '') + _FRAME_CHARS for p in [*current, *more]) <= MAX_CHARS


def label(items: List[Dict[str, Any]]) -> str:
    """Bubble label for a folded notice."""
    names = list(dict.fromkeys(p.get('label') or 'Cuttle notice' for p in items))
    if len(items) < 2:
        return names[0] if names else 'Cuttle notice'
    return f'{names[0]} ×{len(items)}' if len(names) == 1 else f'{len(items)} background notices'


def _age(item: Dict[str, Any], now: float) -> float:
    try:
        return max(0.0, float(now) - float(item.get('queued_at')))
    except (TypeError, ValueError):
        return 0.0


def _waited(sec: float) -> str:
    return f'{int(sec // 60)} min' if sec < 5400 else f'{sec / 3600:.1f} h'


def text(items: List[Dict[str, Any]], *, now: float, tasks_line: str = '') -> str:
    """The turn a chat is woken with for ``items`` (one or several notices)."""
    stale = [_age(p, now) >= STALE_SEC for p in items]
    out: List[str] = []
    if len(items) > 1:
        out.append(f'{len(items)} background notices for this chat arrived close together, so Cuttle '
                   'combined them into this one turn. Answer them in one reply; one line is enough for '
                   'any that needs no action.')
    for n, (item, old) in enumerate(zip(items, stale), 1):
        waited = f' (queued {_waited(_age(item, now))} ago)' if old else ''
        if len(items) > 1:
            out.append(f'--- {n} of {len(items)}: {item.get("label")}{waited} ---\n{item.get("text") or ""}'.rstrip())
        else:
            out.append(str(item.get('text') or '').rstrip())
    if any(stale):
        longest = _waited(max(_age(p, now) for p in items))
        which = 'This notice waited' if len(items) == 1 else 'Some of these waited up to'
        out.append(f'{which} {longest} behind other turns in this chat. If a later turn already dealt with '
                   'it, say so in one line and do not redo the work.')
    if tasks_line:
        out.append(tasks_line)
    return '\n\n'.join(p for p in out if p).strip()[:MAX_CHARS]


def tasks_line(chat_session_id: Any, items: List[Dict[str, Any]]) -> str:
    """Next open Tasks item for the chat, when a part asked for it; read at delivery."""
    if not any(p.get('continue_tasks') for p in items):
        return ''
    try:
        from api.agent_harness.background_handoff import tasks_continue_line

        return tasks_continue_line(chat_session_id)
    except Exception:
        return ''
