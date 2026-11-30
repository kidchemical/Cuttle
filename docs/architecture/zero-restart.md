# Zero-restart Cuttle: turn hosts and a stateless web tier

Status: **plan, not started** (2026-11-30). Nothing here is implemented yet.
Evidence base: source at `9a5ea07c`, the live restart log
(`<home>/logs/flask_restart_events.jsonl`, 2026-09-26 → 2026-11-30) and the
process tree of a running sub-agent turn.

## 1. Verdict in one paragraph

Python is not what forces the restarts. Cuttle's **architecture** does: every
top-level agent turn is owned by the Flask process. The agent CLI is Flask's
child, its stdout/stdin are pipes held by a Flask coroutine, and the turn's
busy lock, live status, steer channel and cancel flag live in Flask's memory.
Replacing that process has to end those turns. A Node or Go rewrite with the
same shape would have the same problem (section 6). The fix is to move turn
ownership into **per-turn host processes** that outlive the web tier. Cuttle
already does this for sub-agent children: this plan was written by a turn whose
CLI runs under `python -m api.subagents spawn`, re-parented to `systemd --user`,
with no Flask process above it. Once every turn works that way, a Flask
restart drops only HTTP connections, which clients already reconnect (about 2 s
today). A later phase swaps the web tier with overlapping processes, so even
that 2 s gap goes away. New turn code also takes effect on the **next turn**
with no restart at all, because each turn host imports fresh code.

## 2. What a restart breaks today

### 2.1 The restart itself

- `flask.restart` / `/restart` → `api.flask_restart.request_restart`. Modes:
  status, graceful (rejects when busy), when-idle, force, health.
  `list_active_work` (`src/api/flask_restart.py:214`) decides "idle" from the
  in-memory busy locks (`chat_delivery`), the run registry (`chat_run_registry`),
  executing jobs (`active_executions`) and supervised workers. It fails closed
  when enumeration errors (CH-000558). Detached Claude runs that are only
  *waiting* on background tasks do not block it (`_waiting_detached_run`).
- `_begin_handoff` (`:874`) persists the ack and writes the request file. The
  daemon's `perform_flask_restart` (`src/scripts/cuttle_daemon.py:816`) then
  **stops first and starts second**: `stop_process("flask")` →
  `_kill_process_tree` (`:565`, psutil terminates Flask **and every
  descendant**, then kills them after 8 s) → sweep by cmdline → wait for the
  port to free → `start_flask()` → poll `/api/status` until healthy.
- Measured cost of the replacement: about 2 s (`health_ms` ≈ 1000 ms on every
  recent restart in `daemon.log`). **Downtime is not the problem. Killing the
  turns is.**
- `watch_flask_health` (`:1097`) also restarts Flask after repeated missed
  health checks. Every freeze recovery therefore ends every running turn too.

### 2.2 Restart history (from the event log)

- 301 healthy restarts between 2026-09-26 and 2026-11-30, 1 to 6 a day in the
  last two weeks.
- 139 restarts were queued as `when-idle`. For the 124 that completed, the wait
  had a median of **12.5 min** and a worst case of **9.8 h**. Five waited more
  than 5.8 h.
- 8 `force` restarts recorded interrupted tasks.
- At the time of writing, restart `0137875c…` has been waiting since 01:09 local
  behind 4 active tasks. That is the "fixes sit unapplied" problem in its live
  form.

### 2.3 State that lives only in the Flask process

| State | Where | What a restart does to it |
|---|---|---|
| Agent CLI processes for top-level turns | `asyncio.create_subprocess_exec` in `scripts/utilities/claude_cli_tool.py:1049` (and codex/muse/hermes/antigravity/opencode/deepseek tools); parent = Flask | Killed by `_kill_process_tree`. Even if they were spared, their stdout pipe reader is gone, so they would hit EPIPE. The `cuttle-agent-*.scope` cgroups (`resource_scope.py`) only move the cgroup. The parent stays Flask. |
| stdout readers and turn state machine (parse, tool events, finalize, postprocessing) | coroutines/threads in the harness kernel and CLI tools | Lost mid-stream. The turn row is healed into an "interrupted" card on the next history read (`chat_turn_row.heal_orphans`, `chat_turn_recovery`). |
| Busy locks, pending (undelivered) results, sticky cancels | `api/chat_delivery.py` (`_busy`, `_pending`, `_cancel_sticky`). Its docstring: "a Flask restart drops them, which is fine because the runs they describe die with it" | Gone. This is fine today only *because* the runs die too. |
| Run registry (procs, pids, cancel events, leftovers) | `api/chat_run_registry.py` `_runs`, `_leftovers` | Gone. Leftover processes become unknown to the Jobs page. |
| Live status (typing bubble, status line) | `api/chat_live_status.py` `_STORE` ("restart-sensitive by design") | Gone. Chats show idle. |
| Steer channels | `api/agent_harness/steer.py` registry → callback that writes the CLI's stdin / app-server `turn/steer` | Gone with the CLI. |
| Detached background waits | `api/agent_harness/background_wait.py`: "State is process-lifetime (the runs die with Flask)" | The waiting CLI is killed. Its background *tasks* survive (own session; `background_handoff` watcher). |
| Sub-agent children kicked *by Flask* (`run_child_turn_async` threads, e.g. non-`--wait` spawns routed through HTTP) | `api/subagents/turns.py:520` daemon threads | Die. Children run by a `python -m api.subagents spawn` process survive (section 3). |
| SSE streams (`/api/chat`, activity, agent events, mobile) | werkzeug threaded server (`web_chat_api.start_listener_servers`, `make_server`) | Dropped. The client falls back to `/api/chat-pending-result` + live-status polls + history. |
| Background loops (chat-ops outbox pump, when-idle watcher, Jev watch, about 50 `threading.Thread` start sites in 38 modules) | Flask | Stop, then start again in the new process. Their stores are durable, so they only pause. |
| Interactive sessions (web terminal PTYs, voice live/realtime) | `web_terminal.py`, `voice_live`, `voice_realtime` | Ended. |
| Caches (settings, model catalogs, usage) | many module-level dicts (about 57 in `src/api`) | Rebuilt on boot. Harmless. |

### 2.4 What already survives a restart

These pieces are the foundation of the plan. Most of the hard groundwork is
already done.

- **Durable transcript and turn rows.** The assistant row is opened at turn start
  (`chat_turn_row.open_row`) and finalized in place, in SQLite with WAL
  (`auth_db.py:433`).
- **Durable activity log with a resumable SSE.** `agent_events/store.py` (SQLite
  WAL, `runs` / `events` / `event_changes`). `agent_events/routes.py` already
  streams it with `Last-Event-ID` / `after=` cursors.
- **Foreign-process turn ownership.** `chat_turn_row._owned_elsewhere` reads
  `capture_owner {pid,…}` from the run record and asks
  `agent_events.lifecycle.owner_alive`. A running turn owned by another live
  process is *not* healed as an orphan.
- **An out-of-Flask turn host that works today.** `python -m api.subagents spawn
  --wait` runs `run_agent_web_command` in its own process. The process is
  re-parented to `systemd --user`, persists replies and live status through the
  DB (`store.update_child_live_status`, throttled), and is outside Flask's tree,
  so the daemon's kill does not reach it. Verified on this turn's own ancestry:
  `claude` (scope `cuttle-agent-claude-1642925`) → `python -m api.subagents
  spawn …` → `systemd --user`.
- **Detached long work.** `systemd-run --user` units + `api.job_watch` (polled by
  both Flask and the daemon, exactly-once via flock), and the
  `background_handoff` watcher process.
- **Durable outbox.** `api.chat_ops` (store + Flask pump). The daemon covers unit
  watches while Flask is down.
- **Restart protocol files** (request/status JSON) and the generation counter
  survive process replacement. Action-form ids rebuild from `data-spec`.
- Imports are cheap: a fresh process imports the harness kernel, the
  claude/codex adapters, the CLI tool and `auth_db` in **0.07–0.16 s** (measured).

## 3. Which changes need a restart, and which could load without one

| Change touches… | Today | After phase 2 | After phase 3 |
|---|---|---|---|
| CLI modules run as `python -m api.*` (chat_cli, gizmos, subagents, job_watch CLI, …) | New code on next invocation | Same | Same |
| Turn path: harness kernel, adapters, CLI tools, prompt compile, router/budget decisions taken during a turn | Restart (kills turns) | **Next turn**, no restart (fresh turn host) | Same |
| Flask routes, blueprints, templates, Jinja | Restart | Web-tier restart: about a 2 s HTTP blip, no turn loss | Overlapped swap, no blip |
| Static JS/CSS | Browser reload (served from disk) | Same | Same |
| Flask-hosted loops (`chat_ops` pump / `system_care`, Jev watch) | Restart | Web-tier restart, harmless | Overlapped swap |
| Daemon (`cuttle_daemon.py` and modules it imported) | Daemon cold restart | Same, but turns survive it too (hosts are not its children) | Same. Keep the daemon tiny. |
| DB schema / event kinds shared by hosts and web tier | Restart | Must stay **additive** (old hosts and new web tier run side by side) | Same |

Tonight's `9a5ea07c` touches `agent_router/budget.py` (turn path → next turn)
and `chat_ops/system_care.py` (Flask pump → harmless web-tier restart).

## 4. Options

### (a) Long-lived supervisor owns agent runs; the web tier is stateless

One extra always-on process (the daemon, or a new "run supervisor") spawns and
owns every agent CLI. Flask talks to it over IPC.

- **Pros:** Flask becomes restartable at will. One place for leases, cancel
  and steer.
- **Cons/risks:** the supervisor now holds every turn's state machine, so
  changing *its* code needs a restart that has the same problem one level down.
  The harness code would still need restarting to pick up fixes, unless the
  supervisor itself runs each turn in a child process, which is option (c).
  It adds a new IPC protocol and a single point of failure.
- **Socket handoff / systemd socket activation / gunicorn graceful reload /
  blue-green behind a proxy** are all *web-tier* techniques. They remove the 2 s
  blip but do nothing for turns while turns live in the web process. They are
  the right tool for phase 3, after turns move out.
  - gunicorn/uvicorn graceful reload: would also replace the werkzeug server
    (TLS on :8080, phone :8888, HTTP :8000, SSE behaviour, Windows support).
    That is too much surface for the gain.
  - Simpler fit: werkzeug's `make_server(..., fd=)` accepts an inherited
    listening socket. The daemon can own the sockets and pass them to each Flask
    generation.

### (b) In-process hot reload (`importlib.reload`, plugin boundaries)

Unsafe as a general mechanism here, for these reasons:

- `from x import f` bindings and captured callbacks keep the old code. Classes
  get new identities, so `isinstance` and dataclass checks break across the
  reload. Running coroutines and threads (the turns we want to protect) keep
  executing old code anyway.
- About 57 module-level registries (`_busy`, `_runs`, `_STORE`, steer, …) would
  be **reset** by a reload, which is worse than a restart.
- Flask cannot re-register a blueprint or route after the first request.
- Werkzeug's own reloader is a full process restart.
- Narrow safe uses exist: pure decision functions looked up by module attribute
  at call time, and data files already re-read through `SettingsManager.reload()`.
  These don't scale to "any Python change" and add a class of heisenbugs.
  **Not recommended**, except where a loop can simply shell out to `python -m`
  per tick.

### (c) Per-turn host processes that import fresh code each turn

Each chat turn runs in its own short-lived Python process (`python -m
api.turn_host run <spec>`). That process owns the CLI, its pipes, the parser,
steer, cancel and persistence, and is started outside Flask's tree
(`systemd-run --user --scope`/`--unit` on Linux). Flask only starts a host,
reads durable state, and forwards steer and cancel.

- **Pros:** reuses the proven sub-agent path (`run_agent_web_command`,
  `capture_owner`, `owner_alive`, DB live status). Each turn gets fresh code, so
  most fixes apply on the next turn with no restart. A Flask crash, freeze
  recovery or OOM restart no longer loses turns. Turns are isolated from each
  other (a leak or crash in one turn's process stays there). The structure fits
  the existing `cuttle-agent-*.scope` resource limits.
- **Costs/risks:**
  - About 0.1–0.5 s per turn to start the process.
  - Everything Flask held in memory per turn needs a durable or IPC
    replacement: busy lease, live status, steer inbox, cancel, pending result.
  - Token streaming to the browser moves from an in-process queue to tailing
    the event store. That means one SQLite write per chunk batch, and needs
    batching.
  - **Version skew:** a long detached run keeps its old code for its whole life,
    so the host↔web contract (tables, event kinds, inbox format) must be
    additive.
  - Windows has no `systemd-run`, and `taskkill /T` follows parent PIDs. The
    host must be launched so it is not a descendant of Flask (daemon-spawned, or
    double-launched with `DETACHED_PROCESS | CREATE_BREAKAWAY_FROM_JOB`).

### (d) Language rewrite (TypeScript/Node, Go)

- Node: a running process keeps its loaded modules. `require` cache busting and
  ESM (which cannot unload) have the same stale-reference problems as
  `importlib.reload`. Node apps solve zero-downtime with the same
  multi-process patterns as (a), (c) and phase 3 (cluster/PM2 reload, socket
  handoff).
- Go: compiled binary, every change is a restart. Zero downtime comes from
  socket handoff (e.g. tableflip) plus keeping long work in separate processes.
  That is the same architecture again.
- Only BEAM (Erlang/Elixir) offers real in-place hot code swap, at the price of
  a total rewrite and new tooling.
- Size: about **164k lines of Python** (non-test) and **99k lines of frontend
  JS**, plus 663 test files. A rewrite is a multi-month effort that freezes
  features, and it would still need this plan's process split to get
  zero-restart.
- **The language is not the constraint. Turn ownership inside the web process
  is.** Not recommended.

## 5. Recommendation: turn hosts first (c), then a stateless, overlapped web tier (a, web-only)

### Phase 0: restart-under-load harness and metrics (1–2 agent-days)

- A fake agent CLI fixture: streams events slowly, keeps stdin open for steers,
  can spawn a background task, and exits on SIGTERM with a partial answer.
  Register it as a test agent in the dev/shadow instance
  (`development-instance-safety.md`), never the user's live daemon.
- A scenario runner: start N turns across chats → steer some → cancel one →
  restart the web tier M times mid-stream → assert the invariants:
  - every turn ends with exactly one finalized row
  - no "interrupted" cards
  - every steer is either delivered or refused with a receipt
  - SSE event ids reach the client without gaps (by `Last-Event-ID`)
  - no orphaned or duplicate processes
  - busy locks are released.
- Baseline today, which fails by design: record the counts.
- Metrics from the live log: `force_interrupt_marked`, the `waiting_for_idle`
  durations, and heal-orphan counts, so each phase shows real improvement.

### Phase 1: turn host for harness turns, Claude first (about 2–3 agent-weeks; the core of the plan)

Smallest step that removes most of the pain. Claude is the busiest agent, and
its detached/steer behaviour is the richest, so it proves the design.

1. **`api.turn_host`**: `python -m api.turn_host run <spec.json>` runs the same
   kernel call `/api/chat` makes today (`run_agent_web_command` + the
   `chat_turn_workflow` saver). Spec = `PreparedAgentTurn` + query id + row id.
   It records `capture_owner {pid, create_time, code_rev}` on the run (the field
   `_owned_elsewhere` already reads).
2. **Launch outside Flask's tree:** `systemd-run --user --scope` (or `--unit
   cuttle-turn-<qid>`) into `cuttle-agents.slice`, falling back to a
   double-fork `setsid`. On Windows, ask the daemon to spawn it. Extend
   `_kill_process_tree` with a guard so the daemon never targets turn hosts.
3. **Durable per-turn state** replaces the Flask dicts:
   - **busy lease**: a `turn_leases` row (session, query id, pid, ctime,
     heartbeat), unique per active chat. `try_begin` becomes an insert.
     Liveness = `owner_alive`.
   - **live status**: written by the host, throttled. Generalize
     `update_child_live_status`.
   - **pending result**: dropped. The finalized row *is* the result.
4. **Control inbox per turn**: a 0600 unix socket (or a SQLite `turn_inbox`
   table polled at 200 ms) under `<home>/run/turns/<qid>`. It handles steer,
   cancel, the detached-wait follow-ups and the background-wait → working
   switch. `/api/chat-steer` and `/api/chat-cancel` write there; the host
   replies with receipts (`steer_receipts`). Cancel = inbox message, then
   SIGTERM to the identity-checked pid.
5. **Streaming**: `/api/chat` starts the host and returns an SSE stream that
   tails the event store by cursor (the `agent_events` stream pattern) instead
   of an in-process queue. The host batches chunk writes (for example every
   100 ms or 2 KB). The client gains `Last-Event-ID` resume. Its existing
   pending-result/history fallback stays as the safety net.
6. **Flag**: setting `turn_host` → `{"claude": true}`, default off. When it is
   off, the in-process path runs unchanged. Roll out per agent: Claude → Codex
   (app-server steer) → the rest.
7. `list_active_work` counts only turns still owned by this Flask process, so
   host-owned turns no longer block graceful or when-idle restarts.

### Phase 2: restart becomes harmless (3–5 agent-days)

- All harness agents run on turn hosts. Router/pipeline turns and Flask-kicked
  sub-agent children (`run_child_turn_async`) move onto turn hosts too.
- `heal_orphans` trusts leases. The `when-idle` and `force` modes become rarely
  needed, because a graceful restart is always safe for turns. The card keeps
  them for in-Flask work (web terminal, voice).
- The restart card / `/restart` gains "Apply code now". Agents can request it
  themselves after a commit to `src/` once the phase-0 invariants pass in CI.
  The rule "Python changes need a restart" shrinks to "routes and Flask loops
  need a 2 s web restart".
- Update `chat_delivery` / `chat_live_status` / `background_wait` docstrings and
  the restart runbooks (`action-forms.md`, `headless-turns.md`).

### Phase 3: overlapped web-tier swap, no blip (about 1 agent-week)

- The daemon opens the listening sockets once (:8080 TLS, :8000, :8888) and
  passes the fds to each Flask generation (`make_server(..., fd=)`). Restart
  becomes: start generation N+1 on the same sockets → health OK → N stops
  accepting and ends its SSE streams (clients reconnect to N+1 with
  `Last-Event-ID`) → N exits after in-flight short requests drain (about 10 s
  cap). The kernel queues new connections on the shared socket, so none are
  refused.
- Singleton background loops (chat-ops pump, when-idle watcher, Jev watch,
  unit-watch poll) take a **leader flock**. N+1 waits for it, so loops never run
  twice. The `poll_unit_watches` flock is the precedent.
- Optional later: a source watcher that triggers the swap automatically after
  commits to web-tier modules.

### Phase 4: what stays (ongoing, small)

- Web terminal PTYs and voice sessions: either move them into their own host
  processes (same pattern) or accept that a swap ends them. The user decides
  (section 8).
- Daemon code: keep it tiny and stable. Turn hosts don't depend on it, so a
  daemon cold restart also stops costing turns.

## 6. Testing

- **Unit/contract:** lease insert/expiry, inbox round-trip, host↔web schema
  compatibility. Run the previous release's host against the current web tier,
  to catch version skew.
- **Harness (phase 0)** on the shadow instance after each phase: 5–10
  concurrent fake turns, steers and cancels, 20 web-tier restarts in a loop
  (phase 3: overlapped swaps). Pass = the invariants in phase 0, zero
  interrupted cards, zero orphaned PIDs.
- **Real CLI smoke:** one real Claude turn and one real Codex turn on the shadow
  instance through a restart, with one steer mid-turn and one background task
  that finishes after the restart.
- **Live dogfood:** flag on for Claude only for a few days. Compare the restart
  log (`force_interrupt_marked`, `waiting_for_idle` durations, heal counts)
  against the phase-0 baseline before widening.
- Kill tests: SIGKILL a turn host (the lease expires and the row heals as
  interrupted, with the captured text), SIGKILL Flask mid-stream (turns finish
  anyway and the client reattaches), and a daemon cold restart (turns finish).

## 7. Risks and mitigations

| Risk | Mitigation |
|---|---|
| Version skew between a long-lived host and a newer web tier | Additive-only schema/event kinds; `code_rev` on `capture_owner`; contract test old host ↔ new web |
| SQLite write load from streaming chunks | Already WAL; batch chunk events; one writer connection per host |
| A host crash leaves a lease | Heartbeat + `owner_alive(pid, ctime)`; the existing heal path writes the interrupted card |
| Daemon kill sweep or Jobs page "end process" hits a host | Identity-checked allowlist; hosts are not Flask descendants; `process_kill_safety` learns hosts |
| Windows parity | Daemon-spawned hosts on Windows; keep the in-process path behind the flag until then |
| A bug in host code cannot be fixed for a turn already running | Same as today; the next turn gets the fix |
| Double-running background loops during the phase-3 overlap | Leader flock per loop, tested in the harness |
| Inbox security | 0600 socket under the per-user home; same auth as the internal API for HTTP fallbacks |

## 8. Decisions needed from the user

1. **Go with turn hosts (c) + overlapped web tier**, and drop the rewrite idea?
2. **Steer/cancel transport:** unix socket per turn (lower latency, more code),
   or a SQLite inbox polled at about 200 ms (simplest, Windows-friendly).
   Recommendation: the SQLite inbox first.
3. **Windows:** in scope for phase 1, or Linux-first with Windows keeping the
   in-process path behind the flag? Recommendation: Linux-first.
4. **Interactive sessions** (web terminal, voice): give them hosts in phase 4,
   or accept that a web swap ends them?
5. **Auto-apply:** may agents trigger the web-tier swap themselves after `src/`
   commits once phase 2 lands, or should it stay a card click?
6. **Optional stopgap before phase 1** (about 2 days): after a `force` restart,
   automatically queue a "you were interrupted, continue" turn on each
   interrupted chat (Claude/Codex sessions resume by id). It makes force
   restarts tolerable sooner. The cost: a foreground tool command that was
   mid-run (a build, a commit) is lost, and the agent must re-check state.
   Recommendation: skip it unless phase 1 slips.

## 9. Rejected along the way

- **Letting CLIs write stdout to a file and having the new Flask re-adopt and
  tail it.** The CLIs would survive, but the turn's parser and finalize state
  machine would have to resume mid-stream in a different process. The turn
  host is the same idea without that resume problem.
- **Moving all turns into the daemon:** this moves the restart problem into the
  daemon (section 4a).
