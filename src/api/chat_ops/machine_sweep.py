"""The two System care sweeps of a supervision check-in, and the host signals
behind three wake triggers. ``processes`` ("Clean up leftover processes") owns
job hygiene; ``memory`` ("Watch machine memory") owns machine resources.

The host measures; the supervisor decides. One read per check gathers, for the
supervised chat and its sub-agents (the *lineage*):

* jobs it still runs: watched units and pids (``api.job_watch`` records, with
  systemd SubState and armed timers), background waits, and when each last
  showed progress (its status/activity file or the unit's journal);
* GPU compute apps (``nvidia-smi``) and Unity Editors, with the agent chat that
  owns each, so two heavy jobs running at once are visible;
* disk free on the chat's checkout and the Cuttle home;
* armed transient systemd user timers (``systemd-run --on-calendar``) on this
  machine, and active mesh jobs on other paired machines;
* detached jobs of the lineage that finished recently (``recent_unit_results``).

Gated per toggle: with ``processes`` on, the jobs, finished jobs, timers and
mesh jobs ride in the check-in as the **Job hygiene sweep**; with ``memory`` on,
memory, disk and GPU/VRAM as **Machine resources** (and low disk wakes the
supervisor once per episode). Each section says what to do. Independently, three checkpoints read the
same data: ``log_stalled`` (a running job's progress signal stopped for N min),
``gpu_overlap`` (two agent-owned GPU apps or Unity Editors at once, one of them
the lineage's) and ``job_finished`` (a detached job ended and its chat is not
working). Each fires once per occurrence; the schedule result keeps what was told.

The pure part takes plain dicts; ``read`` is the only function that touches the
machine and never raises.
"""
from __future__ import annotations

import os
import shutil
import time
from typing import Any, Dict, Iterable, List, Mapping, Optional, Tuple

# Disk free below both of these counts as low (a 10 TB disk at 5% is still roomy).
DISK_LOW_BYTES = 10 * 1024 ** 3
DISK_LOW_PERCENT = 5
# A finished job's chat gets this long to pick up its resume turn before the
# supervisor is woken about it.
JOB_FINISHED_GRACE_SEC = 90
DEFAULT_STALL_MIN = 20
_UNITY = ('unity', 'unity.exe')
# GPU apps no agent started are listed only from this size up.
_FOREIGN_GPU_MIN_MB = 500
_MAX_ROWS = 12


# -- pure ----------------------------------------------------------------------


def _owners(owners: Iterable[Mapping[str, Any]]):
    for owner in owners or ():
        yield owner
        yield from _owners(owner.get('children') or ())


def _nodes(node: Mapping[str, Any]):
    yield node
    for child in node.get('children') or ():
        yield from _nodes(child)


def lineage_owners(tree: Mapping[str, Any], chats: Iterable[Any]) -> List[Mapping[str, Any]]:
    wanted = {str(c) for c in chats}
    return [o for o in _owners(tree.get('owners')) if str(o.get('chat_session_id')) in wanted]


def jobs(tree: Mapping[str, Any], chats: Iterable[Any]) -> List[Dict[str, Any]]:
    """The lineage's watched jobs and background waits, one row each."""
    rows = []
    for owner in lineage_owners(tree, chats):
        for w in owner.get('watches') or ():
            rows.append({'handle': owner.get('handle') or '', 'kind': w.get('kind') or 'job',
                         'job_id': w.get('job_id') or '', 'label': str(w.get('label') or '')[:120],
                         'unit': w.get('unit') or '', 'pid': int(w.get('pid') or 0),
                         'sub_state': w.get('sub_state') or '', 'scheduled': bool(w.get('scheduled')),
                         'starts_at': w.get('starts_at'), 'started_at': _ts(w.get('started_at'))})
        for w in owner.get('waits') or ():
            rows.append({'handle': owner.get('handle') or '', 'kind': 'wait', 'job_id': '',
                         'label': str(w.get('label') or w.get('command') or 'background wait')[:120],
                         'unit': '', 'pid': int(w.get('pid') or 0), 'sub_state': 'waiting',
                         'scheduled': False, 'starts_at': None, 'started_at': _ts(w.get('started_at'))})
    return rows


def _ts(value: Any) -> Optional[float]:
    try:
        return float(value) if value not in (None, '') else None
    except (TypeError, ValueError):
        return None


def stalled(rows: Iterable[Mapping[str, Any]], minutes: int, now: float) -> List[Dict[str, Any]]:
    """Running jobs whose progress signal is older than ``minutes``.

    Only jobs with a signal count (``progress_at``): a job that never reported
    progress cannot be told apart from one that is quiet by design."""
    out = []
    for row in rows:
        at = row.get('progress_at')
        if row.get('scheduled') or not at or row.get('kind') == 'wait':
            continue
        if now - float(at) >= minutes * 60:
            out.append({**row, 'quiet_min': int((now - float(at)) // 60)})
    return out


def heavy(tree: Mapping[str, Any], gpu_apps: Iterable[Mapping[str, Any]], chats: Iterable[Any]) -> List[Dict[str, Any]]:
    """GPU compute apps and Unity Editors, each with the agent chat that owns it
    (``handle`` '' for one no agent started). ``root`` is the owning process tree's root."""
    mine = {str(c) for c in chats}
    owner_of: Dict[int, Tuple[Mapping[str, Any], int]] = {}
    editors = []
    for owner in _owners(tree.get('owners')):
        for root in owner.get('processes') or ():
            for node in _nodes(root):
                pid = int(node.get('pid') or 0)
                owner_of[pid] = (owner, int(root.get('pid') or 0))
                if str(node.get('name') or '').lower() in _UNITY:
                    editors.append((owner, int(root.get('pid') or 0), node))
    rows: Dict[Tuple[str, int], Dict[str, Any]] = {}
    for app in gpu_apps or ():
        pid = int(app.get('pid') or 0)
        owner, root = owner_of.get(pid, ({}, pid))
        if not owner and int(app.get('used_mb') or 0) < _FOREIGN_GPU_MIN_MB:
            continue  # a browser's or desktop's small GPU process is not a job
        key = (str(owner.get('chat_session_id') or ''), root)
        row = rows.setdefault(key, {'handle': owner.get('handle') or '', 'pid': pid, 'root': root,
                                    'name': app.get('name') or '', 'kind': 'gpu', 'used_mb': 0,
                                    'mine': key[0] in mine})
        row['used_mb'] += int(app.get('used_mb') or 0)
    for owner, root, node in editors:
        key = (str(owner.get('chat_session_id') or ''), root)
        row = rows.setdefault(key, {'handle': owner.get('handle') or '', 'pid': int(node.get('pid') or 0),
                                    'root': root, 'name': node.get('name') or 'Unity', 'kind': 'editor',
                                    'used_mb': 0, 'mine': key[0] in mine})
        if row['kind'] == 'gpu':
            row['kind'] = 'editor'  # an Editor on the GPU: name it as the Editor
            row['name'] = node.get('name') or row['name']
    return sorted(rows.values(), key=lambda r: (not r['mine'], -r['used_mb']))


def overlap(rows: Iterable[Mapping[str, Any]]) -> List[Mapping[str, Any]]:
    """Agent-owned heavy jobs when two or more run at once and one is the lineage's; else []."""
    agent = [r for r in rows if r.get('handle')]
    return agent if len(agent) >= 2 and any(r.get('mine') for r in agent) else []


def disk_low(usage: Mapping[str, Any]) -> bool:
    total, free = int(usage.get('total') or 0), int(usage.get('free') or 0)
    return bool(total) and free < DISK_LOW_BYTES and free * 100 / total < DISK_LOW_PERCENT


def finished_news(receipts: Iterable[Mapping[str, Any]], seen_ts: float, now: float,
                  working: Iterable[str]) -> Tuple[List[Mapping[str, Any]], float]:
    """Finished detached jobs to tell about, and the new ``seen`` mark.

    A receipt younger than the grace is held back (its chat may still pick it up);
    one whose chat is working now is dropped silently."""
    busy = set(working)
    news, mark = [], seen_ts
    for r in sorted(receipts, key=lambda x: float(x.get('finished_ts') or 0)):
        ts = float(r.get('finished_ts') or 0)
        if ts <= seen_ts:
            continue
        if now - ts < JOB_FINISHED_GRACE_SEC:
            break
        mark = ts
        if str(r.get('chat_session_id')) not in busy:
            news.append(r)
    return news, mark


def _size(n: Any) -> str:
    n = float(n or 0)
    return f'{n / 1024 ** 4:.1f} TB' if n >= 1024 ** 4 else f'{n / 1024 ** 3:.1f} GB'


def _ago(ts: Any, now: float) -> str:
    sec = max(0, int(now - float(ts))) if ts else 0
    return f'{sec // 3600}h{sec % 3600 // 60:02d}m' if sec >= 3600 else f'{sec // 60}m'


def _clock(ts: Any) -> str:
    try:
        return time.strftime('%a %H:%M', time.localtime(float(ts)))
    except (TypeError, ValueError, OverflowError):
        return '?'


def _job_line(row: Mapping[str, Any], now: float) -> str:
    what = f"unit `{row['unit']}`" if row.get('unit') else (f"PID {row['pid']}" if row.get('pid') else row['kind'])
    if row.get('scheduled'):
        state = f"scheduled for {_clock(row.get('starts_at'))}"
    else:
        state = (f"running {_ago(row['started_at'], now)}" if row.get('started_at') else 'running')
        if row.get('progress_at'):
            state += f", last progress {_ago(row['progress_at'], now)} ago"
    return f"- {row['handle']} {what}: {row['label']} · {state}"


def checkpoint_lines(cid: str, items: List[Mapping[str, Any]], now: float) -> List[str]:
    if cid == 'log_stalled':
        return [_job_line(r, now).lstrip('- ') + f" (quiet {r['quiet_min']} min)" for r in items]
    if cid == 'gpu_overlap':
        return [f"{r['handle']} {'Unity Editor' if r['kind'] == 'editor' else 'GPU app'} `{r['name']}` PID {r['pid']}"
                + (f" · {r['used_mb']} MB VRAM" if r.get('used_mb') else '') for r in items]
    out = []
    for r in items:
        o = r.get('outcome') or {}
        out.append(f"CH-{int(r['chat_session_id']):06d} `{r.get('unit') or r.get('id')}`: {o.get('label') or o.get('state')}"
                   f" ({_ago(r.get('finished_ts'), now)} ago; resume turn {r.get('handoff') or 'unknown'})")
    return out


def section(m: Optional[Mapping[str, Any]], *, now: Optional[float] = None) -> List[str]:
    """Check-in lines: the job-hygiene sweep and the machine-resources picture,
    each only when its System care toggle is on ([] when both are off)."""
    if not m:
        return []
    now = now or time.time()
    lines: List[str] = []
    h = m.get('hygiene')
    if h is not None:
        lines += ['', '**Job hygiene sweep** (Clean up leftover processes is on): before you end this turn, check '
                  'the jobs below and act on anything wrong: a job stuck or running away (a log that stopped '
                  'moving, a Unity Editor left in Play mode, a script waiting on itself), a timer or scheduled '
                  'task that will fire again after its job is done, a chat still "waiting for" work that already '
                  'finished. End or disable only what this job started and nothing still needs; ask the chat when '
                  'you cannot tell. For other machines (ssh, Windows scheduled tasks), check them yourself when '
                  'this chat started work there.']
        jrows = h.get('jobs') or []
        lines.append(f'- Jobs of this chat and its sub-agents: {len(jrows)}' + (':' if jrows else '.'))
        lines += ['  ' + _job_line(r, now) for r in jrows[:_MAX_ROWS]]
        for r in h.get('finished') or ():
            lines.append('- Finished: ' + checkpoint_lines('job_finished', [r], now)[0])
        timers = h.get('timers') or []
        if timers:
            lines.append('- Armed one-off timers on this machine (systemd-run): ' + '; '.join(
                f"`{t['unit']}` next {_clock(t['next_ts'])}" for t in timers[:_MAX_ROWS]))
        mesh = h.get('mesh') or []
        if mesh:
            lines.append('- Mesh jobs on other machines: ' + '; '.join(
                f"{j.get('label')} {j.get('short_id')} on {j.get('target') or 'unclaimed'} ({j.get('status')}, "
                f"{_ago(j.get('started_at'), now) if j.get('started_at') else 'not started'})" for j in mesh[:_MAX_ROWS]))
    r_ = m.get('resources')
    if r_ is not None:
        lines += ['', '**Machine resources** (Watch machine memory is on): RAM, VRAM and disk as the host measured '
                  'them. When one runs short, find what of this job holds it and free it; do not change machine '
                  'memory settings (swap, sysctl, OOM policy): tell the user instead.']
        mem = r_.get('memory') or {}
        if mem.get('total'):
            lines.append(f"- Memory: {_size(mem['available'])} of {_size(mem['total'])} available"
                         + (f", swap {round(mem['swap_used'] * 100 / mem['swap_total'])}% used"
                            if mem.get('swap_total') else ''))
        for d in r_.get('disks') or ():
            lines.append(f"- Disk `{d['path']}`: {_size(d['free'])} free of {_size(d['total'])}"
                         + (' · **low**' if d.get('low') else ''))
        rows = r_.get('heavy') or []
        if rows:
            lines.append('- GPU / Editor: ' + '; '.join(
                f"{x['handle'] or 'not an agent'} {'Unity Editor' if x['kind'] == 'editor' else '`' + x['name'] + '`'}"
                f" PID {x['pid']}" + (f" {x['used_mb']} MB VRAM" if x.get('used_mb') else '') for x in rows[:_MAX_ROWS]))
        elif r_.get('gpu_read'):
            lines.append('- GPU / Editor: nothing running.')
    return lines


# -- effects -------------------------------------------------------------------


def _mtime(path: Any) -> Optional[float]:
    try:
        return os.path.getmtime(path)
    except (OSError, TypeError, ValueError):
        return None


def _journal_last(unit: str) -> Optional[float]:
    import subprocess
    exe = shutil.which('journalctl')
    if not exe or not unit:
        return None
    try:
        out = subprocess.run([exe, '--user', '-u', unit, '-n', '1', '-o', 'short-unix', '--no-pager', '-q'],
                             capture_output=True, text=True, timeout=10, encoding='utf-8', errors='replace')
        return float(out.stdout.split()[0]) if out.returncode == 0 and out.stdout.strip() else None
    except (OSError, subprocess.SubprocessError, ValueError, IndexError):
        return None


def progress_at(row: Mapping[str, Any]) -> Optional[float]:
    """Latest progress signal of a job: its status/activity file or its unit's journal.

    A status file written only at registration is not a signal."""
    from api import job_watch
    marks = []
    if row.get('job_id'):
        status = _mtime(job_watch.status_path(row['job_id']))
        if status and row.get('started_at') and status - float(row['started_at']) > 5:
            marks.append(status)
        marks.append(_mtime(job_watch._activity_path(row['job_id'])))
    if row.get('unit'):
        marks.append(_journal_last(row['unit']))
    marks = [m for m in marks if m]
    return max(marks) if marks else None


def _nvidia_apps() -> Tuple[bool, List[Dict[str, Any]]]:
    """(read, [{pid, name, used_mb}]); (False, []) without NVIDIA."""
    from api.device_workers import capabilities
    if not shutil.which('nvidia-smi'):
        return False, []
    out = []
    for line in capabilities._nvidia_smi('--query-compute-apps=pid,process_name,used_memory').splitlines():
        cells = [c.strip() for c in line.split(',')]
        if len(cells) >= 3:
            # process_name is a whole command line (commas included): keep the program name.
            name = os.path.basename(','.join(cells[1:-1]).split(' ')[0])[:60]
            try:
                out.append({'pid': int(cells[0]), 'name': name, 'used_mb': int(float(cells[-1]))})
            except ValueError:
                continue
    return True, out


def _timers() -> List[Dict[str, Any]]:
    """Armed transient user timers (``systemd-run --on-calendar``); [] off Linux."""
    folder = f'/run/user/{os.getuid()}/systemd/transient' if hasattr(os, 'getuid') else ''
    if not folder or not os.path.isdir(folder):
        return []
    from api.job_watch import timer_state
    out = []
    for name in sorted(os.listdir(folder)):
        if not name.endswith('.timer'):
            continue
        st = timer_state(name[:-len('.timer')] + '.service')
        if st.get('waiting'):
            out.append({'unit': name, 'next_ts': st.get('next_ts')})
    return out


def _disks(paths: Iterable[str]) -> List[Dict[str, Any]]:
    out, seen = [], set()
    for path in paths:
        if not path or not os.path.exists(path):
            continue
        try:
            dev = os.stat(path).st_dev
            if dev in seen:
                continue
            seen.add(dev)
            u = shutil.disk_usage(path)
        except OSError:
            continue
        row = {'path': path, 'total': u.total, 'free': u.free}
        row['low'] = disk_low(row)
        out.append(row)
    return out


def _receipts(chats: Iterable[Any]) -> List[Dict[str, Any]]:
    from api.job_watch import recent_unit_results
    out = []
    for chat in chats:
        try:
            out += recent_unit_results(chat, limit=10)
        except Exception:
            continue
    return out


def wanted(cfg: Mapping[str, Any]) -> Dict[str, bool]:
    from api.chat_ops import brief
    points = cfg.get('checkpoints') or {}
    care = brief.system(cfg.get('system'))
    return {'hygiene': care['processes'], 'resources': care['memory'], 'log_stalled': 'log_stalled' in points,
            'gpu_overlap': 'gpu_overlap' in points, 'job_finished': 'job_finished' in points}


def read(cfg: Mapping[str, Any], chats: List[Any], tree: Optional[Mapping[str, Any]], previous: Mapping[str, Any],
         *, checkout: str = '', memory: Optional[Mapping[str, Any]] = None,
         now: Optional[float] = None) -> Dict[str, Any]:
    """``{machine, hits, alert, tracking}``: the sweep picture (``{hygiene, resources}``,
    each None while its toggle is off; None when both are), checkpoint hits
    ``[(cid, lines)]``, whether a disk alarm wakes the supervisor, and what the
    schedule result keeps. Never raises."""
    now = time.time() if now is None else now
    on = wanted(cfg)
    out: Dict[str, Any] = {'machine': None, 'hits': [], 'alert': False, 'tracking': {}}
    if not any(on.values()):
        return out
    try:
        if tree is None:
            from api.chat_ops import system_care
            tree = system_care._work_tree()
    except Exception:
        tree = {}
    points = cfg.get('checkpoints') or {}
    rows = jobs(tree, chats)
    if on['hygiene'] or on['log_stalled']:
        for row in rows:
            if not row['scheduled'] and row['kind'] != 'wait':
                try:
                    row['progress_at'] = progress_at(row)
                except Exception:
                    row['progress_at'] = None
    heavy_rows, gpu_read = [], False
    if on['resources'] or on['gpu_overlap']:
        try:
            gpu_read, apps = _nvidia_apps()
        except Exception:
            apps = []
        heavy_rows = heavy(tree, apps, chats)
    working = {str(o.get('chat_session_id')) for o in lineage_owners(tree, chats) if o.get('state') == 'running'}
    finished: List[Mapping[str, Any]] = []
    if on['hygiene'] or on['job_finished']:
        seen_ts = previous.get('jobs_finished_seen')
        receipts = _receipts(chats)
        if seen_ts is None:
            # First look: what already finished is the baseline, never news.
            out['tracking']['jobs_finished_seen'] = max([now - JOB_FINISHED_GRACE_SEC]
                                                        + [float(r.get('finished_ts') or 0) for r in receipts])
        else:
            finished, mark = finished_news(receipts, float(seen_ts), now, working)
            out['tracking']['jobs_finished_seen'] = mark
    if on['log_stalled']:
        minutes = int((points.get('log_stalled') or {}).get('minutes') or DEFAULT_STALL_MIN)
        quiet = stalled(rows, minutes, now)
        # One report per quiet episode: the id carries the last progress time.
        key = lambda r: f"{r['job_id'] or r['unit']}@{int(r['progress_at'])}"  # noqa: E731
        told = previous.get('stalled_reported') or []
        new = [r for r in quiet if key(r) not in told]
        ids = sorted(key(r) for r in quiet)
        if new:
            out['hits'].append(('log_stalled', checkpoint_lines('log_stalled', new, now)))
        out['tracking']['stalled_reported'] = ids
    if on['gpu_overlap']:
        both = overlap(heavy_rows)
        key = sorted(f"{r['handle']}:{r['root']}" for r in both)
        if both and key != (previous.get('overlap_reported') or []):
            out['hits'].append(('gpu_overlap', checkpoint_lines('gpu_overlap', both, now)))
        out['tracking']['overlap_reported'] = key
    if on['job_finished'] and finished:
        out['hits'].append(('job_finished', checkpoint_lines('job_finished', list(finished), now)))
    picture: Dict[str, Any] = {'hygiene': None, 'resources': None}
    if on['hygiene']:
        try:
            timers = _timers()
        except Exception:
            timers = []
        picture['hygiene'] = {'jobs': rows, 'finished': list(finished), 'timers': timers,
                              'mesh': list(tree.get('mesh') or [])}
    if on['resources']:
        from core.runtime_paths import cuttle_home
        try:
            home = str(cuttle_home())
        except Exception:
            home = ''
        disks = _disks([checkout, home])
        low = any(d['low'] for d in disks)
        out['alert'] = low and not previous.get('disk_alerted')
        out['tracking']['disk_alerted'] = low
        picture['resources'] = {'memory': dict(memory or {}), 'disks': disks, 'heavy': heavy_rows,
                                'gpu_read': gpu_read}
    if on['hygiene'] or on['resources']:
        out['machine'] = picture
    return out
