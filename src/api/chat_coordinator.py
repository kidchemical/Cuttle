"""Shared transport-neutral application coordinator (Phase 5 P5-D).

The single application entry for agent turns: every surface submits the
same normalized ``PreparedAgentTurn`` and gets the same selection +
execution lifecycle. HTTP ingress keeps authenticate / validate /
resolve / call / serialize (plus SSE framing); this module owns the
call: unified agent-lane selection, claimed sync execution for the
harness and router arms, conditional post-turn persistence, and mobile
notification.

Surfaces and their (intentionally different) entry semantics:

- ``/api/chat`` route lanes: ``claim=True`` (busy slots), session
  stamping + example texts in ``format_shortcut``, enriched pipeline
  bodies. The sync pipeline lane runs the owned claiming
  ``run_pipeline_sync_turn`` itself (same skeleton family, lane leaf
  effects); the stream pipeline lane submits here (pipeline arm).
- ``process_message_with_bot`` (``/api/sessions/send``):
  ``claim=False`` (no delivery interaction, exactly as before),
  no-op persistence, plain shortcut bodies, owned pipeline fallback.

Non-executed shortcut arms (empty prompts) return control
to the caller with the selection attached. The fallback arms (pipeline
entry, plain-router abstain) return the owned no-LLM outcome
(``pipeline_fallback_result``) — never None — so no surface reimplements
the fallback; it carries no saver/notify of its own.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Mapping, Optional, Tuple


@dataclass(frozen=True)
class PreparedAgentTurn:
    """Normalized agent turn. Plain data only — safe to build anywhere."""

    message: str
    session_id: Any
    wants_stream: bool = True
    request_data: Mapping[str, Any] = field(default_factory=dict)
    project_path: str = ""
    user: Optional[dict] = None
    is_owner: bool = False
    session_kind: str = "web_anon"
    routing_key: str = ""
    history_text: str = ""
    user_meta: Optional[dict] = None
    identity: Optional[dict] = None
    run_kwargs: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class AgentSelection:
    """Which arm handles the turn (single decision tree, all surfaces)."""

    kind: str  # router_family | plain_router | harness | harness_empty_prompt | pipeline
    agent_id: Optional[str] = None
    prompt: Optional[str] = None


def default_match_harness(message: str, project_path: Optional[str] = None):
    """Catalog harness match with the entry's fail-closed guard."""
    try:
        from api.agent_harness.catalog import match_slash_command

        return match_slash_command((message or "").strip(), project_path=project_path)
    except Exception:
        return None


def select_agent_turn(
    message: str,
    *,
    is_router_family: Callable[[str], bool],
    match_harness: Callable[..., Optional[Tuple[str, str]]] = default_match_harness,
    project_path: Optional[str] = None,
) -> AgentSelection:
    """One decision tree for every surface: router-family → harness
    (empty prompt wins over run) →
    plain-router → pipeline fallback."""
    if is_router_family(message):
        return AgentSelection(kind="router_family")
    matched = match_harness(message, project_path)
    if matched:
        agent_id, prompt = matched
        if not prompt:
            return AgentSelection(kind="harness_empty_prompt", agent_id=agent_id)
        return AgentSelection(kind="harness", agent_id=agent_id, prompt=prompt)
    # Plain-router attempt for the legacy surfaces; a None result means
    # abstain and the caller runs its own pipeline entry.
    if (message or "").strip():
        return AgentSelection(kind="plain_router")
    return AgentSelection(kind="pipeline")


@dataclass(frozen=True)
class AgentTurnIO:
    """One surface's arm implementations. All members are required —
    no silent defaults. ``run_router`` returning None means abstain
    (owned no-LLM fallback). The pipeline arm needs no runner: an empty
    message has nothing to execute, so the owned fallback applies.
    ``persist_steered_user`` (optional) persists the user row with steer
    metadata; lanes that set it let a harness message steer into the chat's
    detached background run (``_steer_into_background``)."""

    run_harness: Callable[..., Dict[str, Any]]
    run_router: Callable[..., Optional[Dict[str, Any]]]
    persist_user: Callable[[], None]
    make_saver: Callable[[], Optional[Callable[[Dict[str, Any]], None]]]
    should_save: Callable[[Dict[str, Any]], bool]
    notify_mobile: Optional[Callable[[Dict[str, Any]], None]]
    format_shortcut: Callable[[str, AgentSelection], Dict[str, Any]]
    persist_steered_user: Optional[Callable[[Dict[str, Any]], None]] = None


@dataclass(frozen=True)
class AgentTurnResult:
    """``body`` is always set: executed arms return their result, and the
    pipeline arm / plain-router abstain return the owned no-LLM fallback
    (``pipeline_fallback_result``) so no surface reimplements it."""

    body: Optional[Dict[str, Any]]
    status: int
    selection: AgentSelection


@dataclass(frozen=True)
class StreamTurnIO:
    """One surface's stream arm implementations. Narrow by design: the
    stream save policy lives in ``finalize_stream_result`` (kept-rule),
    so there is deliberately no ``should_save`` member. ``run_pipeline``
    is the fallback executor (plain-router attempt / naked no-LLM
    outcome); lanes that pre-match other arms leave it None and the
    pipeline arm is then unreachable from them."""

    run_harness: Callable[..., Dict[str, Any]]
    run_router: Callable[..., Optional[Dict[str, Any]]]
    persist_user: Callable[[], None]
    make_saver: Callable[[], Optional[Callable[[Dict[str, Any]], None]]]
    notify_mobile: Optional[Callable[[Dict[str, Any]], None]]
    format_shortcut: Callable[[str, AgentSelection], Dict[str, Any]]
    run_pipeline: Optional[Callable[..., Dict[str, Any]]] = None
    persist_steered_user: Optional[Callable[[Dict[str, Any]], None]] = None


def steered_user_meta(info: Dict[str, Any]) -> Dict[str, Any]:
    """Metadata of the user row a steer saves: flag, agent, and the turn it joined."""
    meta: Dict[str, Any] = {"steered": True, "steered_agent": info.get("agent")}
    if info.get("steer_id"):
        from api.agent_harness.steer_receipts import insert_shape

        # The receipt contract is written in full at insert; later vendor events
        # only ever replace it (api.agent_harness.steer_receipts).
        meta["steer"] = insert_shape(
            info["steer_id"],
            delivered=bool(info.get("delivered")),
            mode="detached" if info.get("background_idle") else "live",
        )
    if info.get("turn_id"):
        meta["turn_id"] = str(info["turn_id"])
    if info.get("background_idle"):
        # Steered into a detached run while the chat was idle: delivered into
        # that CLI, but shown as a new message, not a reply in its thread.
        meta["steer_idle"] = True
    return meta


def steer_chat(session_id: Any, message: str,
               persist: Optional[Callable[[Dict[str, Any]], None]] = None) -> Dict[str, Any]:
    """Steer ``message`` into the chat's live run: its detached background run, else its live turn.

    The detached path also shows the working-phase typing bubble and stamps
    the turn the steer joined; ``steer.steer`` alone does neither.
    ``persist(meta)`` saves the steered user row, once, when the steer landed.
    """
    from api.agent_harness import steer
    from api.agent_harness.background_wait import steer_detached

    save = (lambda info: persist(steered_user_meta(info))) if persist is not None else None
    info = steer_detached(session_id, steer.active_agent(session_id), message, persist=save)
    if info is not None:
        return info
    info = steer.steer(session_id, message)
    if save is not None and info.get("steered"):
        save(info)
    return info


def _steer_into_background(
    prepared: PreparedAgentTurn,
    sel: AgentSelection,
    persist_steered_user: Optional[Callable[[Dict[str, Any]], None]],
) -> Optional[Dict[str, Any]]:
    """Harness message for a chat whose run outlived its turn → steer, not a new run.

    The chat is idle but its CLI is still open on a background wait
    (``api.agent_harness.background_wait``); a second turn would start another
    ``--resume`` writer on the same CLI session. Returns the no-reply body
    (the answer arrives as a follow-up bubble) or None to run normally.
    """
    if persist_steered_user is None or sel.kind != "harness" or prepared.session_id is None:
        return None
    from api.agent_harness.background_wait import steer_detached

    info = steer_detached(prepared.session_id, sel.agent_id, sel.prompt or "",
                          persist=lambda i: persist_steered_user(steered_user_meta(i)))
    if info is None:
        return None
    return {
        "success": True,
        "response": "",
        "no_reply": True,
        "steered": True,
        "agent": info.get("agent"),
        "steer_idle": bool(info.get("background_idle")),
        "turn_id": info.get("turn_id"),
        "steer_id": info.get("steer_id"),
        "delivered": bool(info.get("delivered")),
        "session_id": prepared.session_id,
        "type": "background_steer",
    }


def _after_run(
    body: Dict[str, Any],
    *,
    make_saver: Callable[[], Optional[Callable[[Dict[str, Any]], None]]],
    should_save: Callable[[Dict[str, Any]], bool],
    notify_mobile: Optional[Callable[[Dict[str, Any]], None]],
) -> None:
    if notify_mobile is not None:
        notify_mobile(body)
    if should_save(body):
        saver = make_saver()
        if saver is not None:
            saver(body)


def submit_agent_turn(
    prepared: PreparedAgentTurn,
    *,
    io: AgentTurnIO,
    delivery: Any,
    claim: bool = True,
    is_router_family: Callable[[str], bool] = lambda message: False,
    selection: Optional[AgentSelection] = None,
) -> AgentTurnResult:
    """Execute the harness / router arms through the shared lifecycle.

    Claimed (route lanes): busy → persist → run → conditional save →
    release via the owned sync skeleton. Unclaimed (legacy surfaces):
    the same order with no delivery interaction. Shortcut arms are
    formatted by the surface; the pipeline arm and plain-router abstain
    return the owned no-LLM fallback (persisted/released like any turn,
    but with no saver/notify of its own — exactly the old naked tail).
    Callers that already matched (route lanes) pass ``selection`` to
    skip re-selection.
    """
    from api.chat_turn_workflow import run_agent_sync_turn as _run_lane
    from api.chat_turn_workflow import pipeline_fallback_result as _fallback

    message = prepared.message or ""
    sel = selection or select_agent_turn(
        message,
        is_router_family=is_router_family,
        project_path=prepared.project_path or None,
    )

    if sel.kind == "harness_empty_prompt":
        return AgentTurnResult(
            body=io.format_shortcut(sel.kind, sel), status=200, selection=sel
        )

    def _after(body):
        if not claim:
            from api.response_postprocessing import process_result
            process_result(body)
        _after_run(
            body,
            make_saver=io.make_saver,
            should_save=io.should_save,
            notify_mobile=io.notify_mobile,
        )

    if sel.kind == "harness":
        def _run():
            return io.run_harness(
                sel.agent_id, sel.prompt,
                status_queue=None, **dict(prepared.run_kwargs or {}),
            )

        if not claim:
            io.persist_user()
            body = _run()
            if isinstance(body, dict):
                _after(body)
            return AgentTurnResult(body=body, status=200, selection=sel)
        steered = _steer_into_background(prepared, sel, io.persist_steered_user)
        if steered is not None:
            return AgentTurnResult(body=steered, status=200, selection=sel)
        body, status = _run_lane(
            prepared.session_id,
            delivery=delivery,
            persist_user=io.persist_user,
            run=_run,
            after_run=_after,
        )
        return AgentTurnResult(body=body, status=status, selection=sel)

    if sel.kind in ("router_family", "plain_router"):
        def _run_router():
            return io.run_router(status_queue=None)

        if not claim:
            io.persist_user()
            body = _run_router()
            if body is None:
                body = _fallback(message)
            elif isinstance(body, dict):
                _after(body)
            return AgentTurnResult(body=body, status=200, selection=sel)
        body, status = _run_lane(
            prepared.session_id,
            delivery=delivery,
            persist_user=io.persist_user,
            run=_run_router,
            after_run=_after,
        )
        if body is None:
            body = _fallback(message)
        return AgentTurnResult(body=body, status=status, selection=sel)

    if sel.kind == "pipeline":
        def _run_fallback(message):
            return _fallback(message)

        if not claim:
            io.persist_user()
            return AgentTurnResult(
                body=_run_fallback(message), status=200, selection=sel
            )
        body, status = _run_lane(
            prepared.session_id,
            delivery=delivery,
            persist_user=io.persist_user,
            run=_run_fallback,
            after_run=lambda _b: None,
        )
        return AgentTurnResult(body=body, status=status, selection=sel)

    return AgentTurnResult(body=_fallback(message), status=200, selection=sel)


def submit_agent_stream_turn(
    prepared: PreparedAgentTurn,
    *,
    io: StreamTurnIO,
    delivery: Any,
    is_router_family: Callable[[str], bool] = lambda message: False,
    selection: Optional[AgentSelection] = None,
    completion: Optional[Dict[str, Any]] = None,
):
    """Execute the harness / router arms through the shared stream lifecycle.

    The stream twin of ``submit_agent_turn``: same normalized selection
    (single decision tree, caller-supplied or derived), same normalized
    turn context and execution request — but lifecycle events instead of
    a body. Yields ``("status", message)`` / ``("query_started", payload)``
    progress, exactly one terminal event: ``("shortcut", body)`` for
    non-executed arms, ``("busy", body)`` when claimed elsewhere, or
    ``("done", result)``. Transport (SSE framing, pump loop) stays with
    the caller; busy/turn-token ownership, persist ordering, rewrite,
    finalize, and release live in the owned skeleton. Release is
    token-guarded (finalize end + pump-finally end after done; a stale worker never
    frees a newer turn) — logically one release, two guarded end calls.

    ``completion`` forwards the workflow's turn-identity out-dict
    (stale/cancelled at done time). The workflow owns live-status fanout
    and terminal cleanup; a detached subscriber never releases a running
    worker's busy slot.

    Always claims: every stream ingress is claimed (the unclaimed compat
    entry is sync-only by transport).
    """
    from api.chat_turn_workflow import run_agent_stream_turn as _run_stream

    message = prepared.message or ""
    sel = selection or select_agent_turn(
        message,
        is_router_family=is_router_family,
        project_path=prepared.project_path or None,
    )

    if sel.kind == "harness_empty_prompt":
        yield ("shortcut", io.format_shortcut(sel.kind, sel))
        return

    if sel.kind == "harness":
        steered = _steer_into_background(prepared, sel, io.persist_steered_user)
        if steered is not None:
            yield ("shortcut", steered)
            return

        def _run(queue):
            return io.run_harness(
                sel.agent_id, sel.prompt,
                status_queue=queue, **dict(prepared.run_kwargs or {}),
            )
        _rewrite = True
    elif sel.kind in ("router_family", "plain_router"):
        def _run(queue):
            return io.run_router(status_queue=queue)
        _rewrite = True
    elif sel.kind == "pipeline":
        if io.run_pipeline is None:  # defensive: no lane passes this
            yield (
                "done",
                {
                    "success": False,
                    "error": "unsupported_arm",
                    "response": "This turn type cannot stream.",
                    "type": "stream_unsupported",
                },
            )
            return

        def _run(queue):
            return io.run_pipeline(status_queue=queue)
        # The pipeline saver rewrites before persisting and the transport
        # adapter re-applies the rewrite on the wire (belt-and-suspenders),
        # exactly the old pipeline stream order — so the worker must not.
        _rewrite = False
    else:  # pragma: no cover - unreachable from route stream branches
        yield (
            "done",
            {
                "success": False,
                "error": "unsupported_arm",
                "response": "This turn type cannot stream.",
                "type": "stream_unsupported",
            },
        )
        return

    yield from _run_stream(
        prepared.session_id,
        delivery=delivery,
        persist_user=io.persist_user,
        run=_run,
        make_saver=io.make_saver,
        notify_mobile=io.notify_mobile,
        project_path=prepared.project_path or "",
        rewrite_result=_rewrite,
        completion=completion,
    )
