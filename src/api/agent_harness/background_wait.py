"""Detached background waits: a harness turn that ends while its CLI still works.

Claude Code can finish a root ``result`` while its own background tasks
(``Bash`` with ``run_in_background``, ``Monitor``, …) are still running; the CLI
answers again once one finishes. Instead of holding the chat busy for the whole
wait, the turn ends with its reply plus a watch card (``api.job_watch`` status
file, the standard watch/progress card), and the CLI keeps running detached:

* ``BackgroundWait.start`` writes the running status and returns the card markup
  the CLI tool appends to the first reply.
* each later root ``result`` is ``followup`` → a new assistant bubble, persisted
  through the same saver that persisted the first one (``bind_saver``, called by
  ``api.chat_turn_persist``); follow-ups that arrive before that bind wait here.
* ``finish`` marks the card done/failed and may post a closing notice bubble.
* ``steer_detached`` lets ``/api/chat`` (``api.chat_coordinator``) put the next
  message into the still-open run through ``api.agent_harness.steer`` instead of
  starting a second ``claude --resume`` on the same session.
* the run has two phases. **Waiting** (nothing but a background task runs):
  the chat is idle and the live-status card shows the task. **Working** (the
  CLI answers a steer or follows up on a finished task): the CLI's activity
  lines go to ``api.chat_live_status`` flagged ``followup`` (``status_sink`` is
  the adapter's status queue after the hand-off; ``working`` / ``waiting``
  switch phases), so every device shows the ordinary typing bubble with the
  live status line until the answer lands as its own bubble. While working,
  ``api.chat_delivery.try_begin`` refuses a second turn (composer steers or
  queues) so a new run cannot kill the CLI mid-answer; ``note_answer`` buffers
  the latest full root assistant text and ``finish`` salvages it as a follow-up
  bubble when the process dies before a root ``result``.

The CLI process stays registered in ``api.chat_run_registry`` (Stop / chat
deletion kill it) and the job id is bound to the chat so ``/api/chat-cancel``
cancels it; the card's own Stop kills the recorded pid via ``job_watch``.

State is process-lifetime (the runs die with Flask). Off switch: settings
``agent_background_detach`` → ``{"claude": false}`` or env
``CUTTLE_BACKGROUND_DETACH=0``: the turn then ends at its reply and the
still-running work is handed off (``background_handoff``), never waited on.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import threading
import time
from datetime import datetime
from typing import Any, Callable, Dict, List, Optional

DETACHABLE_AGENTS = ("claude", "antigravity")
# Keys that describe one bubble only; follow-ups never inherit them.
_PER_BUBBLE = frozenset({
    "response", "output", "usage", "cost", "success", "type", "error", "steered",
    "background_job", "drift_warning", "meta_command", "undelivered_steers",
    "postprocessing", "message_id", "turn_row_slot",
})
_FINISHED_TTL_SEC = 3600.0

_lock = threading.Lock()
_active: Dict[str, "BackgroundWait"] = {}


def detach_enabled(agent_id: str) -> bool:
    """True unless the env kill switch or the per-agent setting turns detaching off."""
    agent = (agent_id or "").strip().lower()
    if agent not in DETACHABLE_AGENTS:
        return False
    if (os.getenv("CUTTLE_BACKGROUND_DETACH") or "").strip().lower() in ("0", "false", "off", "no"):
        return False
    try:
        from managers.settings_manager import get_settings_manager

        cfg = get_settings_manager().get_setting("agent_background_detach", None)
    except Exception:
        cfg = None
    if isinstance(cfg, dict) and agent in cfg:
        return bool(cfg.get(agent))
    return True


def _key(chat_session_id: Any) -> str:
    try:
        from api.cuttle_ui_capabilities import numeric_chat_session_id

        num = numeric_chat_session_id(chat_session_id)
    except Exception:
        num = None
    return str(num) if num is not None else str(chat_session_id or "").strip()


def waiting_label(tasks: List[str]) -> str:
    names = [t for t in tasks if t] or ["background task"]
    more = f" (+{len(names) - 1} more)" if len(names) > 1 else ""
    return f"Waiting on: {names[0]}{more}"


class BackgroundWait:
    """One detached wait: its watch status, follow-up bubbles and end state."""

    def __init__(self, chat_session_id: Any, agent_id: str = "claude", *, label: str = "Claude Code"):
        self.chat_session_id = chat_session_id
        self.agent_id = agent_id
        self.label = label
        self.key = _key(chat_session_id)
        slug = re.sub(r"[^a-zA-Z0-9]+", "-", self.key).strip("-")[:24] or "chat"
        self.job_id = f"{agent_id}-bg-{slug}-{secrets.token_hex(3)}"
        self._lock = threading.Lock()
        self._state: Optional[str] = None  # None until start → running → done/failed
        self._started_at = ""
        self._started_ts = 0.0  # epoch: started_at is naive local time (ambiguous across DST)
        self._t0 = 0.0
        self._ended_at = 0.0
        self._pid: Optional[int] = None
        self._sink: Optional[Callable[[Dict[str, Any]], None]] = None
        self._base: Dict[str, Any] = {}
        self._pending: List[Dict[str, Any]] = []
        self._phase = "waiting"  # waiting (idle chat, card) | working (typing bubble)
        # The answer's row while working (api.chat_turn_row, slot per job).
        self._row: Optional[Dict[str, Any]] = None
        # Full root assistant text while working (salvaged on kill before result).
        self._answer_buf: Optional[str] = None
        # Run-log events before the first reply's query id is known (bind).
        self._log_pending: List[Dict[str, Any]] = []
        # This run's own steer registration (api.agent_harness.steer): a send
        # into the wait must reach *this* CLI, never a replacement's.
        self.steer_token: Optional[int] = None

    def claim_steer(self, token: Optional[int]) -> None:
        """The CLI's steer registration token (None once it unregisters)."""
        self.steer_token = token

    # -- CLI side ---------------------------------------------------------

    def start(self, tasks: List[str], *, pid: Optional[int]) -> str:
        """Begin the wait; returns the watch-card markup for the first reply."""
        self._started_at = datetime.now().isoformat(timespec="seconds")
        self._started_ts = time.time()
        self._t0 = time.monotonic()
        self._pid = int(pid) if pid else None
        self._write("running", waiting_label(tasks))
        with self._lock:
            self._state = "running"
        self.log("status", f"Reply saved; {self.label} keeps running in the background. {waiting_label(tasks)}")
        _purge_finished()
        with _lock:
            _active[self.job_id] = self
        try:
            from api.chat_run_registry import attach_job

            attach_job(self.chat_session_id, self.job_id)
        except Exception:
            pass
        return self._card()

    @property
    def running(self) -> bool:
        return self._state == "running"

    @property
    def base_turn(self) -> str:
        """Turn id (query id) of the turn this detached run still belongs to.

        A steer into this wait joins that turn, and its receipt is fenced
        against it (``api.agent_harness.steer_receipts``).
        """
        with self._lock:
            return str((self._base or {}).get("query_id") or "")

    def progress(self, label: str) -> None:
        if self.running:
            self._write("running", label)

    # -- phases: what the open chat shows ----------------------------------

    @property
    def phase(self) -> str:
        return self._phase

    def working(self, label: str, *, force: bool = False) -> None:
        """The CLI is producing an answer: publish live status (typing bubble).

        Idempotent while already working unless ``force`` (an explicit event
        such as a steer echo replaces the current line). While working,
        ``api.chat_delivery`` treats the chat as busy so a new turn cannot
        kill this CLI mid-answer.
        """
        if not self.running:
            return
        if self._phase == "working" and not force:
            return
        self._phase = "working"
        self._open_row()
        self._publish(label)

    def waiting(self, label: str) -> None:
        """Only background tasks run: clear live status, show ``label`` on the card."""
        self._phase = "waiting"
        self._answer_buf = None
        self._clear_live()
        self.progress(label)

    def note_answer(self, text: str) -> None:
        """Buffer the latest completed root assistant text for kill salvage.

        Receipts still clip to 280 characters separately; this keeps the full
        text so ``finish`` can post a follow-up bubble when the process dies
        before a root ``result``.
        """
        body = (text or "").strip()
        if not body or not self.running or self._phase != "working":
            return
        with self._lock:
            self._answer_buf = body

    def _take_answer_buf(self) -> Optional[str]:
        with self._lock:
            text = self._answer_buf
            self._answer_buf = None
        return (text or "").strip() or None

    def status_sink(self) -> "_StatusSink":
        """A status-queue stand-in for the adapter's activity emitter after the hand-off."""
        return _StatusSink(self)

    def followup(self, text: str, *, usage: Optional[Dict[str, Any]] = None,
                 errors: Optional[List[str]] = None) -> None:
        """Persist one later CLI answer as its own assistant bubble.

        The working phase ends here: the bubble is saved first, then live
        status clears, so a client that polls on the idle transition finds
        the new row.
        """
        with self._lock:
            self._answer_buf = None
        try:
            self._persist_followup(text, usage=usage, errors=errors)
        finally:
            self._phase = "waiting"
            self._close_row()
            self._clear_live()

    def _persist_followup(self, text: str, *, usage: Optional[Dict[str, Any]],
                          errors: Optional[List[str]]) -> None:
        body_text = (text or "").strip() or (errors[0] if errors else "")
        if not body_text:
            return
        self.log("writing", body_text)
        body: Dict[str, Any] = {
            "success": True,
            "response": body_text,
            "type": f"{self.agent_id}_error" if errors else f"{self.agent_id}_command",
            "background_followup": self.job_id,
        }
        if self._row:
            # The bubble the working phase showed: the answer lands in its row.
            body["turn_row_slot"] = self._row_slot
        clean_usage = {k: v for k, v in (usage or {}).items()
                       if k in ("prompt_tokens", "completion_tokens", "total_tokens", "context_tokens",
                                "cache_read_tokens", "cache_write_tokens", "cost") and v is not None}
        if clean_usage:
            body["usage"] = clean_usage
            if clean_usage.get("cost") is not None:
                body["cost"] = clean_usage["cost"]
        with self._lock:
            sink = self._sink
            if sink is None:
                self._pending.append(body)
                return
            base = self._base
        _deliver(sink, base, body)

    def finish(self, state: str, label: str, *, notice: str = "") -> None:
        """End the wait: terminal card state plus an optional closing bubble.

        A wait the card's own Stop already cancelled keeps that status and
        posts nothing.
        """
        with self._lock:
            if self._state in ("done", "failed"):
                return
            self._state = state
            self._ended_at = time.monotonic()
        card_stopped = stopped = False
        try:
            from api.job_watch import read_status

            card_stopped = bool((read_status(self.job_id) or {}).get("cancelled"))
        except Exception:
            pass
        try:
            from api.chat_run_registry import is_run_cancelled

            # Stop / chat deletion may kill the CLI before its run sees the flag.
            stopped = is_run_cancelled(self.chat_session_id)
        except Exception:
            pass
        self.log("status", "Background run stopped" if (stopped or card_stopped)
                 else f"Background run ended: {label}")
        # Kill / Stop before a root result: post the buffered answer so the
        # steer reply is not left as a 280-char receipt excerpt only.
        salvaged = self._take_answer_buf()
        if salvaged:
            self.followup(salvaged)
        if stopped and not card_stopped:
            self._write("failed", "Stopped", final=True)
        elif not card_stopped:
            self._write(state, label, final=True)
            if notice:
                self.followup(notice)
        self._phase = "waiting"
        self._answer_buf = None
        self._close_row(status="cancelled" if stopped else "skipped")
        self._clear_live()
        try:
            from api.chat_run_registry import clear_session_jobs

            clear_session_jobs(self.chat_session_id, self.job_id)
        except Exception:
            pass
        self._maybe_drop()

    # -- persistence side -------------------------------------------------

    def bind(self, saver: Callable[[Dict[str, Any]], None], base: Dict[str, Any]) -> None:
        with self._lock:
            self._sink = saver
            self._base = {k: v for k, v in (base or {}).items() if k not in _PER_BUBBLE}
            pending, self._pending = self._pending, []
            logs, self._log_pending = self._log_pending, []
            base_copy = self._base
        for event in logs:
            _log_event(base_copy.get("query_id"), event)
        for body in pending:
            _deliver(saver, base_copy, body)
        self._maybe_drop()

    def log(self, kind: str, text: str) -> None:
        """Append one event to the first reply's run log (Agent Feed / inspector).

        That run is marked finished at the first reply; without these the
        background phase (steers, later answers, its end) never shows there.
        """
        text = (text or "").strip()
        if not text:
            return
        event = {"kind": kind, "t": time.time(), "block_id": secrets.token_hex(16),
                 "text": text[:20000], "summary": text[:200]}
        with self._lock:
            qid = str((self._base or {}).get("query_id") or "")
            if not qid:
                self._log_pending.append(event)
                return
        _log_event(qid, event)

    # -- internals --------------------------------------------------------

    @property
    def _row_slot(self) -> str:
        return f"bg:{self.job_id}"

    def _open_row(self) -> None:
        """Give the working phase's typing bubble its row + inspector from its first frame.

        Under the first reply's query id when known (the detached CLI is still
        that run); its own otherwise."""
        if self._row:
            return
        try:
            from api.auth_db import get_auth_db
            from api.chat_turn_row import open_row

            with self._lock:
                qid = str((self._base or {}).get("query_id") or "") or None
            self._row = open_row(get_auth_db(), self.chat_session_id, slot=self._row_slot, query_id=qid,
                                 label=f"{self.label} follow-up")
        except Exception as exc:
            print(f"[background_wait] follow-up row open failed for {self.job_id}: {exc}", flush=True)
            self._row = None

    def _close_row(self, status: str = "skipped") -> None:
        """End the working phase's row if no answer landed in it (no-op once saved)."""
        if not self._row:
            return
        self._row = None
        try:
            from api.auth_db import get_auth_db
            from api.chat_turn_row import close

            close(get_auth_db(), self.chat_session_id, status=status, slot=self._row_slot)
        except Exception as exc:
            print(f"[background_wait] follow-up row close failed for {self.job_id}: {exc}", flush=True)

    def _publish(self, message: str) -> None:
        """One live-status line for the working phase (flagged ``followup``)."""
        text = (message or "").strip()
        if not text or not self.running or self._phase != "working":
            return
        try:
            from api.chat_live_status import set_live_status
            from api.chat_run_registry import is_run_cancelled

            row = self._row or {}
            set_live_status(self.chat_session_id, text, active=True, followup=True,
                            is_cancelled=is_run_cancelled, query_id=row.get("query_id"),
                            report_url=row.get("report_url"), message_id=row.get("message_id"))
        except Exception as exc:
            print(f"[background_wait] live status publish failed for {self.job_id}: {exc}", flush=True)

    def _clear_live(self) -> None:
        """Clear live status, but only a follow-up entry (never a newer turn's)."""
        try:
            from api.chat_live_status import clear_live_status, get_live_status

            if get_live_status(self.chat_session_id).get("followup"):
                clear_live_status(self.chat_session_id)
        except Exception as exc:
            print(f"[background_wait] live status clear failed for {self.job_id}: {exc}", flush=True)

    def _write(self, state: str, label: str, *, final: bool = False) -> None:
        extra: Dict[str, Any] = {
            "started_at": self._started_at,
            "started_ts": self._started_ts,
            "run_id": self.job_id,
            "agent": self.agent_id,
            "chat_session_id": self.key,
            "pid": 0 if final else (self._pid or 0),
        }
        if final and self._t0:
            extra["elapsed_sec"] = int(time.monotonic() - self._t0)
        try:
            from api.job_watch import write_status

            # A background wait never measures progress: running = indeterminate.
            write_status(self.job_id, state=state, percent=100 if state == "done" else None,
                         label=label, extra=extra)
        except Exception as exc:
            print(f"[background_wait] status write failed for {self.job_id}: {exc}", flush=True)
            if not final and self._state is None:
                raise

    def _card(self) -> str:
        from api.job_watch import read_status, stamp_watch_run, watch_form_spec, watch_snapshot_from_status

        spec = watch_form_spec(self.job_id, title=f"{self.label} — background work")
        spec["watch"].pop("resume_message", None)
        spec["options"] = [
            {"id": "stop", "label": "Stop background work", "action": "__watch_cancel__"},
        ]
        status = read_status(self.job_id)
        spec["watch"] = stamp_watch_run(spec["watch"], status)
        spec["watch"]["snapshot"] = watch_snapshot_from_status(status)
        return "<cuttle_action_form>\n" + json.dumps(spec, ensure_ascii=False, indent=2) + "\n</cuttle_action_form>"

    def _maybe_drop(self) -> None:
        with self._lock:
            done = self._state in ("done", "failed") and self._sink is not None and not self._pending
        if done:
            with _lock:
                if _active.get(self.job_id) is self:
                    del _active[self.job_id]


class _StatusSink:
    """Status-queue protocol (``put(("status", text))``) over a wait's live status.

    Lines arriving while the wait is merely waiting (heartbeats, the wait-cap
    notice) are dropped: there is no answer in progress to show them under.
    """

    def __init__(self, wait: BackgroundWait):
        self._wait = wait

    def put(self, item: Any) -> None:
        if isinstance(item, (tuple, list)) and len(item) >= 2 and item[0] == "status":
            self._wait._publish(str(item[1] or ""))

    put_preview = put


def _log_event(query_id: Any, event: Dict[str, Any]) -> None:
    if not query_id:
        return
    try:
        from api.agent_events.writer import record

        record("event", str(query_id), event)
    except Exception as exc:
        print(f"[background_wait] run log append failed: {exc}", flush=True)


def _deliver(saver: Callable[[Dict[str, Any]], None], base: Dict[str, Any], body: Dict[str, Any]) -> None:
    try:
        saver({**base, **body})
    except Exception as exc:
        print(f"[background_wait] follow-up persist failed: {exc}", flush=True)


def _purge_finished() -> None:
    """Drop finished waits whose first bubble was never saved (no saver bound)."""
    now = time.monotonic()
    with _lock:
        for job_id, wait in list(_active.items()):
            if wait._ended_at and now - wait._ended_at > _FINISHED_TTL_SEC:
                del _active[job_id]


def bind_saver(job_id: Any, saver: Callable[[Dict[str, Any]], None], base: Dict[str, Any]) -> bool:
    """Route a wait's follow-up bubbles through the saver that saved its first reply."""
    with _lock:
        wait = _active.get(str(job_id or ""))
    if wait is None:
        return False
    wait.bind(saver, base)
    return True


def running_on_disk(chat_session_id: Any = None) -> List[Dict[str, Any]]:
    """Running detached waits for a chat (every chat when None), from their status files.

    Works from any process (``chat_cli`` runs outside Flask, where ``_active``
    lives); a wait whose CLI process is gone does not count."""
    from api.job_watch import output_dir, pid_alive

    key = None if chat_session_id is None else _key(chat_session_id)
    found = []
    for path in output_dir().glob("*-bg-*-status.json"):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        try:
            pid = int(data.get("pid") or 0)
        except (TypeError, ValueError):
            pid = 0
        if ((key is None or str(data.get("chat_session_id")) == key) and data.get("state") == "running"
                and pid and pid_alive(pid)):
            found.append({"job_id": data.get("run_id"), "label": data.get("label"),
                          "started_at": data.get("started_at"), "started_ts": data.get("started_ts"), "pid": pid,
                          "chat_session_id": str(data.get("chat_session_id") or ""),
                          "agent": data.get("agent") or ""})
    return found


def detached_wait(chat_session_id: Any, agent_id: Optional[str] = None) -> Optional[BackgroundWait]:
    """The chat's running detached wait (optionally for one agent), if any."""
    key = _key(chat_session_id)
    with _lock:
        waits = list(_active.values())
    for wait in waits:
        if wait.key == key and wait.running and (agent_id is None or wait.agent_id == agent_id):
            return wait
    return None


def is_detached_working(chat_session_id: Any) -> bool:
    """True while a detached run is producing a follow-up answer (chat is busy)."""
    wait = detached_wait(chat_session_id)
    return bool(wait and wait.phase == "working")


def steer_detached(chat_session_id: Any, agent_id: Optional[str], text: str, *,
                   persist: Optional[Callable[[Dict[str, Any]], None]] = None) -> Optional[Dict[str, Any]]:
    """Steer ``text`` into this chat's detached run; None when there is none or it refused.

    ``persist(info)`` saves the steered user row. It runs before the working
    phase opens the answer's row, so the answer is always saved below the
    message it answers.
    """
    wait = detached_wait(chat_session_id, agent_id) if agent_id else None
    if wait is None:
        return None
    from api.agent_harness import steer

    if steer.active_agent(chat_session_id) != agent_id:
        return None
    # Capture the original turn before sending; it may finish during delivery.
    base_turn = wait.base_turn
    with wait._lock:
        was_waiting = wait.phase == "waiting"
    # Target this wait's own registration: another run may have replaced it
    # between the lookup above and the send. No token means the CLI already
    # unregistered (``_close_input`` clears it before closing stdin), so there
    # is nothing of ours left to steer — sending without an expectation would
    # write into whatever run registered since and stamp the reply with this
    # wait's old turn id.
    token = wait.steer_token
    if token is None:
        return None
    info = steer.steer(chat_session_id, text, turn_id=base_turn or None,
                       expect_token=token)
    if not info.get("steered"):
        return None
    # The detached run is still the first reply's turn: the steer threads there.
    if base_turn:
        info["turn_id"] = base_turn
    # Sent while the chat looked idle (only background tasks running): to the
    # user this is a new message, not a reply to the old turn's bubble.
    info["background_idle"] = was_waiting
    if was_waiting:
        from api.agent_harness.steer_receipts import accepted_detached

        # Accepted into the background run: ``mode: detached`` and still
        # pending — ``delivered`` is only ever a confirmed echo.
        accepted_detached(info.get("steer_id"))
    wait.log("status", f"Message steered in: {(text or '').strip()[:500]}")
    try:
        if persist is not None:
            persist(info)
    finally:
        # The answer is on its way: show the typing bubble now, not at the echo.
        wait.working(f"{wait.label} is answering your message…", force=True)
    return info
